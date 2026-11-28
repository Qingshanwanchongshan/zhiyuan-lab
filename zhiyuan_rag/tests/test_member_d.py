import unittest

from zhiyuan_rag.infra.backup import IncrementalZipBackup
from zhiyuan_rag.infra.db import Database
from zhiyuan_rag.infra.security import (
    AuthorizationError, Principal, Redactor, as_principal,
)
from zhiyuan_rag.services.auth_service import AuthService

from ._util import temp_dir


class DatabaseSecurityTests(unittest.TestCase):
    def setUp(self):
        self.folder_context = temp_dir("member_d_database")
        self.folder = self.folder_context.__enter__()
        self.database = Database(self.folder / "core.sqlite3")
        self.auth = AuthService(self.database)
        self.admin = self.auth.register("admin", "Admin-pass-123", "admin")
        with as_principal(Principal(self.admin.id, "admin", "admin")):
            self.alice = self.auth.register("alice", "Alice-pass-123")
            self.bob = self.auth.register("bob", "Bob-pass-123")

    def tearDown(self):
        self.folder_context.__exit__(None, None, None)

    def test_15_table_boundary_wal_and_migration(self):
        self.assertEqual(len(self.database.schema_objects()), 15)
        self.assertIn("chunks_fts", self.database.schema_objects())
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            triggers = connection.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name LIKE 'chunks_fts_%'"
            ).fetchone()[0]
            self.assertEqual(triggers, 3)
        reopened = Database(self.database.path)
        self.assertEqual(len(reopened.schema_objects()), 15)

    def test_horizontal_authorization_role_and_redaction(self):
        alice = Principal(self.alice.id, "alice", "user")
        with as_principal(alice):
            self.assertEqual(self.auth.get_user().username, "alice")
            with self.assertRaisesRegex(AuthorizationError, "水平越权"):
                self.auth.get_user(owner_id=self.bob.id)
            with self.assertRaises(AuthorizationError):
                self.auth.set_disabled(self.bob.id, True)
        with as_principal(Principal(self.admin.id, "admin", "admin")):
            self.assertEqual(self.auth.get_user(owner_id=self.bob.id).username, "bob")
            self.auth.set_disabled(self.bob.id, True)
        with self.assertRaisesRegex(PermissionError, "用户名或密码"):
            self.auth.login("bob", "Bob-pass-123")
        redacted = Redactor(allow_patterns=[r"demo@example\.com"]).redact(
            "email=demo@example.com other=user@private.cn token=abc 13812345678"
        )
        self.assertIn("demo@example.com", redacted)
        self.assertNotIn("user@private.cn", redacted)
        self.assertNotIn("13812345678", redacted)
        self.assertIn("token=***", redacted)

    def test_fts_sync_rebuild_and_snapshot_transaction_rollback(self):
        kb = self.database.create_knowledge_base(self.alice.id, "课程")
        with self.database.transaction(immediate=True) as connection:
            first = self.database.add_document_revision(
                connection, kb_id=kb, owner_id=self.alice.id, logical_id="guide",
                title="指南", format="txt", content_hash="old",
            )
            chunk = self.database.add_chunk(connection, first, "guide:r1:c1", "snapshot alpha version")
        snapshot = self.database.create_snapshot(kb, self.alice.id, "初稿", index_version=7)
        with self.database.transaction(immediate=True) as connection:
            second = self.database.add_document_revision(
                connection, kb_id=kb, owner_id=self.alice.id, logical_id="guide",
                title="指南", format="txt", content_hash="new",
            )
            self.database.add_chunk(connection, second, "guide:r2:c1", "snapshot beta version")
        self.assertEqual(self.database.search_fts(kb, "beta")[0]["chunk_key"], "guide:r2:c1")
        self.assertFalse(self.database.search_fts(kb, "alpha"))

        def fail(_connection):
            raise RuntimeError("injected failure")

        with self.assertRaisesRegex(RuntimeError, "injected"):
            self.database.restore_snapshot(snapshot, self.alice.id, before_commit=fail)
        self.assertEqual(self.database.search_fts(kb, "beta")[0]["chunk_key"], "guide:r2:c1")
        self.database.restore_snapshot(snapshot, self.alice.id)
        self.assertEqual(self.database.search_fts(kb, "alpha")[0]["chunk_key"], "guide:r1:c1")
        self.assertFalse(self.database.search_fts(kb, "beta"))
        with self.database.transaction(immediate=True) as connection:
            connection.execute("UPDATE chunks SET text='snapshot gamma version' WHERE id=?", (chunk,))
        self.assertEqual(self.database.search_fts(kb, "gamma")[0]["chunk_key"], "guide:r1:c1")
        self.database.rebuild_fts()
        self.assertEqual(self.database.search_fts(kb, "gamma")[0]["chunk_key"], "guide:r1:c1")

    def test_incremental_zip_hash_and_delete_restore(self):
        root = self.folder / "data"
        root.mkdir()
        (root / "keep.txt").write_text("same", encoding="utf-8")
        (root / "change.txt").write_text("one", encoding="utf-8")
        backup = IncrementalZipBackup(root)
        full = self.folder / "full.zip"
        first = backup.create(full)
        self.assertEqual(len(first["changed"]), 2)
        (root / "change.txt").write_text("two", encoding="utf-8")
        (root / "keep.txt").unlink()
        incremental = self.folder / "incremental.zip"
        second = backup.create(incremental, full)
        self.assertEqual(second["changed"], ["change.txt"])
        self.assertEqual(second["deleted"], ["keep.txt"])
        restored = self.folder / "restored"
        backup.restore(incremental, restored)
        self.assertEqual((restored / "change.txt").read_text(encoding="utf-8"), "two")
        self.assertFalse((restored / "keep.txt").exists())


if __name__ == "__main__":
    unittest.main()
