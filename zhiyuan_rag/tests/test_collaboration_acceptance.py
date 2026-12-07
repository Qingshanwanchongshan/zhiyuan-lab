import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep
from urllib.parse import parse_qs, urlencode, urlsplit
import unittest
from unittest.mock import patch

from PIL import Image

from zhiyuan_rag.pipeline.crawler import Crawler, REDIRECT_STATUS
from zhiyuan_rag.services.remote_node import ProtocolError
from zhiyuan_rag.services.team_service import TeamService
from zhiyuan_rag.services.team_sync import RemoteTeamClient, TeamSyncServer, pack_document
from zhiyuan_rag.services.web_search import search_pages

from ._util import temp_dir


def serve_team_node(database, port, status_path, stop_path):
    node = TeamSyncServer(database, port=port).start()
    try:
        status = Path(status_path)
        temporary = status.with_suffix(".tmp")
        temporary.write_text(json.dumps([*node.address, node.fingerprint]), encoding="utf-8")
        temporary.replace(status)
        while not Path(stop_path).is_file():
            sleep(0.05)
    finally:
        node.close()


@contextmanager
def team_process(database, port=0):
    status = database.parent / f"ready-{port}.json"
    stop = database.parent / f"stop-{port}"
    log = database.parent / f"node-{port}.log"
    command = (
        "import sys; from zhiyuan_rag.tests.test_collaboration_acceptance import serve_team_node; "
        "serve_team_node(sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4])"
    )
    with log.open("wb") as output, subprocess.Popen(
        [sys.executable, "-B", "-c", command, str(database), str(port), str(status), str(stop)],
        stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
    ) as process:
        try:
            deadline = monotonic() + 10
            while process.poll() is None and not status.is_file() and monotonic() < deadline:
                sleep(0.05)
            if not status.is_file():
                raise RuntimeError(f"团队服务器未就绪：{log.read_text(encoding='utf-8', errors='replace')}")
            yield json.loads(status.read_text(encoding="utf-8"))
        finally:
            stop.touch()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            if process.returncode:
                raise RuntimeError(f"团队服务器异常退出：{log.read_text(encoding='utf-8', errors='replace')}")


@contextmanager
def search_fixture(candidates):
    queries = []

    class SearchFixture(BaseHTTPRequestHandler):
        def do_GET(self):
            queries.append(parse_qs(urlsplit(self.path).query))
            data = json.dumps({"results": [{"url": url} for url in candidates]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), SearchFixture) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/search", queries
        finally:
            server.shutdown()
            thread.join(5)


