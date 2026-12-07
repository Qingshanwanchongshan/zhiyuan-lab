"""窗口装配及关闭时的异步收尾。"""

import os
from pathlib import Path
import subprocess
import sys

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QSettings, QTimer, QUrl, Qt, QSize
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QGraphicsOpacityEffect, QPushButton, QScrollArea, QSizePolicy, QTabWidget, QVBoxLayout, QWidget,
)

from ..infra.resource import resource_path
from .chat_chrome import motion_enabled
from .chat_page import ChatPage
from .diagnostics_dialog import DiagnosticsDialog, SettingsDialog
from .lab_page import ComparePage
from .kb_graph_page import GraphPage
from .campus_pages import ChecklistPage
from .crawler_page import CrawlerPage
from .admin_page import AdminPage
from .navigation_icons import navigation_icon


def configure_workstation_font():
    chinese_fonts = ("Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans CJK SC", "Noto Sans SC", "PingFang SC")
    available = set(QFontDatabase.families())
    family = next((name for name in chinese_fonts if name in available), None)
    if family is None and os.name == "nt":
        directory = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        font_id = QFontDatabase.addApplicationFont(str(directory / "msyh.ttc"))
        families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
        if families:
            family = next((name for name in chinese_fonts if name in families), families[0])
    if family:
        QApplication.setFont(QFont(family))


