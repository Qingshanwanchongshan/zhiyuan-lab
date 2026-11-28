import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread
import unittest

from zhiyuan_rag.infra.downloader import RangeDownloader
from zhiyuan_rag.services.remote_node import ProtocolError, RemoteAdapter, RemoteNodeServer

from ._util import temp_dir


PAYLOAD = ("知源断点续传测试-data-" * 4096).encode("utf-8")


class _RangeHandler(BaseHTTPRequestHandler):
    ranges = []

    def do_GET(self):
        range_header = self.headers.get("Range")
        self.__class__.ranges.append(range_header)
        start = 0
        if range_header:
            start = int(range_header.removeprefix("bytes=").removesuffix("-"))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD)-1}/{len(PAYLOAD)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(PAYLOAD) - start))
        self.send_header("ETag", '"test-payload"')
        self.end_headers()
        self.wfile.write(PAYLOAD[start:])

    def log_message(self, format, *args):
        pass


class NetworkTests(unittest.TestCase):
    def test_http_range_resume_and_streaming_sha256(self):
        with temp_dir("range_download") as folder:
            server = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/model.bin"
                target = folder / "model.bin"
                split = len(PAYLOAD) // 3
                target.with_suffix(".bin.part").write_bytes(PAYLOAD[:split])
                target.with_suffix(".bin.part.json").write_text(
                    json.dumps({"url": url, "etag": '"test-payload"'}), encoding="utf-8",
                )
                progress = []
                RangeDownloader(block_size=1024).download(
                    url, target, expected_sha256=hashlib.sha256(PAYLOAD).hexdigest(),
                    progress=lambda done, total: progress.append((done, total)),
                )
                self.assertEqual(target.read_bytes(), PAYLOAD)
                self.assertEqual(_RangeHandler.ranges[-1], f"bytes={split}-")
                self.assertEqual(progress[-1], (len(PAYLOAD), len(PAYLOAD)))
                self.assertFalse(target.with_suffix(".bin.part.json").exists())
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_length_prefixed_json_remote_adapter_and_auth(self):
        def handler(payload):
            return {"answer": f"收到：{payload['question']}", "options": payload["options"]}

        with RemoteNodeServer(handler, token="lan-secret") as server:
            host, port = server.address
            result = RemoteAdapter(host, port, "lan-secret").ask("截止日期？", deep=True)
            self.assertEqual(result["answer"], "收到：截止日期？")
            self.assertTrue(result["options"]["deep"])
            with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
                RemoteAdapter(host, port, "wrong").ask("越权请求")


if __name__ == "__main__":
    unittest.main()
