"""Group membership for a team database. Node accounts and group roles are independent."""

import secrets
from uuid import uuid4

from ..infra.db import Database, utc_now
from .auth_service import AuthService


def _new_code():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(12))


def _migrate(db):
    # Keep DDL and the one-time conversion under the same BEGIN IMMEDIATE.
    db.execute("""CREATE TABLE IF NOT EXISTS team_groups (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, invite_code TEXT NOT NULL UNIQUE, created TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS team_members (
        group_id TEXT NOT NULL REFERENCES team_groups(id), user_id INTEGER NOT NULL REFERENCES users(id),
        role TEXT NOT NULL CHECK (role IN ('admin','member')), joined TEXT NOT NULL,
        PRIMARY KEY(group_id,user_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS team_publications (
        id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
        title TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL,
        state TEXT NOT NULL, created TEXT NOT NULL, reviewer INTEGER,
        review_note TEXT NOT NULL DEFAULT '', root_id TEXT NOT NULL,
        group_id TEXT NOT NULL REFERENCES team_groups(id), author_id INTEGER NOT NULL REFERENCES users(id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS team_grants (
        publication_id TEXT NOT NULL REFERENCES team_publications(id),
        user_id INTEGER NOT NULL REFERENCES users(id), permission TEXT NOT NULL,
        PRIMARY KEY(publication_id,user_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS team_answers (
        id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
        publication_id TEXT NOT NULL REFERENCES team_publications(id),
        question TEXT NOT NULL, answer TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL
    )""")
    columns = {r["name"] for r in db.execute("PRAGMA table_info(team_publications)")}
    if "root_id" not in columns:
        db.execute("ALTER TABLE team_publications ADD COLUMN root_id TEXT")
        db.execute("UPDATE team_publications SET root_id=id")
    if "author_id" not in columns:
        db.execute("ALTER TABLE team_publications ADD COLUMN author_id INTEGER REFERENCES users(id)")
        db.execute("UPDATE team_publications SET author_id=owner_id")
    if "group_id" not in columns:
        db.execute("ALTER TABLE team_publications ADD COLUMN group_id TEXT REFERENCES team_groups(id)")
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            legacy = uuid4().hex
            db.execute("INSERT INTO team_groups VALUES(?,?,?,?)", (legacy, "原团队", _new_code(), utc_now()))
            db.execute("""INSERT INTO team_members SELECT ?,id,
                       CASE WHEN role='admin' THEN 'admin' ELSE 'member' END,created_at FROM users""", (legacy,))
            db.execute("UPDATE team_publications SET group_id=?", (legacy,))
            # Previous owners had implicit edit rights. Make those explicit and revocable.
            db.execute("""INSERT OR REPLACE INTO team_grants
                       SELECT DISTINCT p.root_id,p.owner_id,'edit' FROM team_publications p
                       JOIN users u ON u.id=p.owner_id WHERE u.role!='admin'""")
    db.execute("CREATE INDEX IF NOT EXISTS team_group_docs ON team_publications(group_id,created)")
    db.execute("CREATE INDEX IF NOT EXISTS team_versions ON team_publications(root_id,state,revision)")
    db.execute("CREATE INDEX IF NOT EXISTS team_user_groups ON team_members(user_id)")


