"""Reusable presentation widgets for the collaboration page."""

from datetime import datetime

from PySide6.QtCore import Qt, QRectF, QPointF, QSize
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QPlainTextEdit, QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout, QWidget,
)

from .navigation_icons import navigation_icon
from .team_dialog import LEVELS, ROLES, button, cell, label, table

STATES = {"pending": "待审核", "published": "已发布", "rejected": "已退回", "withdrawn": "已撤回"}


def panel(padding=18):
    widget = QFrame(objectName="panel")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(padding, padding, padding, padding)
    layout.setSpacing(12)
    return widget, layout


def constrained(widget, minimum=40):
    widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    widget.setMinimumWidth(minimum)
    return widget


def local_time(iso):
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d  %H:%M")
    except (TypeError, ValueError):
        return ""


class TeamCombo(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#6d8470"), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x, y = self.width() - 14, self.height() // 2
        p.drawLine(x - 3, y - 1, x, y + 2)
        p.drawLine(x, y + 2, x + 3, y - 1)
        p.end()


def menu_button(title, options, style=""):
    control = button(title, None, style)
    menu = QMenu(control)
    for name, callback in options:
        action = menu.addAction(name)
        action.triggered.connect(lambda checked=False, fn=callback: fn())
    control.setMenu(menu)
    return control


class Papers(QWidget):
    """Draw a small stacked page and collaborators using the workspace palette."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(232, 144)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#c9dfc8"))
        p.drawEllipse(QRectF(18, 12, 186, 124))
        p.save()
        p.translate(102, 65)
        p.rotate(-13)
        p.setBrush(QColor("#5e8967"))
        p.drawRoundedRect(QRectF(-48, -51, 91, 113), 8, 8)
        p.restore()
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(QRectF(82, 13, 91, 114), 8, 8)
        for i, width in enumerate((35, 60, 51, 59, 41)):
            p.setBrush(QColor("#376b4c" if i == 0 else "#c6d9c7"))
            p.drawRoundedRect(QRectF(97, 31 + i * 13, width, 5 if i == 0 else 4), 2, 2)
        p.setPen(QPen(QColor("#6d9477"), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(100, 102, 105, 107)
        p.drawLine(105, 107, 116, 96)
        for x, y, bg in ((56, 47, "#d69351"), (172, 100, "#396349")):
            p.setPen(QPen(QColor("#e5efe2"), 3))
            p.setBrush(QColor(bg))
            p.drawEllipse(QPointF(x, y), 22, 22)
            p.setBrush(Qt.GlobalColor.white)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x, y - 5), 5.5, 5.5)
            p.drawChord(QRectF(x - 11, y + 2, 22, 16), 0, 180 * 16)
        p.end()


class SignIn(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 22)
        card = QFrame(objectName="teamLogin")
        card.setMinimumWidth(690)
        card.setMaximumWidth(790)
        card.setMinimumHeight(406)
        content = QHBoxLayout(card)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        intro = QFrame(objectName="teamIntro")
        info = QVBoxLayout(intro)
        info.setContentsMargins(28, 26, 28, 30)
        info.addStretch()
        info.addWidget(Papers(), 0, Qt.AlignmentFlag.AlignCenter)
        info.addSpacing(14)
        info.addWidget(label("团队文档空间", "teamWelcome"), 0, Qt.AlignmentFlag.AlignCenter)
        info.addSpacing(6)
        description = label("创建小组或凭邀请码加入\n一起阅读文档、提交修订和审核版本", "teamIntroText")
        description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        info.addWidget(description)
        info.addStretch()
        content.addWidget(intro, 10)
        form = QVBoxLayout()
        form.setContentsMargins(36, 28, 36, 28)
        form.setSpacing(12)
        self.title = label("登录团队账号", "teamTitle")
        self.username = QLineEdit(placeholderText="账号")
        self.username.setMaxLength(64)
        self.password = QLineEdit(placeholderText="密码（至少 8 个字符）")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.invite = QLineEdit()
        self.action = button("登录", lambda: page.perform(page.authenticate), "primary")
        self.flip = button("", lambda: self.mode(not self.registering), "quiet")
        self.hint = label("", "teamHint", wrap=True)
        form.addStretch()
        form.addWidget(self.title)
        form.addWidget(self.hint)
        form.addSpacing(6)
        form.addWidget(self.username)
        form.addWidget(self.password)
        form.addWidget(self.invite)
        form.addWidget(self.action)
        form.addWidget(self.flip, 0, Qt.AlignmentFlag.AlignCenter)
        form.addStretch()
        content.addLayout(form, 11)
        outer.addStretch()
        center = QHBoxLayout()
        center.addStretch(1)
        center.addWidget(card, 9)
        center.addStretch(1)
        outer.addLayout(center)
        outer.addStretch()
        for field in (self.username, self.password, self.invite):
            field.returnPressed.connect(self.action.click)
        self.mode(False)

    def mode(self, registering):
        self.registering = registering
        remote = self.page.team is not self.page.local_team
        self.title.setText("注册团队账号" if registering else "登录团队账号")
        self.action.setText("注册并登录" if registering else "登录")
        self.flip.setText("已有账号，去登录" if registering else "没有账号？注册并加入小组")
        self.invite.setVisible(registering)
        self.invite.setPlaceholderText("组邀请码（必填）" if remote else "组邀请码（选填）")
        if remote:
            self.hint.setText("请填写管理员提供的邀请码。" if registering else "请使用远程节点上的账号。")
        else:
            self.hint.setText("没有邀请码也可以注册，登录后再创建或加入小组。" if registering else
                              "使用本机团队库的账号访问你的小组。")
        self.password.clear()
        self.invite.clear()


class Members(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.members = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(14)
        self.invite, top = panel()
        row = QHBoxLayout()
        caption = QVBoxLayout()
        caption.addWidget(label("邀请成员", "sectionTitle"))
        caption.addWidget(label("将邀请码发给同一团队库的成员。新成员默认没有文档权限。", "teamHint", wrap=True))
        row.addLayout(caption, 1)
        self.code = label("", "teamCode")
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.code)
        row.addWidget(button("复制邀请码", self.copy, "primary"))
        row.addWidget(page.control("重置", page.rotate))
        top.addLayout(row)
        layout.addWidget(self.invite)
        body, content = panel()
        header = QHBoxLayout()
        self.summary = label("", "sectionTitle")
        header.addWidget(self.summary)
        header.addStretch()
        header.addWidget(page.control("退出小组", page.leave, "teamDanger"))
        content.addLayout(header)
        self.table = table(["账号", "组内角色", "加入时间", "管理"])
        content.addWidget(self.table, 1)
        layout.addWidget(body, 1)

    def copy(self):
        QApplication.clipboard().setText(self.code.text().replace("-", ""))
        self.page.notify("邀请码已复制")

    def display(self, group, members):
        self.members = members
        self.table.setRowCount(0)
        self.code.clear()
        self.summary.setText(f"小组成员   {len(members)} 人")
        admin = group.get("role") == "admin"
        self.invite.setVisible(admin)
        self.table.setColumnHidden(3, not admin)
        if admin:
            code = group["invite_code"]
            self.code.setText("-".join(code[i:i + 4] for i in range(0, len(code), 4)))
            self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(3, 245)
        self.table.setRowCount(len(members))
        for row, member in enumerate(members):
            username, role = member["username"], member["role"]
            me = username == self.page.team.principal.username
            cell(self.table, row, 0, username + ("（我）" if me else ""))
            cell(self.table, row, 1, ROLES[role])
            cell(self.table, row, 2, local_time(member["joined"]))
            if admin and not me:
                controls = QWidget()
                actions = QHBoxLayout(controls)
                actions.setContentsMargins(4, 2, 4, 2)
                title = "设为普通成员" if role == "admin" else "设为管理员"
                actions.addWidget(self.page.control(title, lambda m=member: self.page.change_role(m)))
                actions.addWidget(self.page.control("移出", lambda n=username: self.page.remove(n), "teamDanger"))
                self.table.setCellWidget(row, 3, controls)
            elif admin:
                cell(self.table, row, 3, "—")


def document_row(doc):
    widget = QWidget()
    row = QHBoxLayout(widget)
    row.setContentsMargins(10, 5, 8, 5)
    row.setSpacing(10)
    icon = label("", "teamPaper")
    icon.setPixmap(navigation_icon("paper").pixmap(20, 20))
    icon.setFixedSize(34, 38)
    icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
    row.addWidget(icon)
    lines = QVBoxLayout()
    lines.setSpacing(3)
    title = constrained(label(doc["title"], "teamListTitle"))
    lines.addWidget(title)
    detail = QHBoxLayout()
    state = label(STATES[doc["state"]], "teamState_" + doc["state"])
    detail.addWidget(state)
    detail.addWidget(constrained(label(f'V{doc["revision"]}   ·   {doc["author"]}', "teamHint")), 1)
    lines.addLayout(detail)
    row.addLayout(lines, 1)
    widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return widget


class Documents(QSplitter):
    def __init__(self, page):
        super().__init__(Qt.Orientation.Horizontal)
        self.page = page
        self.setChildrenCollapsible(False)
        self.setHandleWidth(14)
        shelf, left = panel(14)
        shelf.setMinimumWidth(244)
        shelf.setMaximumWidth(410)
        header = QHBoxLayout()
        self.count = label("文档目录", "sectionTitle")
        header.addWidget(self.count)
        header.addStretch()
        self.state = TeamCombo(objectName="teamFilter")
        self.state.addItem("全部状态", "")
        for key, name in STATES.items():
            self.state.addItem(name, key)
        self.state.activated.connect(page.filter_list)
        header.addWidget(self.state)
        left.addLayout(header)
        self.search = QLineEdit(placeholderText="搜索标题或提交人")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(page.filter_list)
        left.addWidget(self.search)
        self.items = QListWidget(objectName="teamDocuments")
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.currentRowChanged.connect(page.select_item)
        left.addWidget(self.items, 1)
        self.addWidget(shelf)
        paper, right = panel(22)
        self.stack = QStackedWidget()
        right.addWidget(self.stack)
        empty = QWidget()
        message = QVBoxLayout(empty)
        message.addStretch()
        message.addWidget(Papers(), 0, Qt.AlignmentFlag.AlignCenter)
        self.empty_title = label("", "teamTitle")
        message.addWidget(self.empty_title, 0, Qt.AlignmentFlag.AlignCenter)
        self.empty_detail = label("", "teamHint", wrap=True)
        self.empty_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        message.addWidget(self.empty_detail)
        message.addStretch()
        self.stack.addWidget(empty)
        self.reader = QWidget()
        content = QVBoxLayout(self.reader)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(13)
        top = QHBoxLayout()
        self.title = constrained(label("", "teamTitle"), 96)
        top.addWidget(self.title, 1)
        self.permission = page.control("文档权限", page.permissions)
        self.more = menu_button("更多", [("导出正文…", lambda: page.perform(page.export)),
                                       ("撤回全部版本", lambda: page.perform(page.withdraw))])
        top.addWidget(self.permission)
        top.addWidget(self.more)
        content.addLayout(top)
        detail = QHBoxLayout()
        self.versions = TeamCombo(objectName="teamVersion")
        self.versions.activated.connect(page.select_version)
        self.info = constrained(label("", "teamHint"))
        self.badge = label("", "teamTag")
        detail.addWidget(self.versions)
        detail.addWidget(self.info, 1)
        detail.addWidget(self.badge)
        content.addLayout(detail)
        self.note = label("", "teamNotice", wrap=True)
        self.note.setMaximumHeight(86)
        content.addWidget(self.note)
        self.body = QPlainTextEdit(readOnly=True, objectName="teamBody")
        self.body.setAccessibleName("共享文档正文")
        self.body.textChanged.connect(self.edited)
        content.addWidget(self.body, 1)
        self.lock = label("仅可查看文档信息\n\n如需阅读正文，请联系组管理员开通读取权限。", "teamLocked", wrap=True)
        self.lock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        content.addWidget(self.lock, 1)
        self.actions = QWidget()
        bottom = QHBoxLayout(self.actions)
        bottom.setContentsMargins(0, 0, 0, 0)
        self.length = constrained(label("", "teamHint"))
        bottom.addWidget(self.length, 1)
        self.images = page.control("查看原图", page.images)
        bottom.addWidget(self.images)
        self.ask = page.control("文档问答", page.questions)
        bottom.addWidget(self.ask)
        self.reject = page.control("退回", lambda: page.review(False))
        self.approve = page.control("审核发布", lambda: page.review(True), "primary")
        self.revise = page.control("提交修订", page.revise, "primary")
        for b in (self.reject, self.approve, self.revise):
            bottom.addWidget(b)
        content.addWidget(self.actions)
        self.stack.addWidget(self.reader)
        self.addWidget(paper)
        self.setStretchFactor(0, 0)
        self.setStretchFactor(1, 1)
        self.setSizes([298, 820])
        self.original = ""
        self.doc = None

    def fill(self, roots, selected):
        self.items.blockSignals(True)
        self.items.clear()
        self.count.setText(f"文档目录  {len(roots)}")
        for root, rows in roots.items():
            doc = rows[0]
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 70))
            item.setData(Qt.ItemDataRole.UserRole, root)
            item.setToolTip(doc["title"])
            self.items.addItem(item)
            self.items.setItemWidget(item, document_row(doc))
            if root == selected:
                self.items.setCurrentItem(item)
        self.items.blockSignals(False)

    def reset(self):
        self.clear_reader()
        self.items.blockSignals(True)
        self.items.clear()
        self.items.blockSignals(False)
        self.count.setText("文档目录  0")

    def clear_reader(self):
        self.doc = None
        self.original = ""
        self.body.setReadOnly(True)
        self.body.clear()
        self.title.clear()
        self.info.clear()
        self.info.setToolTip("")
        self.title.setToolTip("")
        self.note.clear()
        self.note.setToolTip("")
        self.versions.clear()
        self.stack.setCurrentIndex(0)
        self.empty_title.setText("还没有可见的文档")
        self.empty_detail.setText("点击「添加文档」提交第一份资料，或请管理员为你开通权限。")

    def display(self, doc, versions, payload):
        admin = doc["role"] == "admin"
        self.doc = doc
        self.title.setText(doc["title"])
        self.title.setToolTip(doc["title"])
        self.permission.setVisible(admin and doc["state"] != "withdrawn")
        self.more.setVisible(doc["can_read"])
        self.more.menu().actions()[-1].setVisible(admin and doc["state"] != "withdrawn")
        for version in versions:
            self.versions.addItem(f'V{version["revision"]}  ·  {STATES[version["state"]]}', version["id"])
        self.versions.setCurrentIndex(self.versions.findData(doc["id"]))
        self.info.setText(f'{doc["author"]}  ·  {local_time(doc["created"])}')
        self.info.setToolTip(self.info.text())
        self.badge.setText("管理员" if admin else LEVELS[doc["permission"]])
        self.stack.setCurrentWidget(self.reader)
        self.body.setVisible(doc["can_read"])
        self.actions.setVisible(doc["can_read"])
        self.lock.setVisible(not doc["can_read"])
        pending = doc["state"] == "pending"
        note = doc.get("review_note", "")
        if note:
            note = "审核意见  " + note
        elif pending:
            note = ("请核对正文，发布后已授权的成员可按权限访问。" if admin else
                    "已提交审核，管理员发布后其他获授权成员即可查看。")
        elif doc["state"] == "withdrawn":
            note = "该文档已撤回，只有管理员可查阅。"
        elif doc["permission"] == "edit" and not doc["can_edit"]:
            note = "当前版本只读。已有更新版本或修订正在审核中。"
        self.note.setText(note)
        self.note.setToolTip(note)
        self.note.setVisible(bool(note))
        self.reject.setVisible(admin and pending)
        self.approve.setVisible(admin and pending)
        self.revise.setVisible(doc["can_edit"])
        if payload is None:
            return
        self.images.setVisible(any(b.get("meta", {}).get("image_path") for b in payload["blocks"]))
        self.original = "\n\n".join(block["text"] for block in payload["blocks"])
        self.body.setPlainText(self.original)
        self.original = self.body.toPlainText()
        self.body.setReadOnly(not doc["can_edit"])
        self.edited()

    def dirty(self):
        return bool(self.doc and self.doc["can_edit"] and self.body.toPlainText() != self.original)

    def edited(self):
        if not self.doc:
            return
        dirty = self.dirty()
        tip = "未提交" if dirty else ("可编辑" if self.doc["can_edit"] else "只读")
        self.length.setText(f"{self.body.document().characterCount() - 1} 字  ·  {tip}")
        self.revise.setEnabled(dirty)
