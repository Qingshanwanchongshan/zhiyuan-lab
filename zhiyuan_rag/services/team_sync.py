"""TLS-pinned team node using the existing framed socket transport."""

import base64
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import secrets
import ssl
from threading import Lock
import time

from .remote_node import RemoteAdapter, RemoteNodeServer
from .team_service import TeamService
from ..core.interfaces import Block, DocumentRecord
from ..core.vision_backend import image_content
from .change_radar import analyze_document_impact
from .ingest_service import PreparedDocument

ASSET_CHUNK_BYTES = 1536 * 1024  # 1.5 MiB raw (~2 MiB base64), well below 8 MiB frame limit
INLINE_ASSET_THRESHOLD = 3 * 1024 * 1024  # 3 MiB combined base64 before switching to chunked transfer
MAX_LOGIN_FAILURES = 5
LOGIN_LOCKOUT_SECONDS = 60.0


def pack_document(payload):
    payload = json.loads(json.dumps(payload))
    assets = {}
    for block in payload["blocks"]:
        meta = block.get("meta", {})
        image = meta.pop("image_path", None)
        if image and Path(image).is_file():
            encoded = image_content(image)["image_url"]["url"].split(",", 1)[1]
            digest = hashlib.sha256(base64.b64decode(encoded)).hexdigest()
            assets[digest] = encoded
            meta["asset_id"] = digest
    payload["record"]["path"] = ""
    payload["assets"] = assets
    return payload


def unpack_document(payload, directory):
    payload = json.loads(json.dumps(payload))
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    assets = payload.pop("assets", {})
    for digest, encoded in assets.items():
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("附件标识无效")
        content = base64.b64decode(encoded, validate=True)
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("同步附件校验失败")
        target = directory / f"{digest}.jpg"
        if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            temporary = directory / f"{digest}-{secrets.token_hex(8)}.tmp"
            temporary.write_bytes(content)
            temporary.replace(target)
    for block in payload["blocks"]:
        meta = block.setdefault("meta", {})
        meta.pop("image_path", None)
        if meta.get("asset_id") in assets:
            meta["image_path"] = str((directory / f'{meta["asset_id"]}.jpg').resolve())
    return payload