class CollaborationAcceptanceTests(unittest.TestCase):
    def test_separate_process_tls_permissions_assets_and_reconnect(self):
        with temp_dir("team-two-processes") as root:
            database = root / "host" / "team.sqlite3"
            admin_password = "temporary-admin-2026"
            member_password = "temporary-member-2026"
            viewer_password = "temporary-viewer-2026"
            fixture = TeamService(database)
            fixture.register("admin", admin_password)
            fixture.register("member", member_password)
            fixture.register("viewer", viewer_password)

            image = root / "attachment.png"
            Image.new("RGB", (16, 16), "#3b78bf").save(image)
            payload = pack_document({
                "record": {"title": "团队验收样例"},
                "blocks": [{"text": "图文资料原文", "page_no": 1, "meta": {"image_path": str(image)}}],
            })
            digest, = payload["assets"]
            with team_process(database) as (host, port, fingerprint):
                admin = RemoteTeamClient(host, port, fingerprint, root / "admin-cache")
                member = RemoteTeamClient(host, port, fingerprint, root / "member-cache")
                viewer = RemoteTeamClient(host, port, fingerprint, root / "viewer-cache")
                wrong_fingerprint = ("0" if fingerprint[0] != "0" else "1") + fingerprint[1:]
                untrusted = RemoteTeamClient(host, port, wrong_fingerprint, root / "untrusted-cache")
                with self.assertRaisesRegex(PermissionError, "证书指纹不匹配"):
                    untrusted.login("admin", admin_password)

                self.assertEqual(admin.login("admin", admin_password).role, "admin")
                member.login("member", member_password)
                viewer.login("viewer", viewer_password)
                damaged = {**payload, "assets": {digest: base64.b64encode(b"damaged attachment").decode("ascii")}}
                with self.assertRaisesRegex(ProtocolError, "附件校验失败"):
                    member.call("submit", payload=damaged)
                self.assertEqual(member.documents(), [])

                key = member.call("submit", payload=payload)
                member.grant(key, "viewer", "read")
                with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
                    viewer.read(key)
                with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
                    member.review(key, True)
                admin.review(key, True)
                downloaded = viewer.read(key)["blocks"][0]
                self.assertEqual(downloaded["text"], "图文资料原文")
                cached = Path(downloaded["meta"]["image_path"])
                self.assertEqual(cached.parent, (root / "viewer-cache").resolve())
                self.assertEqual(hashlib.sha256(cached.read_bytes()).hexdigest(), digest)
                cached.write_bytes(b"corrupted local cache")
                viewer.read(key)
                self.assertEqual(hashlib.sha256(cached.read_bytes()).hexdigest(), digest)
                with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
                    viewer.revise(key, "没有编辑权限")

                member.grant(key, "viewer", "edit")
                revision = viewer.revise(key, "经过审批的修订正文")
                with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
                    viewer.read(revision)
                admin.review(revision, True)
                self.assertEqual(viewer.read(revision)["blocks"][0]["text"], "经过审批的修订正文")
                viewer.save_answer(key, "问", "答")
                self.assertEqual(member.answers(key), [])
                self.assertEqual(viewer.answers(key)[0]["answer"], "答")

            viewer.adapter.timeout = 2
            with self.assertRaises(OSError):
                viewer.documents()

            with team_process(database, port) as (_, _, restarted_fingerprint):
                self.assertEqual(restarted_fingerprint, fingerprint)
                with self.assertRaisesRegex(ProtocolError, "会话已失效"):
                    viewer.documents()
                viewer.login("viewer", viewer_password)
                self.assertEqual(viewer.answers(key)[0]["answer"], "答")
                self.assertEqual(viewer.read(revision)["blocks"][0]["text"], "经过审批的修订正文")
                member.login("member", member_password)
                member.grant(key, "viewer", "none")
                with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
                    viewer.read(revision)
                member.grant(key, "viewer", "read")
                viewer.read(key)
                member.withdraw(key)
                self.assertEqual(viewer.documents(), [])
                for publication in (key, revision):
                    with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
                        viewer.read(publication)

    def test_scoped_search_filters_candidates_and_checks_each_redirect(self):
        origin = "https://allowed.example.org"
        denied = "https://outside.example.org"
        candidates = [f"{origin}/start", f"{origin}/cross-domain", f"{denied}/from-search"]

        responses = {
            f"{origin}/robots.txt": (200, "text/plain", "User-agent: *\nAllow: /", ""),
            f"{origin}/start": (302, "", "", "/article"),
            f"{origin}/cross-domain": (302, "", "", f"{denied}/from-redirect"),
            f"{origin}/article": (200, "text/html", "<title>正文</title><p>独立验证资料</p>", ""),
        }
        requested = []

        async def fetch(_crawler, url):
            requested.append(url)
            return responses[url]

        with search_fixture(candidates) as (endpoint, queries), patch.object(Crawler, "_fetch_once", fetch):
            pages = search_pages("通知", endpoint, ("allowed.example.org",), Event())

        self.assertEqual(queries, [{"q": ["site:allowed.example.org 通知"], "format": ["json"]}])
        page, = pages
        self.assertEqual(page.url, f"{origin}/article")
        self.assertEqual(page.meta["requested_url"], f"{origin}/start")
        self.assertIn("独立验证资料", page.text)
        self.assertIn(f"{origin}/cross-domain", requested)
        self.assertFalse(any(url.startswith(denied) for url in requested), requested)

    @unittest.skipUnless(os.environ.get("ZHIYUAN_LIVE_WEB_TEST") == "1", "需要显式开启公网验收")
    def test_live_web_fetch_and_public_redirect_boundary(self):
        article = "https://www.iana.org/domains/reserved"
        excluded = "https://example.com/"
        redirect = "https://httpbingo.org/redirect-to?" + urlencode({"url": excluded})
        requests = []
        errors = []
        fetch = Crawler._fetch_once

        async def traced_fetch(crawler, url):
            try:
                response = await fetch(crawler, url)
            except Exception as exc:
                errors.append((url, str(exc)))
                raise
            requests.append((url, response[0], response[3]))
            return response

        with search_fixture([article, redirect, excluded]) as (endpoint, _), patch.object(Crawler, "_fetch_once", traced_fetch):
            pages = search_pages("reserved domains", endpoint, ("www.iana.org", "httpbingo.org"), Event())

        self.assertFalse(errors, errors)
        self.assertEqual([page.url for page in pages], [article], requests)
        self.assertIn("Example", pages[0].text)
        self.assertTrue(any(url == redirect and status in REDIRECT_STATUS and target == excluded
                            for url, status, target in requests), requests)
        self.assertFalse(any(urlsplit(url).hostname == "example.com" for url, *_ in requests), requests)
