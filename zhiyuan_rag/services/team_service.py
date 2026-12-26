"""Reviewed revisions with group-scoped membership and per-document access."""

import json
from uuid import uuid4

from ..infra.db import utc_now
from .team_groups import TeamDirectory


PERMISSIONS = ("none", "view", "read", "edit")


def workspace_payload(service, doc_id):
    service.sync_workspace()
    with service.workspace.connect() as source:
        row = source.execute("""SELECT r.document,r.blocks FROM revisions r
                             JOIN library l ON r.id=l.revision WHERE l.doc_id=?""", (doc_id,)).fetchone()
    if row is None:
        raise ValueError("文档已移除，请刷新")
    return {"record": json.loads(row["document"]), "blocks": json.loads(row["blocks"])}


def text_payload(title, text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("正文不能为空")
    return {"record": {"title": title, "fmt": "txt"},
            "blocks": [{"text": text, "page_no": 0, "meta": {}, "heading_path": [],
                        "char_start": 0, "char_end": len(text), "kind": "text"}]}


def file_payload(path):
    from dataclasses import asdict
    from pathlib import Path
    from ..core.parser import DocumentParser

    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md", ".markdown"}:
        try:
            body = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            body = path.read_text(encoding="gb18030")
        payload = text_payload(path.name, body)
        payload["record"]["fmt"] = suffix[1:]
        return payload
    if suffix not in {".pdf", ".docx"}:
        raise ValueError("支持 TXT、Markdown、Word（DOCX）和 PDF 文件")
    blocks = DocumentParser().parse(path)
    if not blocks:
        raise ValueError("未提取到正文。扫描件请先导入知识库识别，再从知识库添加")
    return {"record": {"title": path.name, "fmt": suffix[1:]}, "blocks": [asdict(b) for b in blocks]}


# Keep payloads out of listings, including on the local client. Compute write eligibility
# against the current database snapshot for both the editor and the write transaction.
_ACCESS = """
    SELECT p.id,p.root_id,p.group_id,p.title,p.revision,p.state,p.created,p.review_note,
           owner.username AS owner,author.username AS author,m.role,
           p.author_id=m.user_id AS mine,COALESCE(g.permission,'none') AS permission,
           NOT EXISTS (SELECT 1 FROM team_publications x WHERE x.root_id=p.root_id
                       AND (x.state='pending' OR (x.state='published' AND x.revision>p.revision)
                            OR (p.state='rejected' AND x.revision>p.revision))) AS current_base
    FROM team_publications p JOIN team_members m ON m.group_id=p.group_id AND m.user_id=?
    JOIN users owner ON owner.id=p.owner_id JOIN users author ON author.id=p.author_id
    LEFT JOIN team_grants g ON g.publication_id=p.root_id AND g.user_id=m.user_id
"""


def _access(row):
    admin = row["role"] == "admin"
    permission = "edit" if admin else row["permission"]
    if permission not in PERMISSIONS or permission == "none":
        return None
    if not admin and row["state"] != "published":
        if row["state"] not in {"pending", "rejected"} or not row["mine"] or permission != "edit":
            return None
    item = dict(row)
    item["permission"] = permission
    item["can_read"] = permission in {"read", "edit"}
    item["can_edit"] = (permission == "edit" and bool(row["current_base"])
                        and row["state"] in {"published", "rejected"})
    if not item["can_read"]:
        item.pop("review_note")
    del item["current_base"], item["mine"]
    return item


class TeamService(TeamDirectory):
    def _document(self, db, key, *, edit=False, admin=False):
        actor = self._actor(db)
        row = db.execute(_ACCESS + " WHERE p.id=?", (actor["id"], key)).fetchone()
        doc = _access(row) if row else None
        if not doc or not doc["can_read"]:
            raise PermissionError("无权读取该文档，请联系组管理员")
        if admin and doc["role"] != "admin":
            raise PermissionError("仅组管理员可执行此操作")
        if edit:
            if doc["permission"] != "edit":
                raise PermissionError("没有该文档的写入权限")
            if not doc["can_edit"]:
                raise ValueError("已有更新或待审版本，请刷新并基于最新版本修订")
        return doc

    def documents(self, group_id=None):
        with self.database.transaction() as db:
            actor = self._actor(db)
            query = _ACCESS
            args = [actor["id"]]
            if group_id is not None:
                self._member(db, group_id)
                query += " WHERE p.group_id=?"
                args.append(group_id)
            rows = db.execute(query + " ORDER BY p.created DESC,p.revision DESC", args)
            return [item for row in rows if (item := _access(row)) is not None]

    def submit(self, service, doc_id, group_id):
        return self.submit_payload(workspace_payload(service, doc_id), group_id=group_id)

    def submit_payload(self, payload, revision=1, *, group_id):
        if (not isinstance(payload, dict) or not isinstance(payload.get("record"), dict)
                or not isinstance(payload.get("blocks"), list) or not payload["blocks"]):
            raise ValueError("共享资料结构无效或没有正文")
        record, blocks = payload["record"], payload["blocks"]
        title = record.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 255:
            raise ValueError("请输入 1 到 255 个字符的标题")
        if type(revision) is not int or not 1 <= revision < 2**63 - 1 or any(
            not isinstance(b, dict) or not isinstance(b.get("text"), str) or
            type(b.get("page_no")) is not int or b["page_no"] < 0 or
            not isinstance(b.get("meta", {}), dict) for b in blocks
        ):
            raise ValueError("共享资料的版本、正文、页码或区域信息无效")
        key = uuid4().hex
        # The original workspace's doc_id can be an absolute file path.
        shared = {"record": {"title": title.strip(), "fmt": record.get("fmt", "txt"), "path": "", "doc_id": key},
                  "blocks": [dict(block, doc_id=key) for block in blocks]}
        with self.database.transaction(immediate=True) as db:
            actor = self._member(db, group_id)
            user_id = actor["user_id"]
            db.execute("""INSERT INTO team_publications(id,owner_id,title,revision,payload,state,created,
                       root_id,group_id,author_id) VALUES(?,?,?,?,?,'pending',?,?,?,?)""",
                       (key, user_id, title.strip(), revision, json.dumps(shared, ensure_ascii=False),
                        utc_now(), key, group_id, user_id))
            if actor["role"] == "member":
                db.execute("INSERT INTO team_grants VALUES(?,?,'edit')", (key, user_id))
            self.database.audit(db, user_id, "document.submit", "publication", key, "ok")
        return key

    def read(self, key):
        with self.database.transaction() as db:
            self._document(db, key)
            return json.loads(db.execute("SELECT payload FROM team_publications WHERE id=?", (key,)).fetchone()[0])

    def revise(self, key, text):
        with self.database.transaction(immediate=True) as db:
            doc = self._document(db, key, edit=True)
            user_id = self.principal.user_id
            payload = text_payload(doc["title"], text)
            payload["record"].update(path="", doc_id=doc["root_id"])
            payload["blocks"][0]["doc_id"] = doc["root_id"]
            new_key = uuid4().hex
            db.execute("""INSERT INTO team_publications(id,owner_id,title,revision,payload,state,created,
                       root_id,group_id,author_id)
                       SELECT ?,owner_id,title,(SELECT MAX(revision)+1 FROM team_publications WHERE root_id=?),
                       ?,'pending',?,root_id,group_id,? FROM team_publications WHERE id=?""",
                       (new_key, doc["root_id"], json.dumps(payload, ensure_ascii=False), utc_now(), user_id, key))
            self.database.audit(db, user_id, "document.revise", "publication", new_key, "ok")
            return new_key

    def permissions(self, key):
        with self.database.transaction() as db:
            doc = self._document(db, key, admin=True)
            return [dict(row) for row in db.execute("""
                SELECT u.username,m.role,CASE WHEN m.role='admin' THEN 'edit'
                       ELSE COALESCE(g.permission,'none') END AS permission
                FROM team_members m JOIN users u ON u.id=m.user_id
                LEFT JOIN team_grants g ON g.user_id=m.user_id AND g.publication_id=?
                WHERE m.group_id=? AND u.disabled=0 ORDER BY m.role,u.username
            """, (doc["root_id"], doc["group_id"]))]

    def grant(self, key, username, permission):
        self.set_permissions(key, {username: permission})

    def set_permissions(self, key, changes):
        if not isinstance(changes, dict) or not changes:
            raise ValueError("请选择需要调整权限的成员")
        with self.database.transaction(immediate=True) as db:
            doc = self._document(db, key, admin=True)
            if doc["state"] == "withdrawn":
                raise ValueError("已撤回的文档不能授权")
            for username, permission in changes.items():
                if permission not in PERMISSIONS:
                    raise ValueError("未知权限")
                target = self._target(db, doc["group_id"], username)
                if target["role"] == "admin":
                    raise ValueError("组管理员已拥有全部权限")
                params = (doc["root_id"], target["user_id"])
                db.execute("DELETE FROM team_grants WHERE publication_id=? AND user_id=?", params)
                if permission != "none":
                    db.execute("INSERT INTO team_grants VALUES(?,?,?)", (*params, permission))
                self.database.audit(db, self.principal.user_id, "document.grant", "publication",
                                    doc["root_id"], "ok", f"{target['user_id']} {permission}")

    def review(self, key, approved, note=""):
        if type(approved) is not bool or not isinstance(note, str):
            raise ValueError("审核结果格式无效")
        with self.database.transaction(immediate=True) as db:
            doc = self._document(db, key, admin=True)
            if doc["state"] != "pending":
                raise ValueError("该版本已审核，请刷新列表")
            if approved and db.execute("""SELECT 1 FROM team_publications
                                       WHERE root_id=? AND state='published' AND revision>?""",
                                       (doc["root_id"], doc["revision"])).fetchone():
                raise ValueError("已有更新的发布版本，请退回旧稿")
            state = "published" if approved else "rejected"
            db.execute("UPDATE team_publications SET state=?,reviewer=?,review_note=? WHERE id=?",
                       (state, self.principal.user_id, note, key))
            self.database.audit(db, self.principal.user_id, "document.review", "publication", key, state, note)

    def withdraw(self, key):
        with self.database.transaction(immediate=True) as db:
            doc = self._document(db, key, admin=True)
            db.execute("UPDATE team_publications SET state='withdrawn' WHERE root_id=?", (doc["root_id"],))
            self.database.audit(db, self.principal.user_id, "document.withdraw", "publication", key, "ok")

    def save_answer(self, key, question, answer, status="unverified", request_id=None):
        if not isinstance(question, str) or not question.strip() or not isinstance(answer, str):
            raise ValueError("问答内容格式无效")
        if status not in {"unverified", "cancelled", "failed"}:
            raise ValueError("未知问答状态")
        with self.database.transaction(immediate=True) as db:
            self._document(db, key)
            user_id = self.principal.user_id
            identity = request_id or uuid4().hex
            existing = db.execute("SELECT user_id,publication_id FROM team_answers WHERE id=?", (identity,)).fetchone()
            if existing and (existing["user_id"] != user_id or existing["publication_id"] != key):
                raise PermissionError("问答请求标识已被使用")
            db.execute("INSERT INTO team_answers VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                       (identity, user_id, key, question, answer, status, utc_now()))
        return identity

    def answers(self, key):
        with self.database.transaction() as db:
            self._document(db, key)
            return [dict(row) for row in db.execute(
                "SELECT * FROM team_answers WHERE publication_id=? AND user_id=? ORDER BY created DESC",
                (key, self.principal.user_id))]
