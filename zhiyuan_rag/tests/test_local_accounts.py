"""Functional checks for local login and account authorization."""
import tempfile
import unittest
from pathlib import Path
from ..services.local_accounts import LocalAccounts
from ..infra.security import AuthenticationError

class LocalAccountTests(unittest.TestCase):
    def test_roles_password_and_disable(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "accounts.db"
            admin = LocalAccounts(path)
            self.assertEqual(admin.register("admin", "AdminPass123").role, "admin")
            self.assertEqual(admin.register("user", "UserPass123").role, "user")
            user = LocalAccounts(path)
            user.login("user", "UserPass123")
            with self.assertRaises(PermissionError): user.users()
            with self.assertRaises(PermissionError): user.set_disabled(1, True)
            with self.assertRaises(PermissionError): user.change_password("wrong", "Changed123")
            user.change_password("UserPass123", "Changed123")
            with self.assertRaises(AuthenticationError): user.login("user", "UserPass123")
            user.login("user", "Changed123")
            admin.login("admin", "AdminPass123")
            self.assertEqual(len(admin.users()), 2)
            with self.assertRaises(ValueError): admin.set_disabled(1, True)
            admin.set_disabled(2, True)
            with self.assertRaises(PermissionError): user.actor()
            with self.assertRaises(AuthenticationError): user.login("user", "Changed123")
            admin.set_disabled(2, False)
            self.assertEqual(LocalAccounts(path).login("user", "Changed123").username, "user")

    def test_promotion_and_session_invalidation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "accounts.db"
            admin = LocalAccounts(path)
            admin.register("admin", "AdminPass123")
            admin.register("member", "MemberPass123")
            admin.login("admin", "AdminPass123")
            member = LocalAccounts(path)
            member.login("member", "MemberPass123")
            with self.assertRaises(PermissionError): member.promote(2)
            admin.set_disabled(2, True)
            with self.assertRaises(ValueError): admin.promote(2)
            admin.set_disabled(2, False)
            admin.promote(2)
            with self.assertRaises(PermissionError): member.actor()
            self.assertTrue(member.login("member", "MemberPass123").is_admin)
            with self.assertRaises(AuthenticationError): member.login("member", "wrong")
            self.assertIsNone(member.principal)