class TeamDirectory:
    def __init__(self, path):
        self.database = Database(path)
        self.auth = AuthService(self.database)
        self.principal = None
        with self.database.transaction(immediate=True) as db:
            _migrate(db)

    @staticmethod
    def _invited_group(db, code):
        normalized = code.strip().upper().replace("-", "").replace(" ", "")
        row = db.execute("SELECT id FROM team_groups WHERE invite_code=?", (normalized,)).fetchone()
        if not row:
            raise ValueError("邀请码无效或已更新，请向管理员确认")
        return row["id"]

    def register(self, username, password, invite_code=""):
        with self.database.transaction(immediate=True) as db:
            group_id = self._invited_group(db, invite_code) if invite_code else None
            role = "user" if db.execute("SELECT 1 FROM users LIMIT 1").fetchone() else "admin"
            user = self.auth.register_in_transaction(db, username, password, role)
            if group_id:
                self._join(db, user.id, group_id)
            return user

    def login(self, username, password):
        self.principal = None
        self.principal = self.auth.login(username, password)
        return self.principal

    def logout(self):
        self.principal = None

    def _actor(self, db):
        if self.principal is None:
            raise PermissionError("请先登录团队账号")
        actor = db.execute("SELECT id,username FROM users WHERE id=? AND disabled=0",
                           (self.principal.user_id,)).fetchone()
        if not actor:
            raise PermissionError("账号不可用，请重新登录")
        return actor

    def _member(self, db, group_id, *, admin=False):
        actor = self._actor(db)
        member = db.execute("SELECT user_id,role FROM team_members WHERE group_id=? AND user_id=?",
                            (group_id, actor["id"])).fetchone()
        if not member:
            raise PermissionError("你不在该组中，请先加入或刷新")
        if admin and member["role"] != "admin":
            raise PermissionError("仅组管理员可执行此操作")
        return member

    def groups(self):
        with self.database.transaction() as db:
            actor = self._actor(db)
            rows = db.execute("""
                SELECT g.id,g.name,m.role,
                    CASE WHEN m.role='admin' THEN g.invite_code END AS invite_code,
                    (SELECT COUNT(*) FROM team_members t JOIN users u ON u.id=t.user_id
                     WHERE t.group_id=g.id AND u.disabled=0) AS member_count
                FROM team_groups g JOIN team_members m ON m.group_id=g.id
                WHERE m.user_id=? ORDER BY m.joined DESC,g.id
            """, (actor["id"],))
            return [dict(row) for row in rows]

    def create_group(self, name):
        name = name.strip()
        if not 1 <= len(name) <= 48 or not name.isprintable():
            raise ValueError("组名应为 1 到 48 个可显示字符")
        with self.database.transaction(immediate=True) as db:
            actor = self._actor(db)
            group_id = uuid4().hex
            db.execute("INSERT INTO team_groups VALUES(?,?,?,?)", (group_id, name, _new_code(), utc_now()))
            db.execute("INSERT INTO team_members VALUES(?,?,'admin',?)", (group_id, actor["id"], utc_now()))
            self.database.audit(db, actor["id"], "group.create", "group", group_id, "ok")
            return group_id

    def _join(self, db, user_id, group_id):
        if not db.execute("INSERT OR IGNORE INTO team_members VALUES(?,?,'member',?)",
                          (group_id, user_id, utc_now())).rowcount:
            raise ValueError("你已经加入该组，可直接切换")
        self.database.audit(db, user_id, "group.join", "group", group_id, "ok")
        return group_id

    def join_group(self, invite_code):
        with self.database.transaction(immediate=True) as db:
            actor = self._actor(db)
            return self._join(db, actor["id"], self._invited_group(db, invite_code))

    def rotate_invite(self, group_id):
        with self.database.transaction(immediate=True) as db:
            actor = self._member(db, group_id, admin=True)
            code = _new_code()
            db.execute("UPDATE team_groups SET invite_code=? WHERE id=?", (code, group_id))
            self.database.audit(db, actor["user_id"], "group.invite.rotate", "group", group_id, "ok")
            return code

    def members(self, group_id):
        with self.database.transaction() as db:
            self._member(db, group_id)
            return [dict(row) for row in db.execute("""
                SELECT u.username,m.role,m.joined FROM team_members m JOIN users u ON u.id=m.user_id
                WHERE m.group_id=? AND u.disabled=0 ORDER BY m.role,u.username
            """, (group_id,))]

    @staticmethod
    def _target(db, group_id, username):
        target = db.execute("""SELECT m.user_id,m.role FROM team_members m JOIN users u ON u.id=m.user_id
                             WHERE m.group_id=? AND u.username=? AND u.disabled=0""",
                            (group_id, username.strip())).fetchone()
        if not target:
            raise ValueError("组内没有该成员，请刷新")
        return target

    def set_member_role(self, group_id, username, role):
        if role not in {"admin", "member"}:
            raise ValueError("请选择管理员或普通成员")
        self._change_member(group_id, username, role)

    def remove_member(self, group_id, username):
        self._change_member(group_id, username, None)

    def _change_member(self, group_id, username, role):
        with self.database.transaction(immediate=True) as db:
            actor = self._member(db, group_id)
            target = self._target(db, group_id, username)
            if actor["role"] != "admin" and (role is not None or actor["user_id"] != target["user_id"]):
                raise PermissionError("仅组管理员可管理成员")
            if role == target["role"]:
                return
            params = (group_id, target["user_id"])
            if target["role"] == "admin" and not db.execute("""
                SELECT 1 FROM team_members m JOIN users u ON u.id=m.user_id
                WHERE m.group_id=? AND m.user_id!=? AND m.role='admin' AND u.disabled=0
            """, params).fetchone():
                raise ValueError("请先指定另一位管理员，组内至少保留一位管理员")
            if role is None:
                db.execute("DELETE FROM team_members WHERE group_id=? AND user_id=?", params)
            else:
                db.execute("UPDATE team_members SET role=? WHERE group_id=? AND user_id=?", (role, *params))
            # Never let stale access reappear after leaving or a role change.
            db.execute("""DELETE FROM team_grants WHERE publication_id IN
                       (SELECT id FROM team_publications WHERE group_id=?) AND user_id=?""", params)
            if role is None or role == "member":
                db.execute("UPDATE team_groups SET invite_code=? WHERE id=?", (_new_code(), group_id))
            self.database.audit(db, actor["user_id"], "group.member", "group", group_id,
                                "ok", f"{target['user_id']} {role or 'removed'}")
