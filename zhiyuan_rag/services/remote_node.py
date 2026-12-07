"""Length-prefixed JSON socket protocol and LAN remote adapter."""
from __future__ import annotations

import hmac
import hashlib
from contextlib import ExitStack
import json
import socket
import socketserver
import struct
from threading import Thread
from typing import Any, Callable
from uuid import uuid4

HEADER = struct.Struct("!I")
MAX_FRAME = 8 * 1024 * 1024
PROTOCOL_VERSION = 1


class ProtocolError(RuntimeError):
    pass


def _recv_exact(connection: socket.socket, length: int) -> bytes:
    data = bytearray()
    while len(data) < length:
        block = connection.recv(length - len(data))
        if not block:
            raise EOFError("连接在帧结束前关闭")
        data.extend(block)
    return bytes(data)


def send_frame(connection: socket.socket, message: dict[str, Any], max_frame: int = MAX_FRAME) -> None:
    payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > max_frame:
        raise ProtocolError("JSON 帧超过大小上限")
    connection.sendall(HEADER.pack(len(payload)) + payload)


def recv_frame(connection: socket.socket, max_frame: int = MAX_FRAME) -> dict[str, Any]:
    length = HEADER.unpack(_recv_exact(connection, HEADER.size))[0]
    if length <= 0 or length > max_frame:
        raise ProtocolError(f"非法帧长度：{length}")
    try:
        value = json.loads(_recv_exact(connection, length).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("帧不是有效的 UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ProtocolError("帧顶层必须是 JSON 对象")
    return value


class _ThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    tls_context = None

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(30)
        return connection, address


class RemoteNodeServer:
    def __init__(self, handler: Callable[[dict[str, Any]], Any], host: str = "127.0.0.1",
                 port: int = 0, token: str | None = None, timeout: float = 30.0, tls_context=None):
        self.handler = handler
        self.token = token
        self.timeout = timeout
        owner = self

        class RequestHandler(socketserver.BaseRequestHandler):
            def setup(self):
                self.request.settimeout(owner.timeout)
                if self.server.tls_context is not None:
                    try:
                        self.request = self.server.tls_context.wrap_socket(self.request, server_side=True)
                    except Exception:
                        self.request.close()
                        raise

            def finish(self):
                try:
                    self.request.close()
                except OSError:
                    pass

            def handle(self):
                self.request.settimeout(owner.timeout)
                while True:
                    try:
                        request = recv_frame(self.request)
                    except EOFError:
                        return
                    except Exception as exc:
                        owner._send_error(self.request, None, "BAD_FRAME", str(exc))
                        return
                    request_id = request.get("id")
                    try:
                        owner._validate(request)
                        result = owner.handler(request["payload"])
                        send_frame(self.request, {
                            "v": PROTOCOL_VERSION, "id": request_id,
                            "ok": True, "result": result,
                        })
                    except PermissionError as exc:
                        owner._send_error(self.request, request_id, "UNAUTHORIZED", str(exc))
                    except Exception as exc:
                        owner._send_error(self.request, request_id, "REMOTE_ERROR", str(exc))

        self._server = _ThreadingServer((host, port), RequestHandler)
        self._server.tls_context = tls_context
        self._thread: Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    def _validate(self, request: dict[str, Any]) -> None:
        if request.get("v") != PROTOCOL_VERSION or request.get("type") != "request":
            raise ProtocolError("不支持的协议版本或消息类型")
        if not isinstance(request.get("id"), str) or not isinstance(request.get("payload"), dict):
            raise ProtocolError("请求缺少 id 或 payload")
        if self.token is not None and not hmac.compare_digest(str(request.get("token", "")), self.token):
            raise PermissionError("远程节点令牌无效")

    @staticmethod
    def _send_error(connection: socket.socket, request_id: str | None, code: str, message: str) -> None:
        send_frame(connection, {
            "v": PROTOCOL_VERSION, "id": request_id, "ok": False,
            "error": {"code": code, "message": message},
        })

    def start(self) -> "RemoteNodeServer":
        if self._thread is None:
            self._thread = Thread(target=self._server.serve_forever, name="zhiyuan-remote-node", daemon=True)
            self._thread.start()
        return self

    def close(self) -> None:
        if self._thread is not None:
            self._server.shutdown()
            self._thread.join(timeout=5)
            self._thread = None
        self._server.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, traceback):
        self.close()


class RemoteAdapter:
    def __init__(self, host: str, port: int, token: str | None = None, timeout: float = 30.0,
                 tls_context=None, certificate_sha256=None):
        self.host = host
        self.port = port
        self.token = token
        self.timeout = timeout
        self.tls_context = tls_context
        self.certificate_sha256 = certificate_sha256

    def request(self, payload: dict[str, Any]) -> Any:
        request_id = uuid4().hex
        with ExitStack() as stack:
            connection = stack.enter_context(socket.create_connection((self.host, self.port), timeout=self.timeout))
            connection.settimeout(self.timeout)
            if self.tls_context is not None:
                connection = stack.enter_context(self.tls_context.wrap_socket(connection, server_hostname=self.host))
            if self.certificate_sha256 is not None:
                actual = hashlib.sha256(connection.getpeercert(binary_form=True)).hexdigest()
                if not hmac.compare_digest(actual, self.certificate_sha256):
                    raise PermissionError("远程节点证书指纹不匹配")
            send_frame(connection, {
                "v": PROTOCOL_VERSION, "id": request_id, "type": "request",
                "token": self.token, "payload": payload,
            })
            response = recv_frame(connection)
        if response.get("id") != request_id:
            raise ProtocolError("响应 request id 不匹配")
        if not response.get("ok"):
            error = response.get("error", {})
            raise ProtocolError(f"{error.get('code', 'REMOTE_ERROR')}: {error.get('message', '')}")
        return response.get("result")

    def ask(self, question: str, **options) -> Any:
        return self.request({"operation": "ask", "question": question, "options": options})


ALLOWED_REMOTE_OPTIONS = frozenset({"deep", "direct", "vector_only", "verify", "scope"})


def _serialize_value(value):
    if hasattr(value, "__dict__"):
        return {k: _serialize_value(v) for k, v in value.__dict__.items()}
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize_value(v) for v in value]
    return value


def question_service_handler(service) -> Callable[[dict[str, Any]], Any]:
    """Adapt ``QuestionService.events`` to one serializable remote response."""
    def handle(payload):
        if payload.get("operation") != "ask" or not str(payload.get("question", "")).strip():
            raise ValueError("仅支持非空 ask 请求")
        raw_options = payload.get("options", {})
        if not isinstance(raw_options, dict):
            raise ValueError("options 必须为对象")
        if raw_options.get("agent"):
            raise ValueError("工具 Agent 仅在本地问答工作台可用")
        unknown = set(raw_options) - ALLOWED_REMOTE_OPTIONS
        if unknown:
            raise ValueError(f"远程问答不支持的参数：{', '.join(sorted(unknown))}")
        options = {key: raw_options[key] for key in ALLOWED_REMOTE_OPTIONS if key in raw_options}
        request_id = uuid4().hex
        events = [_serialize_value(event) for event in service.events(request_id, payload["question"], **options)]
        final = events[-1] if events else {"type": "error", "text": "远程节点没有返回事件"}
        return {"final": final, "events": events[:-1]}
    return handle
