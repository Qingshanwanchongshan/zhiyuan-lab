"""Desktop account sessions and server-side account administration."""
from contextlib import closing
from ..infra.db import Database
from ..infra.security import as_principal
from .auth_service import AuthService

class LocalAccounts:
    def __init__(self, path):
        self.database = Database(path)
        self.auth = AuthService(self.database)
        self.principal = None

    def register(self, username, password):
        return self.auth.register(username, password, role="bootstrap")

    def login(self, username, password):
        self.principal = None
        self.principal = self.auth.login(username, password)
        return self.principal

    def actor(self):
        if self.principal is None:
            raise PermissionError("请先登录")
        with closing(self.database.connect()) as db:
            row = db.execute("SELECT role,disabled FROM users WHERE id=?", (self.principal.user_id,)).fetchone()
        if row is None or row["disabled"] or row["role"] != self.principal.role:
            self.principal = None
            raise PermissionError("账号不可用，请重新登录")
        return self.principal

    def change_password(self, old, new):
        with as_principal(self.actor()):
            return self.auth.change_password(old, new)

    def users(self):
        if not self.actor().is_admin:
            raise PermissionError("只有管理员可以查看用户列表")
        with closing(self.database.connect()) as db:
            return [dict(x) for x in db.execute("SELECT id,username,role,disabled FROM users ORDER BY id")]

    def set_disabled(self, user_id, disabled):
        with as_principal(self.actor()):
            self.auth.set_disabled(user_id, disabled)

    def promote(self, user_id):
        with as_principal(self.actor()):
            self.auth.promote(user_id)
