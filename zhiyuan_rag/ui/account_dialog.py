"""Local login, registration, password changes and administrator user controls."""
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QFormLayout, QLineEdit, QLabel,
                              QPushButton, QHBoxLayout, QComboBox, QMessageBox)

class AccountDialog(QDialog):
    def __init__(self, accounts, parent=None, *, login=False):
        super().__init__(parent)
        self.accounts = accounts
        self.login_mode = login
        self.setWindowTitle("知源 · 登录与注册" if login else "账号与权限")
        self.resize(440, 300)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("首次注册的账号为管理员，后续注册为普通用户。" if login else
                               f"当前账号：{accounts.actor().username} · {accounts.actor().role}"))
        form = QFormLayout()
        self.username = QLineEdit()
        self.password = QLineEdit(); self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.new_password = QLineEdit(); self.new_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.form = form
        self.register_mode = False
        if login: form.addRow("用户名", self.username)
        form.addRow("密码" if login else "原密码", self.password)
        form.addRow("确认密码" if login else "新密码（至少8位）", self.new_password)
        if login: form.setRowVisible(self.new_password, False)
        layout.addLayout(form)
        self.status = QLabel(); self.status.setWordWrap(True); layout.addWidget(self.status)
        row = QHBoxLayout(); layout.addLayout(row)
        if login:
            self.mode_button = QPushButton("切换到注册")
            self.mode_button.clicked.connect(self.toggle_mode)
            row.addWidget(self.mode_button)
            self.submit_button = QPushButton("登录")
            self.submit_button.clicked.connect(self.submit)
            row.addWidget(self.submit_button)
            self.password.returnPressed.connect(self.submit)
            self.new_password.returnPressed.connect(self.submit)
        else:
            self.button("修改密码", self.change_password, row)
            if accounts.actor().is_admin:
                self.button("用户管理…", lambda: UserManagementDialog(accounts, self).exec(), row)
            self.button("关闭", self.accept, row)

    def button(self, title, callback, row):
        button = QPushButton(title)
        def safe():
            try: callback()
            except Exception as exc: self.status.setText(str(exc))
        button.clicked.connect(safe); row.addWidget(button)

    def sign_in(self):
        try:
            self.accounts.login(self.username.text(), self.password.text())
            self.password.clear(); self.new_password.clear(); self.accept()
        except Exception as exc: self.status.setText(str(exc))

    def register(self):
        if self.password.text() != self.new_password.text():
            raise ValueError("两次密码不一致")
        self.accounts.register(self.username.text(), self.password.text())
        self.password.clear(); self.new_password.clear()
        self.status.setText("注册成功，请输入密码登录")

    def change_password(self):
        self.accounts.change_password(self.password.text(), self.new_password.text())
        self.password.clear(); self.new_password.clear(); self.status.setText("密码已修改")


    def toggle_mode(self):
        self.register_mode = not self.register_mode
        self.form.setRowVisible(self.new_password, self.register_mode)
        self.submit_button.setText("注册" if self.register_mode else "登录")
        self.mode_button.setText("返回登录" if self.register_mode else "切换到注册")
        self.new_password.clear()
        self.status.clear()

    def submit(self):
        try:
            if self.register_mode:
                self.register()
                self.toggle_mode()
                self.status.setText("注册成功，请输入密码登录")
            else:
                self.sign_in()
        except Exception as exc:
            self.status.setText(str(exc))


class UserManagementDialog(QDialog):
    """Administrator-only account management with guarded service methods."""
    def __init__(self, accounts, parent=None):
        if not accounts.actor().is_admin:
            raise PermissionError("只有管理员可以打开用户管理")
        super().__init__(parent)
        self.accounts = accounts
        self.setWindowTitle("管理员 · 用户管理")
        self.resize(560, 260)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("选择账号后可设为管理员、封禁或恢复。角色变更后，该用户需要重新登录。"))
        self.users = QComboBox(); layout.addWidget(self.users)
        self.status = QLabel(); self.status.setWordWrap(True); layout.addWidget(self.status)
        row = QHBoxLayout(); layout.addLayout(row)
        for label, action in [("设为管理员", "promote"), ("封禁账号", "ban"), ("恢复封禁", "restore")]:
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, choice=action: self.apply(choice))
            row.addWidget(button)
        refresh = QPushButton("刷新"); refresh.clicked.connect(self.refresh_users); row.addWidget(refresh)
        self.refresh_users()

    def refresh_users(self):
        try:
            selected = self.users.currentData()
            self.users.clear()
            for user in self.accounts.users():
                self.users.addItem(f"{user['username']} · {'管理员' if user['role']=='admin' else '普通用户'} · {'已封禁' if user['disabled'] else '正常'}", user['id'])
            index = self.users.findData(selected)
            if index >= 0: self.users.setCurrentIndex(index)
        except Exception as exc:
            self.status.setText(str(exc))

    def apply(self, action):
        user_id = self.users.currentData()
        if user_id is None: return
        if QMessageBox.question(self, "确认操作", "确认对所选账号执行此操作？") != QMessageBox.StandardButton.Yes:
            return
        try:
            if action == "promote": self.accounts.promote(user_id)
            else: self.accounts.set_disabled(user_id, action == "ban")
            self.refresh_users(); self.status.setText("账号已更新")
        except Exception as exc:
            self.status.setText(str(exc))
