"""Local account service backed by the shared SQLite database."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass

from ..infra.db import Database, utc_now
from ..infra.security import (
    AuthenticationError, Principal, current_principal, hash_password,
    require_role, scope_to_owner, verify_password,
)


@dataclass(frozen=True)
class User:
    id: int
    username: str
    role: str
    disabled: bool

    @property
    def owner_id(self) -> int:
        return self.id


class AuthService:
    def __init__(self, database: Database):
        self.database = database

    def register(self, username: str, password: str, role: str = "user") -> User:
        username = username.strip()
        if not username or len(username) > 64:
            raise ValueError("用户名长度应为 1 到 64 个字符")
        if role not in {"user", "admin", "bootstrap"}:
            raise ValueError("未知角色")
        with self.database.transaction(immediate=True) as connection:
            count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if role == "bootstrap":
                role = "admin" if count == 0 else "user"
            if role == "admin" and count:
                principal = current_principal()
                if not principal.is_admin:
                    raise PermissionError("只有管理员可创建管理员账号")
            cursor = connection.execute(
                "INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                (username, hash_password(password), role, utc_now()),
            )
            user_id = int(cursor.lastrowid)
            self.database.audit(connection, user_id, "account.register", "user", user_id, "ok")
            return User(user_id, username, role, False)

    def login(self, username: str, password: str) -> Principal:
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE username=? COLLATE NOCASE", (username.strip(),),
            ).fetchone()
            if row is None or row["disabled"] or not verify_password(password, row["password_hash"]):
                self.database.audit(connection, row["id"] if row else None,
                                    "account.login", "user", username, "denied")
                raise AuthenticationError("用户名或密码错误，或账号已停用")
            self.database.audit(connection, row["id"], "account.login", "user", row["id"], "ok")
            return Principal(int(row["id"]), row["username"], row["role"])

    @scope_to_owner("owner_id")
    def get_user(self, owner_id: int | None = None) -> User:
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                "SELECT id,username,role,disabled FROM users WHERE id=?", (owner_id,),
            ).fetchone()
        if row is None:
            raise ValueError("账号不存在")
        return User(int(row["id"]), row["username"], row["role"], bool(row["disabled"]))

    @scope_to_owner("owner_id")
    def change_password(self, old_password: str, new_password: str,
                        owner_id: int | None = None) -> User:
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute("SELECT * FROM users WHERE id=?", (owner_id,)).fetchone()
            if row is None or not verify_password(old_password, row["password_hash"]):
                raise AuthenticationError("原密码错误")
            connection.execute("UPDATE users SET password_hash=? WHERE id=?",
                               (hash_password(new_password), owner_id))
            self.database.audit(connection, owner_id, "account.password.change", "user", owner_id, "ok")
        return User(int(owner_id), row["username"], row["role"], bool(row["disabled"]))

    @require_role("admin")
    def set_disabled(self, user_id: int, disabled: bool) -> None:
        actor = current_principal()
        if user_id == actor.user_id and disabled:
            raise ValueError("不能停用当前管理员账号")
        with self.database.transaction(immediate=True) as connection:
            if connection.execute("UPDATE users SET disabled=? WHERE id=?", (int(disabled), user_id)).rowcount != 1:
                raise ValueError("账号不存在")
            self.database.audit(connection, actor.user_id, "account.disable", "user", user_id,
                                "ok", str(bool(disabled)))

    @require_role("admin")
    def promote(self, user_id: int) -> None:
        """Promote an active regular user; record the acting administrator."""
        actor = current_principal()
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute("SELECT role,disabled FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise ValueError("账号不存在")
            if row["disabled"]:
                raise ValueError("请先恢复封禁账号，再设为管理员")
            if row["role"] != "user":
                raise ValueError("该账号已经是管理员")
            connection.execute("UPDATE users SET role='admin' WHERE id=?", (user_id,))
            self.database.audit(connection, actor.user_id, "account.promote", "user", user_id, "ok")