def certificate(directory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = directory / "node.crt", directory / "node.key"
    if not cert_path.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Zhiyuan team node")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(days=3650)).sign(key, hashes.SHA256()))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    return cert_path, key_path, cert.fingerprint(hashes.SHA256()).hex()


class TeamSyncServer:
    def __init__(self, path, host="127.0.0.1", port=8765):
        self.path = Path(path)
        self.team = TeamService(path)
        from contextlib import closing
        with closing(self.team.database.connect()) as db:
            if not db.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
                raise ValueError("请先在本机注册管理员账号，再启动团队节点")
        cert, key, self.fingerprint = certificate(self.path.parent / "team-tls")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        self.sessions = {}
        self._login_failures = {}
        self._uploads = {}
        self.lock = Lock()
        self.node = RemoteNodeServer(self.handle, host, port, tls_context=context)

    def _session_team(self, principal=None):
        """Lightweight TeamService view sharing the initialized Database (avoids per-request DDL lock)."""
        view = object.__new__(TeamService)
        view.database = self.team.database
        view.auth = self.team.auth
        view.principal = principal
        return view

    def start(self):
        self.node.start()
        return self

    @property
    def address(self):
        return self.node.address

    def close(self):
        self.node.close()
        with self.lock:
            self.sessions.clear()
            self._uploads.clear()

    def _check_rate_limit(self, username: str) -> None:
        key = username.strip().casefold()
        now = time.monotonic()
        with self.lock:
            failures, locked_until = self._login_failures.get(key, (0, 0.0))
            if locked_until > now:
                remaining = int(locked_until - now) + 1
                raise PermissionError(f"登录失败次数过多，请 {remaining} 秒后再试")

    def _record_login_result(self, username: str, ok: bool) -> None:
        key = username.strip().casefold()
        now = time.monotonic()
        with self.lock:
            if ok:
                self._login_failures.pop(key, None)
                return
            failures, _ = self._login_failures.get(key, (0, 0.0))
            failures += 1
            locked_until = now + LOGIN_LOCKOUT_SECONDS if failures >= MAX_LOGIN_FAILURES else 0.0
            self._login_failures[key] = (failures, locked_until)

    def handle(self, request):
        operation = request.get("operation")
        team = self._session_team()
        arguments = request.get("arguments", {})
        if not isinstance(arguments, dict):
            raise ValueError("请求参数无效")
        if operation == "login":
            username = str(arguments.get("username", ""))
            password = str(arguments.get("password", ""))
            self._check_rate_limit(username)
            try:
                principal = team.login(username, password)
            except PermissionError:
                self._record_login_result(username, False)
                raise
            self._record_login_result(username, True)
            token = secrets.token_urlsafe(32)
            with self.lock:
                self.sessions = {key: value for key, value in self.sessions.items() if value[1] > time.monotonic()}
                self.sessions[token] = (principal, time.monotonic() + 8 * 3600)
            return {"token": token, "principal": asdict(principal)}
        token = request.get("session")
        with self.lock:
            session = self.sessions.get(token)
        if session is None or session[1] <= time.monotonic():
            raise PermissionError("会话已失效，请重新登录")
        team.principal = session[0]
        if operation == "logout":
            with self.lock:
                self.sessions.pop(token, None)
            return True
        if operation == "put_asset_chunk":
            return self._put_asset_chunk(arguments)
        if operation == "get_asset_chunk":
            return self._get_asset_chunk(team, arguments)
        actions = {"documents": team.documents, "revise": team.revise, "grant": team.grant,
                   "review": team.review, "withdraw": team.withdraw, "answers": team.answers,
                   "save_answer": team.save_answer}
        if operation == "documents":
            return [{key: value for key, value in row.items() if key != "payload"} for row in team.documents()]
        if operation == "read":
            packed = pack_document(team.read(arguments["key"]))
            if arguments.get("chunked") or sum(len(v) for v in packed.get("assets", {}).values()) > INLINE_ASSET_THRESHOLD:
                manifest = {}
                assets_dir = self.path.parent / "team-assets"
                assets_dir.mkdir(parents=True, exist_ok=True)
                for digest, encoded in packed.get("assets", {}).items():
                    raw = base64.b64decode(encoded)
                    target = assets_dir / f"{digest}.jpg"
                    if not target.exists():
                        target.write_bytes(raw)
                    manifest[digest] = len(raw)
                packed["assets"] = {}
                packed["chunked_assets"] = manifest
            return packed
        if operation == "submit":
            payload = arguments["payload"]
            chunked = payload.pop("chunked_assets", None) if isinstance(payload, dict) else None
            assets_dir = self.path.parent / "team-assets"
            if chunked:
                assets = payload.setdefault("assets", {})
                for digest in chunked:
                    if not re.fullmatch(r"[0-9a-f]{64}", str(digest)):
                        raise ValueError("附件标识无效")
                    target = assets_dir / f"{digest}.jpg"
                    if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                        raise ValueError("分块附件缺失或校验失败")
                    assets[digest] = base64.b64encode(target.read_bytes()).decode("ascii")
            unpacked = unpack_document(payload, assets_dir)
            return team.submit_payload(unpacked, arguments.get("revision", 1))
        if operation not in actions:
            raise ValueError("不支持的团队操作")
        return actions[operation](**arguments)

    def _put_asset_chunk(self, arguments):
        digest = str(arguments.get("digest", ""))
        index = arguments.get("index")
        total = arguments.get("total")
        data = arguments.get("data", "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("附件标识无效")
        if type(index) is not int or type(total) is not int or not (0 <= index < total <= 512):
            raise ValueError("分块序号无效")
        raw = base64.b64decode(data, validate=True)
        if len(raw) > ASSET_CHUNK_BYTES + 1024:
            raise ValueError("单块大小超出限制")
        with self.lock:
            bucket = self._uploads.setdefault(digest, {})
            bucket[index] = raw
            complete = len(bucket) == total
            merged = b"".join(bucket[i] for i in range(total)) if complete else None
            if complete:
                self._uploads.pop(digest, None)
        if merged is not None:
            if hashlib.sha256(merged).hexdigest() != digest:
                raise ValueError("分块附件合并后 SHA256 校验失败")
            assets_dir = self.path.parent / "team-assets"
            assets_dir.mkdir(parents=True, exist_ok=True)
            target = assets_dir / f"{digest}.jpg"
            tmp = assets_dir / f"{digest}-{secrets.token_hex(6)}.tmp"
            tmp.write_bytes(merged)
            tmp.replace(target)
        return {"complete": complete}

    def _get_asset_chunk(self, team, arguments):
        key = arguments.get("key")
        digest = str(arguments.get("digest", ""))
        offset = arguments.get("offset", 0)
        size = arguments.get("size", ASSET_CHUNK_BYTES)
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("附件标识无效")
        if type(offset) is not int or offset < 0 or type(size) is not int or not (1 <= size <= ASSET_CHUNK_BYTES):
            raise ValueError("分块范围无效")
        # Verify caller still has read permission on the publication
        team.read(key)
        target = self.path.parent / "team-assets" / f"{digest}.jpg"
        if not target.is_file():
            raise ValueError("附件不存在")
        raw = target.read_bytes()
        chunk = raw[offset:offset + size]
        return {
            "data": base64.b64encode(chunk).decode("ascii"),
            "total": len(raw),
            "eof": offset + len(chunk) >= len(raw),
        }


class RemoteTeamClient:
    def __init__(self, host, port, fingerprint, cache):
        fingerprint = fingerprint.lower().replace(":", "").strip()
        if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise ValueError("请输入服务端显示的完整 SHA256 证书指纹")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.adapter = RemoteAdapter(host, port, tls_context=context, certificate_sha256=fingerprint)
        self.cache = Path(cache)
        self.token = None
        self.principal = None

    def call(self, operation, **arguments):
        return self.adapter.request({"operation": operation, "arguments": arguments, "session": self.token})

    def login(self, username, password):
        from ..infra.security import Principal
        self.token = None
        self.principal = None
        result = self.call("login", username=username, password=password)
        self.token = result["token"]
        self.principal = Principal(**result["principal"])
        return self.principal

    def logout(self):
        try:
            if self.token:
                self.call("logout")
        finally:
            self.token = self.principal = None

    def register(self, username, password):
        raise ValueError("远程账号请由服务端在本机注册后使用")

    def documents(self):
        return self.call("documents")

    def read(self, key):
        payload = self.call("read", key=key)
        chunked = payload.pop("chunked_assets", None) if isinstance(payload, dict) else None
        if chunked:
            assets = payload.setdefault("assets", {})
            for digest, total_len in chunked.items():
                buf = bytearray()
                offset = 0
                while True:
                    part = self.call("get_asset_chunk", key=key, digest=digest, offset=offset, size=ASSET_CHUNK_BYTES)
                    buf.extend(base64.b64decode(part["data"]))
                    offset = len(buf)
                    if part.get("eof") or offset >= total_len:
                        break
                if hashlib.sha256(buf).hexdigest() != digest:
                    raise ValueError("分块下载附件校验失败")
                assets[digest] = base64.b64encode(bytes(buf)).decode("ascii")
        return unpack_document(payload, self.cache)

    def submit(self, service, doc_id):
        with service.workspace.connect() as db:
            row = db.execute("SELECT r.* FROM revisions r JOIN library l ON l.revision=r.id WHERE l.doc_id=?", (doc_id,)).fetchone()
        if row is None:
            raise ValueError("文档已移除")
        payload = {"record": json.loads(row["document"]), "blocks": json.loads(row["blocks"])}
        packed = pack_document(payload)
        if sum(len(v) for v in packed.get("assets", {}).values()) > INLINE_ASSET_THRESHOLD:
            chunked_list = []
            for digest, encoded in list(packed["assets"].items()):
                raw = base64.b64decode(encoded)
                total = max(1, (len(raw) + ASSET_CHUNK_BYTES - 1) // ASSET_CHUNK_BYTES)
                for idx in range(total):
                    slice_bytes = raw[idx * ASSET_CHUNK_BYTES:(idx + 1) * ASSET_CHUNK_BYTES]
                    self.call(
                        "put_asset_chunk",
                        digest=digest,
                        index=idx,
                        total=total,
                        data=base64.b64encode(slice_bytes).decode("ascii"),
                    )
                chunked_list.append(digest)
            packed["assets"] = {}
            packed["chunked_assets"] = chunked_list
        return self.call("submit", payload=packed, revision=row["id"])

    def revise(self, key, text):
        return self.call("revise", key=key, text=text)

    def grant(self, key, username, permission):
        return self.call("grant", key=key, username=username, permission=permission)

    def review(self, key, approved, note=""):
        return self.call("review", key=key, approved=approved, note=note)

    def withdraw(self, key):
        return self.call("withdraw", key=key)

    def answers(self, key):
        return self.call("answers", key=key)

    def save_answer(self, key, question, answer, status="unverified", request_id=None):
        return self.call("save_answer", key=key, question=question, answer=answer, status=status, request_id=request_id)


def pull_published_to_workspace(service, team_client, *, keys=None, cancelled=None) -> dict:
    """Incrementally pull published team documents into the local workspace (shared layer) without touching private docs."""
    if service.workspace is None:
        raise RuntimeError("当前未启用持久化工作区，无法同步团队文档")
    with service.workspace.connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS team_sync_state (
                root_id TEXT PRIMARY KEY,
                publication_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                local_doc_id TEXT NOT NULL,
                title TEXT NOT NULL,
                synced_at TEXT NOT NULL
            )
        """)
        existing = {
            row["root_id"]: dict(row)
            for row in db.execute("SELECT * FROM team_sync_state")
        }

    docs = team_client.documents()
    selected = set(keys) if keys is not None else None
    latest_by_root: dict[str, dict] = {}
    for row in docs:
        if row.get("state") != "published":
            continue
        if selected is not None and row["id"] not in selected:
            continue
        root_id = row.get("root_id") or row["id"]
        prev = latest_by_root.get(root_id)
        if prev is None or int(row.get("revision", 0)) > int(prev.get("revision", 0)):
            latest_by_root[root_id] = row

    summary = {"pulled": 0, "skipped": 0, "failed": 0, "impacts": [], "details": []}
    service.sync_workspace()

    for root_id, row in latest_by_root.items():
        if cancelled is not None and cancelled.is_set():
            break
        pub_id = row["id"]
        rev = int(row.get("revision", 1))
        prev_state = existing.get(root_id)
        local_doc_id = prev_state["local_doc_id"] if prev_state else f"team:{root_id}"
        if prev_state and prev_state["publication_id"] == pub_id and local_doc_id in service.store.documents:
            summary["skipped"] += 1
            continue
        try:
            payload = team_client.read(pub_id)
            raw_record = payload["record"]
            raw_blocks = payload["blocks"]
            blocks = []
            offset = 0
            for item in raw_blocks:
                text = str(item.get("text", ""))
                if not text.strip():
                    continue
                start = offset
                end = offset + len(text)
                blocks.append(Block(
                    doc_id=local_doc_id,
                    page_no=int(item.get("page_no", 0)),
                    heading_path=tuple(item.get("heading_path") or ()),
                    char_start=start,
                    char_end=end,
                    text=text,
                    kind=str(item.get("kind", "text")),
                    meta={**(item.get("meta") or {}), "layer": "team_shared", "team_root_id": root_id},
                ))
                offset = end + 1
            if not blocks:
                raise ValueError("团队文档不包含可索引正文")
            chunks = service.ingest.splitter.split(
                blocks, child=service.ingest.child, parent=service.ingest.parent,
            )
            vectors = service.ingest.encode_chunks(chunks)
            content_digest = hashlib.sha256(
                "\n".join(b.text for b in blocks).encode("utf-8")
            ).hexdigest()
            title = str(raw_record.get("title") or row.get("title") or "团队文档")
            record = DocumentRecord(
                doc_id=local_doc_id,
                path=str(raw_record.get("path") or f"team://{root_id}"),
                title=title,
                fmt=str(raw_record.get("fmt") or "md"),
                content_hash=content_digest,
                page_count=max((b.page_no for b in blocks), default=0),
                status="synced",
            )
            prepared = PreparedDocument(
                record=record, blocks=blocks, chunks=chunks, vectors=vectors,
                origin=f"[团队] {title}",
            )
            expected = service.store.documents.get(local_doc_id)
            with service._lock:
                with service.workspace.connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    service._sync(db)
                    service.workspace.add_document(
                        db, prepared, service.embedding_key or "",
                        action="团队同步更新" if expected is not None else "团队同步拉取",
                    )
                    service.ingest.commit(prepared)
                    service.origins[local_doc_id] = prepared.origin
                    service._version = service.workspace.version(db)
                    db.execute(
                        """INSERT INTO team_sync_state(root_id, publication_id, revision, local_doc_id, title, synced_at)
                           VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT(root_id) DO UPDATE SET
                             publication_id=excluded.publication_id,
                             revision=excluded.revision,
                             local_doc_id=excluded.local_doc_id,
                             title=excluded.title,
                             synced_at=excluded.synced_at""",
                        (root_id, pub_id, rev, local_doc_id, title, datetime.now(timezone.utc).isoformat(timespec="seconds")),
                    )
            impact = analyze_document_impact(service, local_doc_id)
            summary["pulled"] += 1
            summary["impacts"].append(impact)
            summary["details"].append(f"已同步《{title}》(v{rev}) · {impact.diff_summary}")
        except Exception as exc:
            summary["failed"] += 1
            summary["details"].append(f"同步失败《{row.get('title', pub_id)}》：{exc}")
    return summary
