"""Exercise the real Qt controls against an isolated team database."""

import os
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from zhiyuan_rag.services.team_service import TeamService, text_payload
from zhiyuan_rag.ui.team_dialog import PermissionsDialog, QuestionsDialog
from zhiyuan_rag.ui.team_page import TeamPage

from ._util import temp_dir


class TeamUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        ctx = temp_dir("team_ui")
        folder = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.admin = TeamService(folder / "team.sqlite3")
        self.admin.register("组长", "team-test")
        self.admin.login("组长", "team-test")
        self.group_id = self.admin.create_group("测试组")
        self.code = self.admin.groups()[0]["invite_code"]
        self.key = self.admin.submit_payload(text_payload("标题", "正文"), group_id=self.group_id)
        self.admin.review(self.key, True)
        service = SimpleNamespace(workspace=SimpleNamespace(path=folder / "kb.db"), backend=None)
        self.page = TeamPage(service, lambda: False)
        self.page.timer.stop()
        self.page.resize(960, 660)
        self.page.show()
        self.addCleanup(self.page.close)
        self.app.processEvents()

    def wait(self, runner):
        deadline = monotonic() + 8
        while runner.thread is not None and monotonic() < deadline:
            self.app.processEvents()
            sleep(0.005)
        self.assertIsNone(runner.thread)
        self.app.processEvents()

    def sign_in(self, name="小许", code=""):
        p = self.page
        if name != "组长":
            p.login.flip.click()
            p.login.invite.setText(code)
        p.login.username.setText(name)
        p.login.password.setText("team-test")
        p.login.action.click()
        self.wait(p.runner)
        self.assertIsNotNone(p.team.principal, p.status.text())
        self.assertFalse(p.login.password.text())

    def test_join_and_switch_without_discarding_an_edit(self):
        p = self.page
        self.sign_in()
        self.assertTrue(p.welcome.isVisible())
        with patch("zhiyuan_rag.ui.team_page.QInputDialog.getText", return_value=(self.code, True)):
            p.join()
        self.assertEqual(p.groups.currentText(), "测试组")
        self.admin.grant(self.key, "小许", "edit")
        p.refresh()
        second = p.team.create_group("独立组")
        p.refresh()
        p.docs.body.setPlainText("未提交的正文")
        with patch("zhiyuan_rag.ui.team_page.confirm", return_value=False):
            p.switch_group(p.groups.findData(second))
            self.assertFalse(p.logout())
        self.assertEqual(p.docs.body.toPlainText(), "未提交的正文")
        self.assertEqual(p.groups.currentData(), self.group_id)
        with patch("zhiyuan_rag.ui.team_page.confirm", return_value=True):
            p.switch_group(p.groups.findData(second))
        self.assertEqual(p.groups.currentData(), second)
        self.assertEqual(p.role.text(), "管理员")
        self.assertEqual(p.docs.items.count(), 0)
        self.assertFalse(p.docs.body.toPlainText())

    def test_live_permission_changes_and_editor_submission(self):
        p = self.page
        self.sign_in(code=self.code)
        self.assertEqual(p.docs.items.count(), 0)
        self.admin.grant(self.key, "小许", "view")
        with patch.object(p.team, "read", side_effect=AssertionError("不可请求正文")) as read:
            p.check_updates()
            self.wait(p.watcher)
            read.assert_not_called()
        self.assertTrue(p.docs.lock.isVisible(), p.status.text())
        self.assertFalse(p.docs.actions.isVisible())
        self.assertFalse(p.docs.permission.isVisible())
        self.admin.grant(self.key, "小许", "read")
        p.check_updates()
        self.wait(p.watcher)
        self.assertEqual(p.docs.body.toPlainText(), "正文")
        self.assertTrue(p.docs.body.isReadOnly())
        self.assertFalse(p.docs.revise.isVisible())
        self.admin.grant(self.key, "小许", "edit")
        p.manual_refresh()
        self.assertFalse(p.docs.body.isReadOnly())
        p.docs.body.setPlainText("修改后的正文")
        self.assertTrue(p.docs.revise.isEnabled())
        p.docs.revise.click()
        self.wait(p.runner)
        self.assertEqual(p.docs.doc["state"], "pending", p.status.text())
        self.assertFalse(p.docs.approve.isVisible())
        self.assertEqual(p.docs.versions.count(), 2)
        self.assertEqual(self.admin.read(p.docs.doc["id"])["blocks"][0]["text"], "修改后的正文")
        self.admin.remove_member(self.group_id, "小许")
        p.check_updates()
        self.wait(p.watcher)
        self.assertTrue(p.welcome.isVisible())
        self.assertFalse(p.docs.body.toPlainText())
        self.assertEqual(p.docs.versions.count(), 0)

    def test_permission_checkboxes_and_logout_clearance(self):
        self.admin.register("读者", "password", self.code)
        self.sign_in("组长")
        p = self.page
        dialog = PermissionsDialog(p.team, p.docs.doc, p)
        self.assertTrue(all(not box.isEnabled() for box in dialog.checks[0]))
        visible, read, write = dialog.checks[1]
        write.click()
        self.assertTrue(visible.isChecked() and read.isChecked())
        visible.click()
        self.assertFalse(read.isChecked() or write.isChecked())
        read.click()
        dialog.save()
        self.assertEqual(self.admin.permissions(self.key)[1]["permission"], "read")
        p.tabs.setCurrentIndex(1)
        self.assertTrue(p.roster.invite.isVisible())
        self.assertEqual(p.roster.table.rowCount(), 2)
        p.sign_out.click()
        self.assertTrue(p.login.isVisible())
        self.assertFalse(p.docs.body.toPlainText() or p.roster.code.text() or p.status.text())
        self.assertEqual(p.roster.table.rowCount(), 0)
        self.assertEqual(p.docs.items.count(), 0)

    def test_question_history_and_file_import(self):
        self.sign_in("组长")
        p = self.page
        source = p.service.workspace.path.parent / "example.txt"
        source.write_text("导入的正文", encoding="utf-8")
        with patch("zhiyuan_rag.ui.team_page.QFileDialog.getOpenFileName", return_value=(str(source), "")):
            p.import_file()
        self.wait(p.runner)
        self.assertTrue(p.docs.approve.isVisible(), p.status.text())
        with patch("zhiyuan_rag.ui.team_page.QInputDialog.getText", return_value=("已核对", True)):
            p.docs.approve.click()
        self.assertEqual(p.docs.doc["state"], "published")

        def chat(messages, **kwargs):
            yield "已阅读 [1]"

        p.service.backend = SimpleNamespace(chat=chat)
        dialog = QuestionsDialog(p, p.docs.doc)
        dialog.show()
        dialog.question.setText("内容是什么？")
        dialog.ask_button.click()
        self.wait(p.runner)
        self.assertEqual(dialog.history.count(), 1)
        self.assertEqual(dialog.answer.toPlainText(), "已阅读 [1]")
        dialog.close()
