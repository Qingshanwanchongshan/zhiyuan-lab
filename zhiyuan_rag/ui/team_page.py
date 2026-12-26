"""Team workspace embedded in the main navigation."""

from copy import copy
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QStackedWidget, QTabWidget,
    QVBoxLayout, QWidget,
)

from ..services.team_service import TeamService, file_payload, text_payload
from .team_dialog import (
    ComposeDialog, ConnectionDialog, PermissionsDialog, QuestionsDialog, ROLES, button, confirm,
    label, preview_images,
)
from .team_widgets import Documents, Members, Papers, SignIn, TeamCombo, menu_button, panel
from .workers import TaskRunner


class TeamPage(QWidget):
    def __init__(self, service, busy):
        super().__init__(objectName="teamPage")
        self.service, self.busy = service, busy
        self.local_team = self.team = TeamService(service.workspace.path.parent / "team.sqlite3")
        self.runner = TaskRunner(self)
        self.runner.event.connect(self._event)
        self.runner.idle.connect(self._idle)
        self.completion = None
        self.node = None
        self.host, self.port, self.fingerprint = "127.0.0.1", 8765, ""
        self.group = {}
        self.all_groups = {}
        self.roots = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        bar = QHBoxLayout()
        self.groups = TeamCombo(objectName="teamGroups")
        self.groups.setAccessibleName("当前小组")
        self.groups.setMinimumWidth(155)
        self.groups.setMaximumWidth(235)
        self.groups.activated.connect(self.switch_group)
        bar.addWidget(self.groups)
        self.role = label("", "teamTag")
        bar.addWidget(self.role)
        self.group_menu = menu_button("小组操作", [("凭邀请码加入", lambda: self.perform(self.join)),
                                                    ("创建小组", lambda: self.perform(self.create))])
        bar.addWidget(self.group_menu)
        bar.addStretch()
        self.connection = self.control("", self.settings)
        bar.addWidget(self.connection)
        self.account = label("", "teamAccount")
        self.account.setMaximumWidth(130)
        bar.addWidget(self.account)
        self.sign_out = self.control("退出登录", self.logout, "quiet")
        bar.addWidget(self.sign_out)
        layout.addLayout(bar)
        self.stack = QStackedWidget()
        self.login = SignIn(self)
        self.stack.addWidget(self.login)
        self.welcome = self._welcome()
        self.stack.addWidget(self.welcome)
        self.tabs = QTabWidget(objectName="teamTabs")
        self.docs = Documents(self)
        shelf = QWidget()
        shelf_layout = QVBoxLayout(shelf)
        shelf_layout.setContentsMargins(0, 14, 0, 0)
        shelf_layout.addWidget(self.docs)
        self.roster = Members(self)
        self.tabs.addTab(shelf, "共享文档")
        self.tabs.addTab(self.roster, "小组成员")
        corner = QWidget()
        tools = QHBoxLayout(corner)
        tools.setContentsMargins(0, 0, 0, 4)
        tools.addWidget(self.control("刷新", self.manual_refresh))
        self.add = menu_button("添加文档", [
            ("新建文档…", lambda: self.perform(self.compose)),
            ("从电脑导入…", lambda: self.perform(self.import_file)),
            ("从知识库选择…", lambda: self.perform(self.share)),
        ], "primary")
        tools.addWidget(self.add)
        self.tabs.setCornerWidget(corner)
        self.tabs.currentChanged.connect(self.tab_changed)
        self.stack.addWidget(self.tabs)
        layout.addWidget(self.stack, 1)
        self.status = label("", "teamHint", wrap=True)
        self.status.setMaximumHeight(52)
        layout.addWidget(self.status)
        self.update_connection()
        self._header()
        self.watcher = TaskRunner(self)
        self.watcher.event.connect(self._on_update)
        self.timer = QTimer(self, interval=10000)
        self.timer.timeout.connect(self.check_updates)
        self.timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self.check_updates()

    def _can_update(self):
        return (self.isVisible() and self.isEnabled() and self.team.principal is not None
                and self.runner.thread is None and not QApplication.activeModalWidget()
                and not QApplication.activePopupWidget())

    def check_updates(self):
        if not self._can_update() or self.watcher.thread is not None:
            return
        # A pending refresh must not follow a later account or group switch.
        client, group = copy(self.team), self.group
        show_members = self.tabs.currentIndex() == 1

        def poll(request_id, cancelled):
            groups = {g["id"]: g for g in client.groups()}
            roots = {}
            gid = group.get("id")
            members = None
            if gid in groups and not cancelled.is_set():
                for doc in client.documents(gid):
                    roots.setdefault(doc["root_id"], []).append(doc)
                if show_members:
                    members = client.members(gid)
            if not cancelled.is_set():
                yield {"type": "update", "principal": client.principal, "group": group,
                       "groups": groups, "roots": roots, "members": members}

        self.watcher.start(poll)

    def _on_update(self, event):
        if not self._can_update():
            return
        if event["type"] == "error":
            self.notify("无法同步小组，请刷新或重新登录。" + event["text"], error=True)
            return
        if event["principal"] is not self.team.principal or event["group"] is not self.group:
            return
        if event["groups"] == self.all_groups and event["roots"] == self.roots:
            if self.tabs.currentIndex() == 1 and event["members"] is not None:
                if self.roster.members != event["members"]:
                    self.roster.display(self.group, event["members"])
            return
        if self.docs.dirty():
            doc = self.docs.doc
            versions = event["roots"].get(doc["root_id"], [])
            if any(d["id"] == doc["id"] and d["can_read"] for d in versions):
                self.notify("组内有更新，已保留未提交的修改。请在刷新前保存或复制正文。")
                return
        self.perform(self.refresh)

    def _welcome(self):
        widget, body = panel()
        body.addStretch()
        body.addWidget(Papers(), 0, Qt.AlignmentFlag.AlignCenter)
        body.addWidget(label("加入或创建小组", "teamTitle"), 0, Qt.AlignmentFlag.AlignCenter)
        hint = label("已有邀请码？加入同事的小组。创建新组后，你将成为该组的管理员。", "teamHint", wrap=True)
        body.addWidget(hint, 0, Qt.AlignmentFlag.AlignCenter)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.control("创建小组", self.create))
        actions.addWidget(self.control("凭邀请码加入", self.join, "primary"))
        actions.addStretch()
        body.addLayout(actions)
        body.addStretch()
        return widget

    def control(self, title, callback, style=""):
        return button(title, lambda: self.perform(callback), style)

    def perform(self, callback):
        if self.runner.thread is not None:
            self.notify("请等待当前任务完成")
            return
        self.notify("")
        try:
            callback()
        except Exception as exc:
            self.notify(str(exc), error=True)

    def notify(self, message, error=False):
        self.status.setText(message)
        self.status.setToolTip(message)
        self.status.setStyleSheet("color: #a03927;" if error else "")

    def _run(self, message, work, done):
        """Keep login, file parsing and uploads off the GUI thread."""
        def job(request_id, cancelled):
            yield {"type": "result", "value": work()}

        self.notify(message)
        self.completion = done
        self.result = None
        self.setEnabled(False)
        self.runner.start(job)

    def _event(self, event):
        if self.completion is not None:
            if event["type"] == "result":
                self.result = event["value"]
            elif event["type"] == "error":
                self.notify(event["text"], error=True)

    def _idle(self):
        if self.completion is None:
            return
        callback, self.completion = self.completion, None
        self.setEnabled(True)
        if self.result is not None:
            self.perform(lambda: callback(self.result))

    def update_connection(self):
        if self.team is not self.local_team:
            name = f"远程 · {self.host}"
        else:
            name = "本机节点运行中" if self.node else "本机团队库"
        self.connection.setText(name[:23] + ("…" if len(name) > 23 else "") + "  ·  连接设置")
        self.connection.setToolTip(f"{self.host}:{self.port}")
        self.login.mode(False)

    def settings(self):
        ConnectionDialog(self).exec()

    def authenticate(self):
        username = self.login.username.text().strip()
        password = self.login.password.text()
        code = self.login.invite.text().strip()
        registering = self.login.registering
        if not username or not password:
            raise ValueError("请输入账号和密码")
        self.login.password.clear()

        def work():
            if registering:
                self.team.register(username, password, code)
            return self.team.login(username, password)

        self._run("正在注册并登录…" if registering else "正在登录…", work, self.signed_in)

    def signed_in(self, user):
        self.login.username.clear()
        self.login.mode(False)
        self.account.setText(user.username)
        self.account.setToolTip(user.username)
        self._header()
        self.refresh()

    def _header(self):
        signed_in = self.team.principal is not None
        for widget in (self.groups, self.role, self.group_menu):
            widget.setVisible(signed_in and bool(self.group))
        self.sign_out.setVisible(signed_in)
        self.account.setVisible(signed_in)
        if self.group:
            self.role.setText(ROLES[self.group["role"]])
        target = self.tabs if self.group else self.welcome
        self.stack.setCurrentWidget(target if signed_in else self.login)

    def discard(self):
        return not self.docs.dirty() or confirm(self, "放弃修订", "当前正文有未提交的修改，继续操作会丢弃这些修改。")

    def _clear_group(self):
        self.group = {}
        self.roots = {}
        self.docs.reset()
        self.docs.search.clear()
        self.docs.state.setCurrentIndex(0)
        self.roster.display({}, [])
        self.tabs.setCurrentIndex(0)

    def logout(self, closing=False):
        if not self.discard():
            return False
        if self.node:
            if not closing and not confirm(self, "退出账号", "退出账号将停止本机节点，远程成员会断开连接。"):
                return False
            self.node.close()
            self.node = None
        try:
            self.team.logout()
        except Exception as exc:
            self.notify(f"已清空本机会话，远程退出失败。{exc}", error=True)
        self._clear_group()
        self.result = None
        self.groups.clear()
        self.all_groups = {}
        self.account.clear()
        self.account.setToolTip("")
        self.update_connection()
        self._header()
        return True

    def shutdown(self):
        return self.logout(closing=True)

    def create(self):
        if not self.discard():
            return
        name, ok = QInputDialog.getText(self, "创建小组", "小组名称")
        if ok:
            self.refresh(group_id=self.team.create_group(name))
            self.tabs.setCurrentIndex(1)
            self.notify("已创建小组，复制邀请码即可邀请同事。")

    def join(self):
        if not self.discard():
            return
        code, ok = QInputDialog.getText(self, "加入小组", "请输入管理员提供的组邀请码")
        if ok:
            self.refresh(group_id=self.team.join_group(code))
            self.notify("已加入小组，文档权限由组管理员分配。")

    def switch_group(self, index):
        selected = self.groups.itemData(index)
        current = self.group.get("id")
        if current == selected:
            return
        self.groups.setCurrentIndex(self.groups.findData(current))
        if self.discard():
            self.perform(lambda: self.refresh(group_id=selected))

    def manual_refresh(self):
        if self.discard():
            self.refresh()
            self.notify("已刷新小组资料")

    def refresh(self, *, group_id=None, selected=None, reset_filters=False):
        previous = self.group.get("id")
        group_id = group_id or previous
        old = self.docs.doc
        self.all_groups = {g["id"]: g for g in self.team.groups()}
        self.groups.clear()
        for gid, group in self.all_groups.items():
            self.groups.addItem(group["name"], gid)
        if group_id not in self.all_groups:
            group_id = next(iter(self.all_groups), None)
        if group_id != previous:
            self._clear_group()
        self.group = self.all_groups.get(group_id, {})
        self._header()
        if not self.group:
            return
        self.groups.setCurrentIndex(self.groups.findData(group_id))
        self.tabs.setTabText(1, f'小组成员  {self.group["member_count"]}')
        self.roster.display({}, [])
        self.docs.reset()
        self.roots = {}
        if reset_filters:
            self.docs.search.clear()
            self.docs.state.setCurrentIndex(0)
        for doc in self.team.documents(group_id):
            self.roots.setdefault(doc["root_id"], []).append(doc)
        root = old["root_id"] if previous == group_id and old else None
        if selected:
            root = next((k for k, docs in self.roots.items() if any(d["id"] == selected for d in docs)), root)
        self.tabs.setTabText(0, f"共享文档  {len(self.roots)}")
        self.docs.fill(self.roots, root)
        self.filter_list()
        if self.tabs.currentIndex() == 1:
            self.load_members()

    def tab_changed(self, index):
        self.add.setVisible(index == 0)
        if index == 1 and self.group:
            self.perform(self.load_members)

    def load_members(self):
        gid = self.group["id"]
        self.roster.display({}, [])
        group = next((g for g in self.team.groups() if g["id"] == gid), None)
        if not group:
            self.refresh()
            return
        members = self.team.members(gid)
        self.group = group
        self.all_groups[gid] = group
        self._header()
        self.tabs.setTabText(1, f"小组成员  {len(members)}")
        self.roster.display(group, members)

    def rotate(self):
        if confirm(self, "重置邀请码", "旧邀请码会立即失效，已加入小组的成员不受影响。"):
            self.team.rotate_invite(self.group["id"])
            self.load_members()
            self.notify("已生成新的邀请码")

    def change_role(self, member):
        name = member["username"]
        promote = member["role"] != "admin"
        detail = (f"设为管理员后，{name} 可读写和审核本组全部文档，并能管理成员。" if promote else
                  f"{name} 将改为普通成员，原有文档权限会清空，邀请码也会更新。")
        if confirm(self, "变更角色", detail):
            self.team.set_member_role(self.group["id"], name, "admin" if promote else "member")
            self.load_members()
            self.notify("组内角色已更新")

    def remove(self, username):
        if confirm(self, "移出小组", f"移出 {username} 后，将清除其在本组的文档权限并重置邀请码。"):
            self.team.remove_member(self.group["id"], username)
            self.load_members()
            self.notify("已移出该成员并更新邀请码")

    def leave(self):
        if self.discard() and confirm(self, "退出小组", "退出后将失去本组文档权限，如需重新加入请获取新邀请码。"):
            self.team.remove_member(self.group["id"], self.team.principal.username)
            self.refresh()
            self.notify("已退出小组")

    def filter_list(self, *_):
        docs = self.docs
        term = docs.search.text().strip().casefold()
        state = docs.state.currentData()
        docs.items.blockSignals(True)
        visible = []
        for i, versions in enumerate(self.roots.values()):
            doc = versions[0]
            match = (not state or state == doc["state"]) and term in (doc["title"] + " " + doc["author"]).casefold()
            docs.items.item(i).setHidden(not match)
            if match:
                visible.append(i)
        docs.count.setText(f"文档目录  {len(visible)}")
        index = docs.items.currentRow()
        if index not in visible and not docs.dirty():
            index = visible[0] if visible else -1
            docs.items.setCurrentRow(index)
        docs.items.blockSignals(False)
        if docs.dirty():
            return
        if index >= 0:
            self.select_item(index)
        else:
            docs.clear_reader()
            if self.roots:
                docs.empty_title.setText("没有匹配的文档")
                docs.empty_detail.setText("试试其他关键词，或将筛选条件改为全部状态。")

    def select_item(self, index):
        if index < 0 or not self.roots:
            return
        docs = self.docs
        root = docs.items.item(index).data(Qt.ItemDataRole.UserRole)
        if docs.doc and docs.doc["root_id"] == root:
            return
        if not self.discard():
            docs.items.blockSignals(True)
            docs.items.setCurrentRow(list(self.roots).index(docs.doc["root_id"]))
            docs.items.blockSignals(False)
            return
        self.perform(lambda: self.open_version(self.roots[root][0]))

    def select_version(self, index):
        docs = self.docs
        if not docs.doc or docs.versions.itemData(index) == docs.doc["id"]:
            return
        if not self.discard():
            docs.versions.setCurrentIndex(docs.versions.findData(docs.doc["id"]))
            return
        self.perform(lambda: self.open_version(self.roots[docs.doc["root_id"]][index]))

    def open_version(self, doc):
        self.docs.clear_reader()
        try:
            payload = self.team.read(doc["id"]) if doc["can_read"] else None
        except Exception:
            self.docs.empty_title.setText("暂时无法打开文档")
            self.docs.empty_detail.setText("请刷新以检查最新权限和连接状态。")
            raise
        self.docs.display(doc, self.roots[doc["root_id"]], payload)

    def _submitted(self, key):
        self.refresh(selected=key, reset_filters=True)
        self.notify("已提交审核。审核通过后，获授权的成员可查看发布版本。")

    def compose(self):
        if not self.discard():
            return
        dialog = ComposeDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            payload = text_payload(dialog.title.text(), dialog.body.toPlainText())
            gid = self.group["id"]
            self._run("正在提交文档…", lambda: self.team.submit_payload(payload, group_id=gid), self._submitted)

    def import_file(self):
        if not self.discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "添加文件到当前小组", "",
                                             "文档 (*.txt *.md *.markdown *.docx *.pdf)")
        if path:
            gid = self.group["id"]
            self._run("正在提取并提交文件正文…",
                      lambda: self.team.submit_payload(file_payload(path), group_id=gid), self._submitted)

    def share(self):
        if not self.discard():
            return
        if self.busy():
            raise ValueError("请等待知识库任务结束")
        self.service.sync_workspace()
        options = {f"{i}. {record.title}": key for i, (key, record) in enumerate(
            self.service.store.documents.items(), 1)}
        if not options:
            raise ValueError("知识库暂无资料。可选择「从电脑导入」直接添加文件。")
        name, ok = QInputDialog.getItem(self, "添加知识库资料", "选择要提交给小组的文档", list(options), 0, False)
        if ok:
            gid = self.group["id"]
            self._run("正在提交知识库资料…", lambda: self.team.submit(self.service, options[name], gid),
                      self._submitted)

    def permissions(self):
        dialog = PermissionsDialog(self.team, self.docs.doc, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.notify("文档权限已保存，所有版本共用本次设置。")

    def revise(self):
        if not self.docs.dirty():
            return
        key, text = self.docs.doc["id"], self.docs.body.toPlainText()
        self._run("正在提交正文修订…", lambda: self.team.revise(key, text), self._submitted)

    def review(self, approved):
        action = "审核发布" if approved else "退回修改"
        note, ok = QInputDialog.getText(self, action, "审核意见（选填）")
        if ok:
            key = self.docs.doc["id"]
            self.team.review(key, approved, note.strip())
            self.refresh(selected=key, reset_filters=True)
            self.notify("已发布。可在「文档权限」中为成员设置访问范围。" if approved else "已退回，提交人可修改后再次送审。")

    def withdraw(self):
        if self.discard() and confirm(self, "撤回文档", "全部版本会停止向普通成员共享，组管理员仍可查阅。"):
            key = self.docs.doc["id"]
            self.team.withdraw(key)
            self.refresh(selected=key, reset_filters=True)
            self.notify("已撤回文档及其所有版本")

    def export(self):
        doc = self.docs.doc
        filename = Path(doc["title"]).stem
        safe_name = "".join(c for c in filename if c.isalnum() or c in "-_ ") or "文档"
        path, _ = QFileDialog.getSaveFileName(self, "导出已保存的版本", f'{safe_name}-V{doc["revision"]}.txt',
                                             "纯文本 (*.txt);;Markdown (*.md)")
        if path:
            payload = self.team.read(doc["id"])
            body = "\n\n".join(block["text"] for block in payload["blocks"])
            Path(path).write_text(body, encoding="utf-8")
            self.notify("已导出当前版本的正文")

    def questions(self):
        QuestionsDialog(self, self.docs.doc).exec()

    def images(self):
        preview_images(self, self.team.read(self.docs.doc["id"]))
