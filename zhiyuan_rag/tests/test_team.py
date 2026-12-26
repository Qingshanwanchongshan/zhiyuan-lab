import json
from concurrent.futures import ThreadPoolExecutor
import unittest

from zhiyuan_rag.infra.db import Database
from zhiyuan_rag.services.auth_service import AuthService
from zhiyuan_rag.services.remote_node import ProtocolError
from zhiyuan_rag.services.team_service import TeamService, file_payload, text_payload
from zhiyuan_rag.services.team_sync import RemoteTeamClient, TeamSyncServer

from ._util import temp_dir


PASSWORD = "team-test-only"


class CollaborationTests(unittest.TestCase):
    def setUp(self):
        folder = temp_dir("teams")
        self.directory = folder.__enter__()
        self.addCleanup(folder.__exit__, None, None, None)
        self.path = self.directory / "team.sqlite3"
        self.admin = self.account("林")
        self.gid = self.admin.create_group("设计组")
        self.code = self.admin.groups()[0]["invite_code"]
        self.editor = self.account("许", self.code)
        self.reader = self.account("夏")
        self.reader.join_group(self.code.lower())
        self.key = self.admin.submit_payload(text_payload("手册", "受限正文"), group_id=self.gid)

    def account(self, name, code=""):
        team = TeamService(self.path)
        team.register(name, PASSWORD, code)
        team.login(name, PASSWORD)
        return team

    def test_invite_registration_is_atomic_and_roles_are_group_scoped(self):
        with self.assertRaises(ValueError):
            self.editor.join_group(self.code)
        self.assertIsNone(self.editor.groups()[0]["invite_code"])
        with self.assertRaises(PermissionError):
            self.editor.rotate_invite(self.gid)
        fresh = self.admin.rotate_invite(self.gid)
        with self.assertRaises(ValueError):
            self.account("新成员", self.code)
        new = self.account("新成员", fresh)
        self.assertEqual(len(new.members(self.gid)), 4)
        with self.assertRaises(PermissionError):
            new.set_member_role(self.gid, "新成员", "admin")
        other = self.editor.create_group("测试组")
        secret = self.editor.submit_payload(text_payload("保密", "独立小组"), group_id=other)
        self.assertTrue(self.admin.principal.is_admin)
        for operation in (lambda: self.admin.documents(other), lambda: self.admin.read(secret),
                          lambda: self.admin.members(other), lambda: self.admin.grant(secret, "夏", "edit"),
                          lambda: self.admin.review(secret, True),
                          lambda: self.admin.submit_payload(text_payload("x", "y"), group_id=other)):
            with self.assertRaises(PermissionError):
                operation()
        self.assertEqual(self.admin.documents()[0]["id"], self.key)

    def test_visibility_reading_writing_and_revocation(self):
        self.admin.grant(self.key, "夏", "read")
        self.assertEqual(self.reader.documents(), [])
        self.admin.review(self.key, True, "受限审核意见")
        self.assertEqual(self.editor.documents(), [])
        self.admin.grant(self.key, "许", "view")
        listing = self.editor.documents(self.gid)
        self.assertEqual(listing[0]["title"], "手册")
        self.assertNotIn("受限", json.dumps(listing, ensure_ascii=False))
        self.assertFalse(listing[0]["can_read"])
        for operation in (lambda: self.editor.read(self.key), lambda: self.editor.answers(self.key),
                          lambda: self.editor.save_answer(self.key, "q", "a"),
                          lambda: self.editor.revise(self.key, "x"), lambda: self.reader.revise(self.key, "x"),
                          lambda: self.reader.withdraw(self.key), lambda: self.reader.permissions(self.key)):
            with self.assertRaises(PermissionError):
                operation()
        self.reader.save_answer(self.key, "问题", "回答")
        self.assertNotIn("payload", self.reader.documents()[0])
        self.assertEqual(self.reader.answers(self.key)[0]["answer"], "回答")
        self.assertEqual(self.admin.answers(self.key), [])
        self.admin.set_permissions(self.key, {"许": "edit", "夏": "none"})
        with self.assertRaises(PermissionError):
            self.reader.answers(self.key)
        draft = self.editor.revise(self.key, "第二稿")
        self.assertEqual(self.editor.documents()[0]["id"], draft)
        with self.assertRaises(PermissionError):
            self.editor.review(draft, True)
        self.admin.review(draft, False, "补充原文")
        self.assertEqual(self.editor.documents()[0]["review_note"], "补充原文")
        update = self.editor.revise(draft, "第三稿")
        self.admin.review(update, True)
        self.assertEqual(self.editor.read(update)["blocks"][0]["text"], "第三稿")
        self.admin.grant(update, "许", "none")
        self.assertEqual(self.editor.documents(), [])
        with self.assertRaises(PermissionError):
            self.editor.read(self.key)

    def test_owner_cannot_bypass_admin_and_bulk_changes_roll_back(self):
        submitted = self.reader.submit_payload(text_payload("稿件", "作者"), group_id=self.gid)
        for operation in (lambda: self.reader.grant(submitted, "许", "edit"),
                          lambda: self.reader.withdraw(submitted), lambda: self.reader.review(submitted, True)):
            with self.assertRaises(PermissionError):
                operation()
        with self.assertRaises(ValueError):
            self.admin.set_permissions(submitted, {"夏": "none", "未知": "read"})
        self.assertEqual(self.reader.read(submitted)["record"]["title"], "稿件")
        self.admin.review(submitted, True)
        self.admin.grant(submitted, "夏", "view")
        with self.assertRaises(PermissionError):
            self.reader.read(submitted)
        self.admin.withdraw(submitted)
        self.assertEqual(self.reader.documents(), [])

    def test_member_changes_apply_to_active_sessions(self):
        with self.assertRaises(ValueError):
            self.admin.remove_member(self.gid, "林")
        self.admin.review(self.key, True)
        self.admin.set_member_role(self.gid, "许", "admin")
        self.editor.grant(self.key, "夏", "read")
        self.admin.set_member_role(self.gid, "许", "member")
        with self.assertRaises(PermissionError):
            self.editor.grant(self.key, "夏", "edit")
        with self.assertRaises(PermissionError):
            self.editor.remove_member(self.gid, "夏")
        old = self.admin.groups()[0]["invite_code"]
        self.admin.remove_member(self.gid, "夏")
        with self.assertRaises(PermissionError):
            self.reader.read(self.key)
        with self.assertRaises(ValueError):
            self.reader.join_group(old)
        self.reader.join_group(self.admin.groups()[0]["invite_code"])
        self.assertEqual(self.reader.documents(), [])

    def test_parallel_revisions_do_not_overwrite_published_text(self):
        self.admin.review(self.key, True)
        self.admin.set_permissions(self.key, {"许": "edit", "夏": "read"})

        def write(actor):
            try:
                return actor.revise(self.key, "并发稿")
            except ValueError:
                return None

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(write, (self.admin, self.editor)))
        self.assertEqual(results.count(None), 1)
        pending = next(key for key in results if key)
        self.assertEqual(self.reader.read(self.key)["blocks"][0]["text"], "受限正文")
        self.assertEqual(len(self.reader.documents()), 1)
        with self.assertRaises(PermissionError):
            self.reader.read(pending)
        self.admin.review(pending, True)
        with self.assertRaises(ValueError):
            self.editor.revise(self.key, "过期稿")
        self.assertTrue(self.editor.documents()[0]["can_edit"])
        self.admin.withdraw(self.key)
        self.assertEqual(self.editor.documents(), [])

    def test_file_and_workspace_sources_are_copied(self):
        from zhiyuan_rag.services.qa_service import QuestionService

        path = self.directory / "变更说明.md"
        text = "# 版本一\n\n保留原文件\n"
        path.write_text(text, encoding="utf-8")
        doc = self.admin.submit_payload(file_payload(path), group_id=self.gid)
        self.admin.review(doc, True)
        self.admin.revise(doc, "第二稿")
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertEqual(self.admin.read(doc)["blocks"][0]["text"], text)
        service = QuestionService(workspace_path=self.directory / "knowledge.sqlite3")
        source = service.add_document(path)
        copy = self.admin.submit(service, source.doc_id, self.gid)
        self.assertNotIn(str(self.directory), str(self.admin.read(copy)))

    def test_remote_invites_and_permissions_over_tls(self):
        server = TeamSyncServer(self.path, port=0).start()
        self.addCleanup(server.close)
        client = RemoteTeamClient(*server.address, server.fingerprint, self.directory / "cache")
        with self.assertRaises(ProtocolError):
            client.register("远程", PASSWORD)
        client.register("远程", PASSWORD, self.code)
        client.login("远程", PASSWORD)
        self.assertEqual(client.groups()[0]["role"], "member")
        self.assertEqual(len(client.members(self.gid)), 4)
        self.admin.review(self.key, True)
        self.admin.grant(self.key, "远程", "view")
        self.assertFalse(client.documents(self.gid)[0]["can_read"])
        with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
            client.read(self.key)
        self.admin.grant(self.key, "远程", "edit")
        self.assertEqual(client.read(self.key)["blocks"][0]["text"], "受限正文")
        revised = client.revise(self.key, "已更新")
        with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
            client.review(revised, True)
        self.admin.set_member_role(self.gid, "远程", "admin")
        client.review(revised, True)
        client.set_permissions(revised, {"许": "read"})
        self.assertEqual(self.editor.read(revised)["blocks"][0]["text"], "已更新")
        self.admin.remove_member(self.gid, "远程")
        with self.assertRaisesRegex(ProtocolError, "UNAUTHORIZED"):
            client.submit_payload(text_payload("被移除", "正文"), group_id=self.gid)
        client.logout()

    def test_legacy_upgrade_is_idempotent(self):
        path = self.directory / "old.sqlite3"
        old = Database(path)
        auth = AuthService(old)
        owner = auth.register("旧管理员", PASSWORD, "admin")
        reader = auth.register("旧读者", PASSWORD)
        with old.transaction() as db:
            db.execute("""CREATE TABLE team_publications(id TEXT PRIMARY KEY,owner_id INTEGER,title TEXT,
                       revision INTEGER,payload TEXT,state TEXT,created TEXT,reviewer INTEGER,review_note TEXT)""")
            db.execute("INSERT INTO team_publications VALUES('old',?,'文件',1,?,'published','',NULL,'')",
                       (owner.id, json.dumps(text_payload("文件", "旧档"))))
            db.execute("CREATE TABLE team_grants(publication_id TEXT,user_id INTEGER,permission TEXT, PRIMARY KEY(publication_id,user_id))")
            db.execute("INSERT INTO team_grants VALUES('old',?,'read')", (reader.id,))
        TeamService(path)
        upgraded = TeamService(path)
        upgraded.login("旧读者", PASSWORD)
        self.assertEqual(len(upgraded.groups()), 1)
        self.assertEqual(upgraded.read("old")["blocks"][0]["text"], "旧档")
        self.assertFalse(upgraded.documents()[0]["can_edit"])
        upgraded.register("新账号", PASSWORD)
        upgraded.login("新账号", PASSWORD)
        self.assertEqual(upgraded.groups(), [])