class MainWindow(QMainWindow):
    def __init__(self, service, config=None, metrics=None, monitor=None):
        configure_workstation_font()
        super().__init__()
        self.service = service
        self.config = config
        self.metrics = metrics
        self.monitor = monitor
        self.settings_dialog = None
        self.diagnostics_dialog = None
        self.team_dialog = None
        self.conflict_dialog = None
        self.setWindowTitle("知源 · 本地知识库问答")
        self.resize(1400, 880)
        self.setStyleSheet(resource_path("ui", "workspace.qss").read_text(encoding="utf-8"))
        self.chat = ChatPage(service)
        self.lab = ComparePage(service, lambda: self.busy(self.lab))
        self.crawler = CrawlerPage(service, lambda: self.busy(self.crawler))
        self.chat.other_busy = lambda: self.busy(self.chat)
        self.tasks = (self.chat, self.lab, self.crawler)
        self.pages = QTabWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.pages.addTab(self.chat, "问答工作台")
        self.pages.addTab(self.lab, "同题对比")
        self.graph = GraphPage(service)
        self.graph.refresh()
        self.pages.addTab(self.graph, "知识图谱")
        if service.workspace:
            self.checklist = ChecklistPage(service, lambda: self.busy(self.checklist))
            self.tasks += (self.checklist,)
            self.pages.addTab(self.checklist, "办事清单")
            self.pages.currentChanged.connect(self.refresh_campus_documents)
            for page in (self.chat, self.crawler):
                page.runner.idle.connect(lambda: self.refresh_campus_documents(self.pages.currentIndex()))
        from .visual_eval_page import VisualEvalPage

        self.visual_eval = VisualEvalPage(service, self.busy)
        self.tasks += (self.visual_eval,)
        self.pages.addTab(self.visual_eval, "多模态评测")
        project_root = Path(__file__).resolve().parents[2]
        if (project_root / "config.json").is_file():
            from .training_review import TrainingReviewPage

            self.training_review = TrainingReviewPage(project_root)
            training_scroll = QScrollArea(widgetResizable=True, objectName="trainingScroll")
            training_scroll.setFrameShape(QFrame.Shape.NoFrame)
            training_scroll.viewport().setObjectName("trainingViewport")
            training_scroll.setWidget(self.training_review)
            self.pages.addTab(training_scroll, "训练结果")
            if os.environ.get("ZHIYUAN_SHOW_TRAINING_REVIEW") == "1":
                self.pages.setCurrentWidget(training_scroll)
        self.pages.addTab(self.crawler, "网页采集")
        if service.workspace:
            from .document_tools_page import DocumentToolsPage
            from .import_queue_page import ImportQueuePage

            self.document_tools = DocumentToolsPage(service, self.busy)
            self.tasks += (self.document_tools,)
            self.pages.addTab(self.document_tools, "资料分析")
            self.document_tools.documents_changed.connect(self.chat.refresh_documents)
            self.document_tools.documents_changed.connect(self.graph.refresh)
            self.document_tools.workspace_requested.connect(self.open_workspace)
            self.chat.runner.idle.connect(self.document_tools.refresh)
            self.crawler.runner.idle.connect(self.document_tools.refresh)
            self.import_queue = ImportQueuePage(service, self.busy)
            self.tasks += (self.import_queue,)
            self.pages.addTab(self.import_queue, "导入任务")
            self.import_queue.documents_changed.connect(self.chat.refresh_documents)
            self.import_queue.documents_changed.connect(self.graph.refresh)
            self.import_queue.documents_changed.connect(self.document_tools.refresh)
            self.admin = AdminPage(service, self.busy)
            self.tasks += (self.admin,)
            self.pages.addTab(self.admin, "知识库管理")
            self.admin.restored.connect(self.chat.refresh_documents)
            self.admin.restored.connect(self.graph.refresh)
            self.admin.restored.connect(self.document_tools.refresh)
            self.pages.currentChanged.connect(
                lambda index: self.admin.refresh() if self.pages.widget(index) is self.admin else None
            )
        self.graph.scope_selected.connect(self.select_scope)
        self.graph.import_requested.connect(self.import_from_graph)
        self.chat.runner.idle.connect(self.graph.refresh)
        self.crawler.runner.idle.connect(self.graph.refresh)
        self.crawler.imported.connect(self.chat.show_document)
        shell = QWidget(objectName="workspace")
        layout = QHBoxLayout(shell)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = QWidget(objectName="sidebar")
        sidebar.setFixedWidth(192)
        navigation_layout = QVBoxLayout(sidebar)
        navigation_layout.setContentsMargins(12, 22, 12, 16)
        navigation_layout.setSpacing(10)
        brand = QHBoxLayout()
        brand_mark = QLabel("知", objectName="brandMark")
        brand_mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_mark.setFixedSize(38, 38)
        brand.addWidget(brand_mark)
        brand.addWidget(QLabel("知源", objectName="brand"))
        brand.addStretch()
        navigation_layout.addLayout(brand)
        navigation_layout.addSpacing(14)
        self.navigation = QListWidget(objectName="navigation")
        self.navigation.setAccessibleName("主要导航")
        self.navigation.setIconSize(QSize(18, 18))
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        groups = (
            ("工作台", (("问答工作台", "chat"), ("资料分析", "folder"), ("知识图谱", "graph"))),
            ("资料工具", (("导入任务", "download"), ("网页采集", "web"),
                        ("知识库管理", "library"), ("办事清单", "folder"))),
            ("验证与评测", (("同题对比", "compare"), ("多模态评测", "image"), ("训练结果", "trend"))),
        )
        for name, entries in groups:
            section = QListWidgetItem(name)
            section.setFlags(Qt.ItemFlag.NoItemFlags)
            section.setForeground(QColor("#6d627f"))
            section.setSizeHint(QSize(0, 29))
            self.navigation.addItem(section)
            for title, icon in entries:
                index = next((i for i in range(self.pages.count()) if self.pages.tabText(i) == title), None)
                if index is not None:
                    item = QListWidgetItem(navigation_icon(icon), title)
                    item.setData(Qt.ItemDataRole.UserRole, index)
                    self.navigation.addItem(item)
        self.nav_marker = QFrame(self.navigation.viewport(), objectName="navMarker")
        self.nav_marker.setFixedSize(3, 22)
        self.nav_marker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.nav_marker.hide()
        self.nav_motion = QPropertyAnimation(self.nav_marker, b"pos", self)
        self.nav_motion.setDuration(270)
        self.nav_motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.navigation.verticalScrollBar().valueChanged.connect(lambda _: self.move_nav_marker(False))
        self.navigation.currentItemChanged.connect(self.navigate)
        self.pages.currentChanged.connect(self.sync_navigation)
        navigation_layout.addWidget(self.navigation, 1)
        self.settings_button = QPushButton("设置与工具", objectName="sidebarButton")
        navigation_layout.addWidget(self.settings_button)
        layout.addWidget(sidebar)
        content = QWidget(objectName="mainContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(16, 14, 16, 12)
        content_layout.setSpacing(12)
        header_bar = QWidget(objectName="workspaceHeader")
        header = QHBoxLayout(header_bar)
        header.setContentsMargins(18, 9, 14, 9)
        self.page_title = QLabel(objectName="pageTitle")
        header.addWidget(self.page_title)
        header.addStretch()
        jump = QPushButton("快速切换   Ctrl+K", objectName="workspaceJump")
        jump.clicked.connect(self.open_workspace_switcher)
        header.addWidget(jump)
        jump_key = QShortcut(QKeySequence("Ctrl+K"), self)
        jump_key.activated.connect(self.open_workspace_switcher)
        mode = ("Qwen3-VL · 按需加载" if getattr(service.backend, "supports_images", False)
                else "本地模型已加载") if service.backend else "原文摘录模式"
        header.addWidget(QLabel(mode, objectName="modelStatus"))
        content_layout.addWidget(header_bar)
        self.pages.tabBar().hide()
        content_layout.addWidget(self.pages, 1)
        layout.addWidget(content, 1)
        self.sync_navigation(self.pages.currentIndex())
        self.setCentralWidget(shell)
        self.page_effect = QGraphicsOpacityEffect(self.pages)
        self.page_effect.setOpacity(1.0)
        self.page_effect.setEnabled(False)
        self.pages.setGraphicsEffect(self.page_effect)
        self.page_transition = QPropertyAnimation(self.page_effect, b"opacity", self)
        self.page_transition.setDuration(290)
        self.page_transition.setStartValue(0.52)
        self.page_transition.setEndValue(1.0)
        self.page_transition.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.page_transition.finished.connect(self.finish_page_transition)
        self.pages.currentChanged.connect(self.animate_page)
        self._build_menu()
        self.settings_button.setMenu(self.tools_menu)
        QTimer.singleShot(0, lambda: self.move_nav_marker(False))
        self.menuBar().hide()
        self.closing = False
        for page in self.tasks:
            page.runner.idle.connect(self.check_close)

    def navigate(self, item, previous=None):
        if item is not None and item.data(Qt.ItemDataRole.UserRole) is not None:
            self.pages.setCurrentIndex(item.data(Qt.ItemDataRole.UserRole))

    def move_nav_marker(self, animate=True):
        item = self.navigation.currentItem()
        if item is None:
            return
        rect = self.navigation.visualItemRect(item)
        target = QPoint(0, rect.center().y() - self.nav_marker.height() // 2)
        was_visible = self.nav_marker.isVisible()
        self.nav_marker.setVisible(rect.intersects(self.navigation.viewport().rect()))
        self.nav_motion.stop()
        if animate and was_visible and motion_enabled():
            self.nav_motion.setStartValue(self.nav_marker.pos())
            self.nav_motion.setEndValue(target)
            self.nav_motion.start()
        else:
            self.nav_marker.move(target)

    def animate_page(self, _index):
        if self.isVisible() and motion_enabled():
            self.page_transition.stop()
            self.page_effect.setEnabled(True)
            self.page_transition.start()

    def finish_page_transition(self):
        self.page_effect.setEnabled(False)

    def open_workspace_switcher(self):
        dialog = QDialog(self, objectName="workspaceSwitcher")
        dialog.setWindowTitle("快速切换")
        dialog.resize(455, 420)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(17, 17, 17, 14)
        layout.setSpacing(10)
        search = QLineEdit(placeholderText="搜索页面或操作…", objectName="workspaceSearch")
        search.setAccessibleName("搜索工作台页面与操作")
        results = QListWidget(objectName="workspaceSearchResults")
        results.setAccessibleName("快速切换结果")
        layout.addWidget(search)
        layout.addWidget(results)
        actions = [
            ("切换到 " + self.pages.tabText(index), lambda index=index: self.pages.setCurrentIndex(index))
            for index in range(self.pages.count())
        ]

        def new_conversation():
            self.pages.setCurrentWidget(self.chat)
            self.chat.create_session()
            self.chat.question.setFocus()

        if self.service.workspace:
            actions.insert(0, ("新建会话", new_conversation))
        selected = []

        def filter_actions():
            words = search.text().casefold().split()
            results.clear()
            for index, (title, _) in enumerate(actions):
                if all(word in title.casefold() for word in words):
                    item = QListWidgetItem(title)
                    item.setData(Qt.ItemDataRole.UserRole, index)
                    results.addItem(item)
            if results.count():
                results.setCurrentRow(0)
            else:
                empty = QListWidgetItem("未找到匹配的页面或操作")
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                results.addItem(empty)

        def choose():
            item = results.currentItem()
            index = item.data(Qt.ItemDataRole.UserRole) if item else None
            if index is not None:
                selected.append(actions[index][1])
                dialog.accept()

        def move_selection(delta):
            row = results.currentRow()
            if row >= 0:
                results.setCurrentRow(max(0, min(results.count() - 1, row + delta)))

        search.textChanged.connect(filter_actions)
        search.returnPressed.connect(choose)
        results.itemActivated.connect(choose)
        for key, step in (("Up", -1), ("Down", 1)):
            shortcut = QShortcut(QKeySequence(key), search)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(lambda step=step: move_selection(step))
        filter_actions()
        search.setFocus()
        if dialog.exec() == QDialog.DialogCode.Accepted and selected:
            selected[0]()

    def sync_navigation(self, index):
        self.page_title.setText(self.pages.tabText(index))
        self.navigation.blockSignals(True)
        for row in range(self.navigation.count()):
            item = self.navigation.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == index:
                self.navigation.setCurrentItem(item)
                break
        self.navigation.blockSignals(False)
        self.move_nav_marker()

    # ------------------------------------------------------------ 菜单
    def _build_menu(self):
        tools = self.menuBar().addMenu("工具")
        self.tools_menu = tools
        motion_settings = QSettings("ZhiYuan", "Appearance")
        motion = QAction("界面动效", self, checkable=True)
        motion.setChecked(motion_settings.value("motion", True, type=bool))
        QApplication.instance().setProperty("zhiyuanMotion", motion.isChecked())
        motion.toggled.connect(lambda enabled: self.set_motion(motion_settings, enabled))
        tools.addAction(motion)
        if self.service.workspace:
            team = QAction("团队资料与审核…", self)
            team.triggered.connect(self.open_team)
            tools.addAction(team)
            conflict = QAction("文档冲突与变化影响…", self)
            conflict.triggered.connect(self.open_conflicts)
            tools.addAction(conflict)
            tools.addSeparator()
        if self.config is not None:
            settings = QAction("设置与配置…", self)
            settings.triggered.connect(self.open_settings)
            tools.addAction(settings)
        diagnostics = QAction("运行诊断…", self)
        diagnostics.triggered.connect(self.open_diagnostics)
        tools.addAction(diagnostics)
        tools.addSeparator()
        workspace = QAction("打开其他工作区…", self)
        workspace.triggered.connect(self.choose_workspace)
        tools.addAction(workspace)
        logs = QAction("打开日志目录", self)
        logs.triggered.connect(self.open_logs)
        tools.addAction(logs)
        data = QAction("打开数据目录", self)
        data.triggered.connect(self.open_data)
        tools.addAction(data)
        tools.addSeparator()
        about = QAction("关于知源", self)
        about.triggered.connect(self.show_about)
        tools.addAction(about)

    def choose_workspace(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开工作区", "", "SQLite (*.sqlite3 *.db)")
        if path:
            self.open_workspace(path)

    def open_team(self):
        from .team_dialog import TeamDialog

        if self.team_dialog is None or not self.team_dialog.isVisible():
            self.team_dialog = TeamDialog(self.service, self)
            self.team_dialog.runner.idle.connect(self.check_close)
        self.team_dialog.show()
        self.team_dialog.raise_()
        self.team_dialog.activateWindow()

    def open_conflicts(self):
        from .conflict_dialog import ConflictDialog

        if self.conflict_dialog is None or not self.conflict_dialog.isVisible():
            self.conflict_dialog = ConflictDialog(self.service, self)
            self.conflict_dialog.runner.idle.connect(self.check_close)
        self.conflict_dialog.show()
        self.conflict_dialog.raise_()
        self.conflict_dialog.activateWindow()

    def open_workspace(self, path):
        args = [sys.executable, "-B", "-m", "zhiyuan_rag.main", "--portable", "--workspace", path]
        if self.config is not None:
            args += ["--config", str(self.config.user_path)]
        try:
            subprocess.Popen(args, cwd=Path(__file__).resolve().parents[2],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            QMessageBox.warning(self, "工作区启动失败", str(exc))

    def open_settings(self):
        if self.config is None:
            return
        self.statusBar().showMessage("配置修改会校验后原子保存")
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(self.config, self)
            self.settings_dialog.saved.connect(self.on_config_saved)
        self.settings_dialog.refresh_overview()
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def on_config_saved(self, change):
        note = "配置已保存并立即生效"
        if change.needs_restart():
            note = "配置已保存，重启后生效：" + "、".join(change.reload_required)
        self.statusBar().showMessage(note, 8000)

    def open_diagnostics(self):
        if self.diagnostics_dialog is None:
            self.diagnostics_dialog = DiagnosticsDialog(
                self.config, metrics=self.metrics, monitor=self.monitor,
                service=self.service, parent=self,
            )
        self.diagnostics_dialog.refresh()
        self.diagnostics_dialog.show()
        self.diagnostics_dialog.raise_()
        self.diagnostics_dialog.activateWindow()

    def open_logs(self):
        from ..infra import logger as logmod

        paths = logmod.current_paths()
        target = paths.directory if paths else str(self.config.user_path.parent if self.config else ".")
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def open_data(self):
        from ..infra import resource

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(resource.app_data_dir())))

    def show_about(self):
        from ..infra import resource

        QMessageBox.about(
            self, "关于知源",
            f"知源 {resource.APP_VERSION}\n本地 RAG 知识库问答助手\n\n"
            "检索、生成与引用定位全部在本机完成。\n"
            f"数据目录：{resource.app_data_dir()}",
        )

    def busy(self, active=None):
        surfaces = (*self.tasks, self.team_dialog, self.conflict_dialog)
        return any(page.runner.thread is not None for page in surfaces if page is not None and page is not active)

    def select_scope(self, scope):
        self.chat.set_scope((scope[0], tuple(scope[1]) if scope[1] is not None else None, scope[2]))
        self.pages.setCurrentWidget(self.chat)

    def import_from_graph(self):
        self.pages.setCurrentWidget(self.chat)
        self.chat.import_files()

    def refresh_campus_documents(self, index):
        page = self.pages.widget(index)
        if page is self.checklist and not self.busy():
            page.refresh_documents()

    def set_motion(self, settings, enabled):
        settings.setValue("motion", enabled)
        QApplication.instance().setProperty("zhiyuanMotion", enabled)
        self.chat.welcome_canvas.sync_motion()
        self.chat.update_controls()
        if not enabled:
            self.page_transition.stop()
            self.finish_page_transition()
            self.move_nav_marker(False)

    def closeEvent(self, event):
        if self.busy():
            self.closing = True
            self.chat.closing = True
            self.pages.setEnabled(False)
            self.statusBar().showMessage("正在停止后台任务")
            for page in (*self.tasks, self.team_dialog, self.conflict_dialog):
                if page is not None:
                    page.runner.stop()
            event.ignore()
        else:
            event.accept()

    def check_close(self):
        if self.closing and not self.busy():
            QTimer.singleShot(0, self.close)
