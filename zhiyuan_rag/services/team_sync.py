"""TLS-pinned team node using the existing framed socket transport."""

import base64
from copy import copy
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
from .team_service import TeamService, workspace_payload
from ..core.vision_backend import image_content


def pack_document(payload):
    payload = json.loads(json.dumps(payload))
    assets = {}
    for block in payload["blocks"]:
        block["doc_id"] = ""
        meta = block.get("meta", {})
        image = meta.pop("image_path", None)
        if image and Path(image).is_file():
            encoded = image_content(image)["image_url"]["url"].split(",", 1)[1]
            digest = hashlib.sha256(base64.b64decode(encoded)).hexdigest()
            assets[digest] = encoded
            meta["asset_id"] = digest
    payload["record"]["path"] = ""
    payload["record"]["doc_id"] = ""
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
        self.lock = Lock()
        self.node = RemoteNodeServer(self.handle, host, port, tls_context=context)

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

    def handle(self, request):
        operation = request.get("operation")
        # Connections are opened per transaction. Keep the request principal private
        # while reusing the database initialized at node startup.
        team = copy(self.team)
        arguments = request.get("arguments", {})
        if not isinstance(arguments, dict):
            raise ValueError("请求参数无效")
        if operation == "register":
            code = arguments.get("invite_code")
            if not isinstance(code, str) or not code.strip():
                raise ValueError("远程注册需要有效的组邀请码")
            team.register(arguments["username"], arguments["password"], code)
            return True
        if operation == "login":
            principal = team.login(arguments["username"], arguments["password"])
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
        actions = {"groups": team.groups, "create_group": team.create_group, "join_group": team.join_group,
                   "members": team.members, "rotate_invite": team.rotate_invite,
                   "set_member_role": team.set_member_role, "remove_member": team.remove_member,
                   "permissions": team.permissions, "set_permissions": team.set_permissions,
                   "documents": team.documents, "revise": team.revise, "grant": team.grant,
                   "review": team.review, "withdraw": team.withdraw, "answers": team.answers,
                   "save_answer": team.save_answer}
        if operation == "read":
            return pack_document(team.read(arguments["key"]))
        if operation == "submit":
            group_id = arguments.get("group_id")
            with team.database.transaction() as db:
                team._member(db, group_id)
            payload = unpack_document(arguments["payload"], self.path.parent / "team-assets")
            return team.submit_payload(payload, arguments.get("revision", 1), group_id=group_id)
        if operation not in actions:
            raise ValueError("不支持的团队操作")
        return actions[operation](**arguments)


class RemoteTeamClient:
    def __init__(self, host, port, fingerprint, cache):
        fingerprint = fingerprint.lower().replace(":", "").strip()
        if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise ValueError("请输入服务端显示的完整 SHA256 证书指纹")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.adapter = RemoteAdapter(host, port, timeout=10, tls_context=context, certificate_sha256=fingerprint)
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

    def register(self, username, password, invite_code=""):
        return self.call("register", username=username, password=password, invite_code=invite_code)

    def groups(self):
        return self.call("groups")

    def create_group(self, name):
        return self.call("create_group", name=name)

    def join_group(self, invite_code):
        return self.call("join_group", invite_code=invite_code)

    def members(self, group_id):
        return self.call("members", group_id=group_id)

    def rotate_invite(self, group_id):
        return self.call("rotate_invite", group_id=group_id)

    def set_member_role(self, group_id, username, role):
        return self.call("set_member_role", group_id=group_id, username=username, role=role)

    def remove_member(self, group_id, username):
        return self.call("remove_member", group_id=group_id, username=username)

    def documents(self, group_id=None):
        return self.call("documents", group_id=group_id)

    def read(self, key):
        return unpack_document(self.call("read", key=key), self.cache)

    def submit(self, service, doc_id, group_id):
        return self.submit_payload(workspace_payload(service, doc_id), group_id=group_id)

    def submit_payload(self, payload, revision=1, *, group_id):
        return self.call("submit", payload=pack_document(payload), revision=revision, group_id=group_id)

    def revise(self, key, text):
        return self.call("revise", key=key, text=text)

    def grant(self, key, username, permission):
        return self.call("grant", key=key, username=username, permission=permission)

    def permissions(self, key):
        return self.call("permissions", key=key)

    def set_permissions(self, key, changes):
        return self.call("set_permissions", key=key, changes=changes)

    def review(self, key, approved, note=""):
        return self.call("review", key=key, approved=approved, note=note)

    def withdraw(self, key):
        return self.call("withdraw", key=key)

    def answers(self, key):
        return self.call("answers", key=key)

    def save_answer(self, key, question, answer, status="unverified", request_id=None):
        return self.call("save_answer", key=key, question=question, answer=answer, status=status, request_id=request_id)
