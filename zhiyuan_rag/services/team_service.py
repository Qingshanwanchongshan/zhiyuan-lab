"""Account-authenticated sharing of immutable, reviewed document revisions."""

from contextlib import closing
import json
from uuid import uuid4

from ..infra.db import Database, utc_now
from .auth_service import AuthService


class TeamService:
    def __init__(self, path):
        self.database = Database(path)
        self.auth = AuthService(self.database)
        self.principal = None
        with self.database.transaction(immediate=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS team_publications (
                    id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
                    title TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL,
                    state TEXT NOT NULL, created TEXT NOT NULL, reviewer INTEGER,
                    review_note TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS team_grants (
                    publication_id TEXT NOT NULL REFERENCES team_publications(id),
                    user_id INTEGER NOT NULL REFERENCES users(id), permission TEXT NOT NULL,
                    PRIMARY KEY(publication_id,user_id)
                );
                CREATE TABLE IF NOT EXISTS team_answers (
                    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                    publication_id TEXT NOT NULL REFERENCES team_publications(id),
                    question TEXT NOT NULL, answer TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL
                );
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(team_publications)")}
            if "root_id" not in columns:
                db.execute("ALTER TABLE team_publications ADD COLUMN root_id TEXT")
                db.execute("UPDATE team_publications SET root_id=id WHERE root_id IS NULL")

    def register(self, username, password):
        with closing(self.database.connect()) as db:
            first = db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        return self.auth.register(username, password, role="admin" if first else "user")

    def login(self, username, password):
        self.principal = None
        self.principal = self.auth.login(username, password)
        return self.principal

    def logout(self):
        self.principal = None

    def _actor(self, db):
        if self.principal is None:
            raise PermissionError("请先登录团队账号")
        row = db.execute("SELECT * FROM users WHERE id=?", (self.principal.user_id,)).fetchone()
        if row is None or row["disabled"]:
            raise PermissionError("账号不可用，请重新登录")
        return row

    def _document(self, db, key, *, edit=False):
        actor = self._actor(db)
        row = db.execute("SELECT * FROM team_publications WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("共享文档不存在")
        if actor["role"] == "admin" or actor["id"] == row["owner_id"]:
            return row
        grant = db.execute("SELECT permission FROM team_grants WHERE publication_id=? AND user_id=?",
                           (row["root_id"], actor["id"])).fetchone()
        if row["state"] != "published" or grant is None or (edit and grant["permission"] != "edit"):
            raise PermissionError("没有该文档的访问权限")
        return row

    def documents(self):
        with closing(self.database.connect()) as db:
            actor = self._actor(db)
            return [dict(row) for row in db.execute("""
                SELECT p.*,u.username AS owner FROM team_publications p JOIN users u ON u.id=p.owner_id
                WHERE ?='admin' OR p.owner_id=? OR (p.state='published' AND EXISTS (
                    SELECT 1 FROM team_grants g WHERE g.publication_id=p.root_id AND g.user_id=?))
                ORDER BY p.created DESC
            """, (actor["role"], actor["id"], actor["id"]))]

    def submit(self, service, doc_id):
        service.sync_workspace()
        with service.workspace.connect() as source:
            row = source.execute("SELECT r.* FROM revisions r JOIN library l ON r.id=l.revision WHERE l.doc_id=?", (doc_id,)).fetchone()
            if row is None:
                raise ValueError("文档已移除，请刷新")
            revision = row["id"]
            record = json.loads(row["document"])
            payload = {"record": record, "blocks": json.loads(row["blocks"])}
        return self.submit_payload(payload, revision)

    def submit_payload(self, payload, revision=1):
        if not isinstance(payload, dict) or not isinstance(payload.get("record"), dict) or not isinstance(payload.get("blocks"), list):
            raise ValueError("共享资料结构无效")
        record = payload["record"]
        if not isinstance(record.get("title"), str) or any(not isinstance(block, dict) or not isinstance(block.get("text"), str) for block in payload["blocks"]):
            raise ValueError("共享资料缺少标题或正文")
        if type(revision) is not int or revision < 1 or any(
            type(block.get("page_no")) is not int or block["page_no"] < 0 or
            not isinstance(block.get("meta", {}), dict) for block in payload["blocks"]
        ):
            raise ValueError("共享资料的版本、页码或区域信息无效")
        key = uuid4().hex
        with self.database.transaction(immediate=True) as db:
            actor = self._actor(db)
            db.execute("INSERT INTO team_publications(id,owner_id,title,revision,payload,state,created,root_id) VALUES(?,?,?,?,?,?,?,?)",
                       (key, actor["id"], record["title"], revision, json.dumps(payload, ensure_ascii=False), "pending", utc_now(), key))
            self.database.audit(db, actor["id"], "document.submit", "publication", key, "ok")
        return key

    def save_answer(self, key, question, answer, status="unverified", request_id=None):
        if not isinstance(question, str) or not question.strip() or not isinstance(answer, str):
            raise ValueError("问答内容格式无效")
        if status not in {"unverified", "cancelled", "failed"}:
            raise ValueError("未知问答状态")
        with self.database.transaction(immediate=True) as db:
            self._document(db, key)
            actor = self._actor(db)
            identity = request_id or uuid4().hex
            existing = db.execute("SELECT user_id,publication_id FROM team_answers WHERE id=?", (identity,)).fetchone()
            if existing and (existing["user_id"] != actor["id"] or existing["publication_id"] != key):
                raise PermissionError("问答请求标识已被使用")
            db.execute("INSERT INTO team_answers VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                       (identity, actor["id"], key, question, answer, status, utc_now()))
        return identity

    def answers(self, key):
        with closing(self.database.connect()) as db:
            self._document(db, key)
            actor = self._actor(db)
            return [dict(row) for row in db.execute("SELECT * FROM team_answers WHERE publication_id=? AND user_id=? ORDER BY created DESC",
                                                   (key, actor["id"]))]

    def read(self, key):
        with closing(self.database.connect()) as db:
            return json.loads(self._document(db, key)["payload"])

    def revise(self, key, text):
        if not text.strip():
            raise ValueError("修订正文不能为空")
        with self.database.transaction(immediate=True) as db:
            row = self._document(db, key, edit=True)
            actor = self._actor(db)
            payload = json.loads(row["payload"])
            payload["blocks"] = [{"text": text, "page_no": 0, "meta": {}, "heading_path": [],
                                  "char_start": 0, "char_end": len(text), "doc_id": key, "kind": "text"}]
            new_key = uuid4().hex
            next_revision = db.execute("SELECT MAX(revision)+1 FROM team_publications WHERE root_id=?",
                                       (row["root_id"],)).fetchone()[0]
            db.execute("INSERT INTO team_publications(id,owner_id,title,revision,payload,state,created,root_id) VALUES(?,?,?,?,?,?,?,?)",
                       (new_key, row["owner_id"], row["title"], next_revision,
                        json.dumps(payload, ensure_ascii=False), "pending", utc_now(), row["root_id"]))
            self.database.audit(db, actor["id"], "document.revise", "publication", new_key, "ok")
            return new_key

    def grant(self, key, username, permission):
        if permission not in {"read", "edit", "none"}:
            raise ValueError("未知权限")
        with self.database.transaction(immediate=True) as db:
            actor = self._actor(db)
            row = self._document(db, key)
            if actor["role"] != "admin" and actor["id"] != row["owner_id"]:
                raise PermissionError("只有文档所有者或管理员可以授权")
            user = db.execute("SELECT id FROM users WHERE username=? COLLATE NOCASE AND disabled=0", (username.strip(),)).fetchone()
            if user is None:
                raise ValueError("账号不存在或已停用")
            db.execute("DELETE FROM team_grants WHERE publication_id=? AND user_id=?", (row["root_id"], user["id"]))
            if permission != "none":
                db.execute("INSERT INTO team_grants VALUES(?,?,?)", (row["root_id"], user["id"], permission))
            self.database.audit(db, actor["id"], "document.grant", "publication", key, "ok", permission)

    def review(self, key, approved, note=""):
        if type(approved) is not bool or not isinstance(note, str):
            raise ValueError("审核结果格式无效")
        with self.database.transaction(immediate=True) as db:
            actor = self._actor(db)
            if actor["role"] != "admin":
                raise PermissionError("只有管理员可以审核发布")
            row = self._document(db, key)
            if row["state"] != "pending":
                raise ValueError("该版本已审核，请刷新列表")
            state = "published" if approved else "rejected"
            db.execute("UPDATE team_publications SET state=?,reviewer=?,review_note=? WHERE id=?",
                       (state, actor["id"], note, key))
            self.database.audit(db, actor["id"], "document.review", "publication", key, state, note)

    def withdraw(self, key):
        with self.database.transaction(immediate=True) as db:
            actor = self._actor(db)
            row = self._document(db, key)
            if actor["role"] != "admin" and actor["id"] != row["owner_id"]:
                raise PermissionError("只有文档所有者或管理员可以撤回")
            db.execute("UPDATE team_publications SET state='withdrawn' WHERE root_id=?", (row["root_id"],))
            self.database.audit(db, actor["id"], "document.withdraw", "publication", key, "ok")
