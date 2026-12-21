"""知识库、对话与原文三栏。"""

from html import escape
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer, QSize, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, QTextDocumentFragment
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QToolButton,
    QSplitter, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from ..core.verifier import CITATION
from ..infra.resource import resource_path
from ..services.qa_service import Source, final_answer, strip_block_notice
from .chat_chrome import PromptInput, RevealPanel, WelcomeCanvas, motion_enabled
from .doc_viewer import DocViewer
from .markdown_renderer import markdown_to_html, render_turn_header_html
from .navigation_icons import navigation_icon
from .trace_panel import TracePanel
from .workers import TaskRunner

DEMO_PATH = resource_path("ui", "demo_notice.md")
DEMO_QUESTION = "报名截止日期是哪天？"
DOCUMENT_FILTER = "文档与图片 (*.pdf *.docx *.md *.markdown *.txt *.png *.jpg *.jpeg *.webp *.bmp)"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
DOC_EXTS = {".pdf", ".docx", ".md", ".markdown", ".txt"}
MARKDOWN_FLAGS = (QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                  | QTextDocument.MarkdownFeature.MarkdownNoHTML)
ANSWER_STYLE = (
    "p { line-height: 155%; margin-bottom: 10px; }"
    "a { color: #5543c1; text-decoration: none; font-weight: 600; }"
)
VISIBLE_HISTORY = 24


def panel_layout(panel):
    panel.setObjectName("panel")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(18, 20, 18, 18)
    layout.setSpacing(12)
    return layout


class ChatPage(QWidget):
    memory_saved = Signal()

    def __init__(self, service):
        super().__init__()
        self.setAcceptDrops(True)
        self.service = service
        self.request_id = None
        self.sources = {}
        self.running_sources = {}
        self.confirmed_sources = set()
        self.blocked_claims = []
        self.pending = []
        self.closing = False
        self.other_busy = lambda: False
        self.scope = None
        self.workspace = service.workspace
        self.response_session = None
        self.running_question = ""
        self.draft = ""
        self.displayed_question = ""
        self.displayed_answer = ""
        self.displayed_markdown = ""
        self._last_render_args = None
        self._stream_prefix_html = ""
        self._dark_theme = False
        self.session_turns = []
        self.history_sources = {}
        self.history_claims = {}
        self.input_session = None
        self.session_drafts = {}
        self.import_details = []
        self.images = []
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self.flush)

        self.documents = QListWidget()
        self.documents.setAccessibleName("知识库文档")
        self.documents.setObjectName("documentList")
        self.documents.setSpacing(5)
        self.documents.itemClicked.connect(self.preview_document)
        self.documents.itemActivated.connect(self.preview_document)
        self.documents.currentItemChanged.connect(self.update_controls)
        self.document_count = QLabel(objectName="muted")
        self.import_button = QPushButton("导入文档")
        self.import_button.setObjectName("primary")
        self.import_button.clicked.connect(self.import_files)
        self.demo_button = QPushButton("载入演示文档")
        self.demo_button.clicked.connect(self.load_demo)
        self.replace_button = QPushButton("替换")
        self.replace_button.setToolTip("用新文件替换所选文档")
        self.replace_button.clicked.connect(self.replace_selected)
        self.rebuild_button = QPushButton("重建 PDF 索引")
        self.rebuild_button.setToolTip("重新解析所选 PDF 并更新知识库索引")
        self.rebuild_button.clicked.connect(self.rebuild_selected)
        self.remove_button = QPushButton("移除")
        self.remove_button.setToolTip("将所选文档移出知识库")
        self.remove_button.clicked.connect(self.remove_selected)
        self.import_report = QPushButton("查看导入明细")
        self.import_report.clicked.connect(self.show_import_report)
        self.import_report.hide()
        left = QWidget()
        left.setMinimumWidth(178)
        left_layout = panel_layout(left)
        left_layout.addWidget(QLabel("知识库", objectName="sectionTitle"))
        left_layout.addWidget(self.document_count)
        left_layout.addWidget(self.import_button)
        left_layout.addWidget(self.demo_button)
        left_layout.addWidget(self.documents, 1)
        management = QHBoxLayout()
        management.addWidget(self.replace_button)
        management.addWidget(self.remove_button)
        left_layout.addLayout(management)
        left_layout.addWidget(self.rebuild_button)
        left_layout.addWidget(self.import_report)

        self.answer = QTextBrowser(openExternalLinks=False, openLinks=False)
        self.answer.setObjectName("answer")
        self.answer.setAccessibleName("回答")
        self.answer.document().setDocumentMargin(12)
        self.answer.document().setDefaultStyleSheet(ANSWER_STYLE)
        self.answer.anchorClicked.connect(self.open_link)
        self.question = PromptInput()
        self.question.setAccessibleName("问题")
        self.question.submitted.connect(self.ask)
        self.question.image_pasted.connect(self.add_image_paths)
        self.question.files_dropped.connect(self.handle_dropped_paths)
        self.question.textChanged.connect(self.update_controls)
        self.send = QPushButton("发送")
        self.send.setObjectName("primary")
        self.send.clicked.connect(self.ask)
        self.stop = QPushButton("停止")
        self.stop.clicked.connect(self.stop_task)
        self.stop.setEnabled(False)
        self.answer_model = QComboBox()
        self.answer_model.addItems(["当前模型 · 完整回答", "V2 · 简短回答"])
        self.answer_model.setAccessibleName("回答模型")
        self.answer_model.setToolTip("V2 用于文字资料短答案；图片请使用当前模型。")
        self.mode = QComboBox()
        self.mode.addItems(["快速问答", "深度问答"])
        self.mode.setAccessibleName("检索模式")
        self.verify_citations = QCheckBox("引用核验")
        self.verify_citations.setChecked(True)
        self.verify_citations.setToolTip("取消勾选后直接显示模型回答，深度问答仍会重排检索结果。")
        self.tool_agent = QCheckBox("工具 Agent")
        self.tool_agent.setChecked(True)
        self.tool_agent.setToolTip("默认开启：自动规划调用混合检索、表格统计、版本差异与记忆查询，并在「处理过程」实时展示步骤。")
        self.tool_agent.toggled.connect(self.update_controls)
        self.web_search = QCheckBox("联网搜索")
        self.web_search.setToolTip("开启后，问题会发送给你设置的搜索服务。")
        self.web_preferences = QSettings("ZhiYuan", "WebSearch")
        endpoint = self.web_preferences.value("endpoint", "", type=str)
        hosts = self.web_preferences.value("hosts", "", type=str)
        self.web_options = (endpoint, tuple(hosts.split()))
        self.web_settings = QPushButton("网站范围")
        self.web_settings.clicked.connect(self.configure_web_search)
        self.web_search.toggled.connect(self.update_controls)
        self.status = QLabel("等待导入", objectName="chatStatus")
        self.status.setWordWrap(True)
        self.trace_button = QPushButton("处理过程", checkable=True, objectName="quiet")
        self.scope_button = QPushButton()
        self.scope_button.hide()
        self.scope_button.clicked.connect(lambda: self.set_scope(None))
        self.trace = TracePanel()
        self.attempts = QListWidget()
        self.attempts.setAccessibleName("工具调用、引用核验与补查记录")
        self.attempts.setMaximumHeight(90)
        process = RevealPanel(objectName="toolProcess")
        process_layout = QVBoxLayout(process)
        process_layout.setContentsMargins(8, 8, 8, 8)
        process_layout.addWidget(self.trace)
        process_layout.addWidget(self.attempts)
        process.hide()
        self.trace_button.toggled.connect(process.reveal)
        center = QWidget()
        centered = QHBoxLayout(center)
        centered.setContentsMargins(0, 0, 0, 0)
        centered.addStretch()
        conversation = QWidget(objectName="conversation")
        conversation.setMaximumWidth(900)
        center_layout = QVBoxLayout(conversation)
        center_layout.setContentsMargins(18, 12, 18, 16)
        center_layout.setSpacing(12)
        centered.addWidget(conversation, 1)
        centered.addStretch()
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.show_original = QPushButton("查看原文", checkable=True)
        for widget in (self.answer_model, self.mode, self.tool_agent, self.web_search):
            controls.addWidget(widget)
        options = QPushButton("选项", checkable=True, objectName="quiet")
        extra_options = QWidget()
        extra_layout = QHBoxLayout(extra_options)
        extra_layout.setContentsMargins(0, 0, 0, 0)
        extra_layout.addWidget(self.verify_citations)
        extra_layout.addWidget(self.web_settings)
        extra_layout.addStretch()
        extra_options.hide()
        options.toggled.connect(extra_options.setVisible)
        controls.addWidget(options)
        self.sessions = QComboBox()
        self.sessions.setAccessibleName("问答会话")
        self.sessions.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.sessions.setMinimumContentsLength(6)
        self.sessions.currentIndexChanged.connect(self.switch_session)
        self.new_session = QPushButton("新建会话")
        self.new_session.setObjectName("quiet")
        self.new_session.clicked.connect(self.create_session)
        self.rename_session_btn = QPushButton("重命名")
        self.rename_session_btn.setObjectName("quiet")
        self.rename_session_btn.setToolTip("重命名当前会话")
        self.rename_session_btn.clicked.connect(self.rename_current_session)
        self.export_session_btn = QPushButton("导出会话")
        self.export_session_btn.setObjectName("quiet")
        self.export_session_btn.setToolTip("导出当前会话全部轮次为带引用的 Markdown")
        self.export_session_btn.clicked.connect(self.export_full_session)
        self.turn_list = QComboBox()
        self.turn_list.setAccessibleName("会话问答记录")
        self.turn_list.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.turn_list.setMinimumContentsLength(10)
        self.turn_list.currentIndexChanged.connect(self.show_turn)
        self.turn_list.hide()
        self.show_library = QPushButton("知识库", checkable=True)
        self.history_button = QPushButton("历史记录", checkable=True)
        self.history_button.toggled.connect(self.turn_list.setVisible)
        for button in (self.show_library, self.history_button, self.show_original):
            button.setObjectName("quiet")
        if self.workspace:
            history_controls = QHBoxLayout()
            history_controls.addWidget(self.show_library)
            self.sessions.setMaximumWidth(240)
            history_controls.addWidget(self.sessions, 1)
            history_controls.addWidget(self.rename_session_btn)
            history_controls.addWidget(self.export_session_btn)
            history_controls.addStretch()
            history_controls.addWidget(self.history_button)
            history_controls.addWidget(self.show_original)
            history_controls.addWidget(self.new_session)
            center_layout.addLayout(history_controls)
            center_layout.addWidget(self.turn_list)
        else:
            history_controls = QHBoxLayout()
            history_controls.addWidget(self.show_library)
            history_controls.addStretch()
            history_controls.addWidget(self.show_original)
            center_layout.addLayout(history_controls)
        self.body = QStackedWidget()
        welcome = self.welcome_canvas = WelcomeCanvas()
        welcome_layout = QVBoxLayout(welcome)
        welcome_layout.setContentsMargins(12, 10, 12, 26)
        welcome_layout.addStretch(1)
        title = QLabel("今天想查些什么？", objectName="welcomeTitle")
        title.setWordWrap(True)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.welcome_hint = QLabel(objectName="muted")
        self.welcome_hint.setWordWrap(True)
        self.welcome_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        welcome_layout.addWidget(title)
        welcome_layout.addWidget(self.welcome_hint)
        welcome_layout.addSpacing(20)
        welcome_actions = QHBoxLayout()
        welcome_actions.setSpacing(14)
        welcome_actions.addStretch()
        import_documents = QPushButton("导入资料", objectName="welcomeAction")
        import_documents.setIcon(navigation_icon("folder"))
        import_documents.clicked.connect(self.import_files)
        read_image = QPushButton("图片提问", objectName="welcomeAction")
        read_image.setIcon(navigation_icon("image"))
        read_image.clicked.connect(self.attach_images)
        try_demo = QPushButton("载入演示文档", objectName="quiet")
        try_demo.clicked.connect(self.load_demo)
        welcome_actions.addWidget(import_documents)
        welcome_actions.addWidget(read_image)
        welcome_actions.addStretch()
        welcome_layout.addLayout(welcome_actions)
        demo_row = QHBoxLayout()
        demo_row.addStretch()
        demo_row.addWidget(try_demo)
        demo_row.addStretch()
        welcome_layout.addLayout(demo_row)
        welcome_layout.addStretch(1)
        self.body.addWidget(welcome)
        self.body.addWidget(self.answer)
        center_layout.addWidget(self.body, 1)
        center_layout.addWidget(process)
        status_row = QHBoxLayout()
        self.activity = QProgressBar()
        self.activity.setObjectName("chatActivity")
        self.activity.setAccessibleName("正在处理问题")
        self.activity.setRange(0, 0)
        self.activity.setTextVisible(False)
        self.activity.setFixedSize(42, 5)
        self.activity.hide()
        status_row.addWidget(self.activity)
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.scope_button)
        self.jump_latest = QPushButton("回到最新", objectName="quiet")
        self.jump_latest.clicked.connect(self.scroll_to_latest)
        self.jump_latest.hide()
        status_row.addWidget(self.jump_latest)
        scrollbar = self.answer.verticalScrollBar()
        scrollbar.valueChanged.connect(self.update_jump_latest)
        scrollbar.rangeChanged.connect(self.update_jump_latest)
        self.body.currentChanged.connect(self.update_jump_latest)
        status_row.addWidget(self.trace_button)
        self.copy_answer = QPushButton("复制", objectName="quiet")
        self.copy_answer.clicked.connect(lambda: QApplication.clipboard().setText(self.displayed_answer))
        self.export_answer = QPushButton("导出", objectName="quiet")
        self.export_answer.clicked.connect(self.save_answer)
        self.pin_memory_button = QPushButton("沉淀记忆", objectName="quiet")
        self.pin_memory_button.setToolTip("将本轮高质量问答保存为工作区长期记忆，可选沉淀入知识库")
        self.pin_memory_button.clicked.connect(self.pin_answer_to_memory)
        self.feedback_button = QPushButton("反馈", objectName="quiet")
        self.feedback_button.clicked.connect(self.give_feedback)
        for button in (self.copy_answer, self.export_answer, self.pin_memory_button, self.feedback_button):
            button.hide()
            status_row.addWidget(button)
        center_layout.addLayout(status_row)
        compose = QHBoxLayout()
        self.attach = QPushButton("图片")
        self.attach.setObjectName("quiet")
        self.attach.setIcon(navigation_icon("image"))
        self.attach.setToolTip("添加图片")
        self.attach.clicked.connect(self.attach_images)
        self.clear_images = QPushButton("清除图片")
        self.clear_images.setObjectName("quiet")
        self.clear_images.clicked.connect(self.reset_images)
        self.image_hint = QLabel()
        attachments = QHBoxLayout()
        attachments.addWidget(self.clear_images)
        attachments.addWidget(self.image_hint)
        self.thumbnails = QHBoxLayout()
        attachments.addLayout(self.thumbnails)
        attachments.addStretch()
        composer = QWidget(objectName="composer")
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(12, 8, 12, 11)
        composer_layout.setSpacing(4)
        compose.addWidget(self.question, 1)
        composer_layout.addLayout(compose)
        composer_layout.addLayout(attachments)
        controls.insertWidget(0, self.attach)
        controls.addStretch()
        controls.addWidget(self.stop)
        controls.addWidget(self.send)
        composer_layout.addLayout(controls)
        composer_layout.addWidget(extra_options)
        def place_composer(index):
            focused = self.question.hasFocus()
            if index == 0:
                welcome_layout.insertWidget(4, composer)
            else:
                center_layout.addWidget(composer)
            composer.show()
            if focused:
                self.question.setFocus()

        self.body.currentChanged.connect(place_composer)
        place_composer(self.body.currentIndex())
        self.question.setObjectName("questionInput")
        self.question.setPlaceholderText("向知源提问…")
        self.question.setToolTip("Enter 发送，Shift + Enter 换行")

        self.references = QListWidget()
        self.references.setObjectName("referenceList")
        self.references.setAccessibleName("回答引用")
        self.references.setFixedHeight(45)
        self.references.setWordWrap(True)
        self.references.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.references.itemActivated.connect(self.open_item)
        self.references.itemClicked.connect(self.open_item)
        self.viewer = DocViewer()
        right = QWidget()
        self.source_panel = right
        right.setMinimumWidth(230)
        right_layout = panel_layout(right)
        right_layout.addWidget(QLabel("来源与原文", objectName="sectionTitle"))
        self.reference_hint = QLabel("回答中的引用将显示在这里。", objectName="muted")
        self.reference_hint.setWordWrap(True)
        right_layout.addWidget(self.reference_hint)
        right_layout.addWidget(self.references)
        right_layout.addWidget(self.viewer, 1)

        splitter = self.splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)
        for widget in (left, center, right):
            splitter.addWidget(widget)
        left.hide()
        right.hide()
        self.show_library.toggled.connect(lambda visible: self.toggle_panel(left, self.show_original, visible))
        self.show_original.toggled.connect(lambda visible: self.toggle_panel(right, self.show_library, visible))
        splitter.setCollapsible(1, False)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([205, 660, 270])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)
        self.refresh_documents()
        if self.workspace:
            self.load_sessions()
            if self.sessions.count() == 0:
                self.create_session()
            else:
                self.switch_session()
        self.update_controls()

    def toggle_panel(self, panel, other_button, visible):
        if visible and self.splitter.width() < 940:
            other_button.setChecked(False)
        panel.setVisible(visible)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() < 940 and self.show_original.isChecked() and self.show_library.isChecked():
            self.show_library.setChecked(False)

    def start(self, job, *, session=None):
        self.send.setEnabled(False)
        self.import_button.setEnabled(False)
        self.demo_button.setEnabled(False)
        self.stop.setEnabled(True)
        self.response_session = session
        self.request_id = self.runner.start(job)
        if not self.timer.isActive():
            self.timer.start()
        self.update_controls()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if paths:
                self.handle_dropped_paths(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def handle_dropped_paths(self, paths):
        if self.other_busy() or self.runner.thread is not None or self.closing:
            self.status.setText("请等待当前任务结束后再拖入文件")
            return
        docs, imgs = [], []
        for raw in paths:
            p = Path(raw)
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if child.is_file() and child.suffix.lower() in (DOC_EXTS | IMAGE_EXTS):
                        docs.append(str(child))
            elif p.is_file():
                ext = p.suffix.lower()
                if ext in IMAGE_EXTS:
                    imgs.append(str(p))
                elif ext in DOC_EXTS:
                    docs.append(str(p))
        if imgs and not docs:
            self.add_image_paths(imgs)
            self.status.setText(f"已拖入 {len(imgs)} 张图片作为提问附件（可直接提问）")
        elif docs:
            self.queue_import(docs + imgs)

    def add_image_paths(self, paths):
        if isinstance(paths, str):
            paths = [paths]
        if not paths:
            return
        from ..services.visual_documents import store_attachment

        try:
            root = self.workspace.path.parent if self.workspace else Path.cwd() / "data"
            self.images.extend(str(store_attachment(path, root / "attachments")) for path in paths)
            self.images = list(dict.fromkeys(self.images))
            self.image_hint.setText(f"已添加 {len(self.images)} 张图片")
            self.refresh_thumbnails()
            self.update_controls()
        except Exception as exc:
            QMessageBox.warning(self, "图片读取失败", str(exc))

    def reload_workspace(self):
        """Reload documents and sessions after an in-process workspace hot-switch."""
        self.workspace = self.service.workspace
        self.scope = None
        self.scope_button.hide()
        self.session_drafts.clear()
        self.input_session = None
        self.reset_images()
        self.sources.clear()
        self.running_sources.clear()
        self.blocked_claims.clear()
        self.viewer.clear_source()
        self.references.clear()
        self.refresh_documents()
        if self.workspace:
            self.load_sessions()
            if self.sessions.count() == 0:
                self.create_session()
            else:
                self.switch_session()
        self.update_controls()

    def import_files(self):
        if self.other_busy():
            self.status.setText("请等待其他知识库任务结束")
            return
        files, _ = QFileDialog.getOpenFileNames(
            self, "导入文档", "", DOCUMENT_FILTER,
        )
        if not files:
            return
        self.queue_import(files)

    def load_demo(self):
        if self.other_busy():
            self.status.setText("请等待其他知识库任务结束")
            return
        self.queue_import([str(DEMO_PATH)], demo=True)

    def queue_import(self, files, *, demo=False, replace_id=None, rebuild=False):
        if self.runner.thread is not None or self.closing:
            return
        self.status.setText("正在重建 PDF 索引" if rebuild else (
            "正在解析新版本" if replace_id else "正在解析和建立索引"
        ))
        self.status.setToolTip("")
        self.import_details = []
        self.import_report.hide()

        def import_job(request_id, cancelled):
            details = []
            counts = {"imported": 0, "replaced": 0, "duplicate": 0, "failed": 0}
            for path in files:
                if cancelled.is_set():
                    break
                try:
                    if rebuild:
                        result = self.service.rebuild_document(replace_id)
                    elif replace_id:
                        result = self.service.replace_document(replace_id, path)
                    else:
                        result = self.service.add_document(path, title="社团招新通知（演示）" if demo else None)
                except Exception as exc:
                    counts["failed"] += 1
                    details.append(f"失败 · {Path(path).name}：{exc}")
                else:
                    counts[result.status] += 1
                    outcome = {"imported": "已导入", "replaced": "已重建索引" if rebuild else "已替换",
                               "duplicate": "重复，已跳过"}
                    detail = f"{outcome[result.status]} · {Path(path).name}"
                    details.append(f"{detail}：{result.message}" if result.message else detail)
                    yield {"request_id": request_id, "type": "imported", "doc_id": result.doc_id,
                           "demo": demo, "status": result.status}
            messages = []
            if cancelled.is_set():
                messages.append("已停止")
            for kind, label in (("imported", "导入"), ("replaced", "重建索引" if rebuild else "替换"),
                                ("duplicate", "重复"), ("failed", "失败")):
                if counts[kind]:
                    messages.append(f"{label} {counts[kind]} 份")
            yield {"request_id": request_id, "type": "import_done", "text": " · ".join(messages),
                   "details": details}

        self.start(import_job)

    def selected_document(self):
        item = self.documents.currentItem()
        if item and self.runner.thread is None and not self.closing and not self.other_busy():
            return item.data(Qt.ItemDataRole.UserRole)
        return None

    def replace_selected(self):
        doc_id = self.selected_document()
        if doc_id is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择替换文件", "", DOCUMENT_FILTER)
        if path:
            self.queue_import([path], replace_id=doc_id)

    def rebuild_selected(self):
        doc_id = self.selected_document()
        if doc_id is not None:
            self.queue_import([self.service.store.documents[doc_id].path], replace_id=doc_id, rebuild=True)

    def remove_selected(self):
        doc_id = self.selected_document()
        if doc_id is None:
            return
        title = self.documents.currentItem().text()
        confirmation = QMessageBox(self)
        confirmation.setWindowTitle("从知识库移除文档")
        confirmation.setTextFormat(Qt.TextFormat.PlainText)
        confirmation.setText(f"将「{title}」移出知识库？")
        confirmation.setInformativeText("本地文件和历史回答中的引用会保留。")
        confirmation.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        if confirmation.exec() != QMessageBox.StandardButton.Yes:
            return

        def job(request_id, cancelled):
            if not cancelled.is_set():
                removed = self.service.remove_document(doc_id)
                yield {"request_id": request_id, "type": "removed", "removed": removed}

        self.status.setText("正在更新检索索引")
        self.start(job)

    def show_import_report(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("导入与替换明细")
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(readOnly=True)
        text.setPlainText("\n\n".join(self.import_details))
        layout.addWidget(text, 1)
        close = QPushButton("关闭")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.resize(570, 320)
        dialog.exec()

    def attach_images(self):
        files, _ = QFileDialog.getOpenFileNames(self, "添加提问图片", "", "图片 (*.png *.jpg *.jpeg *.webp *.bmp)")
        if files:
            self.add_image_paths(files)

    def reset_images(self):
        self.images.clear()
        self.image_hint.clear()
        self.refresh_thumbnails()
        self.update_controls()

    def refresh_thumbnails(self):
        while self.thumbnails.count():
            widget = self.thumbnails.takeAt(0).widget()
            widget.deleteLater()
        for index, path in enumerate(self.images[:4], 1):
            button = QToolButton()
            button.setIcon(QIcon(QPixmap(path)))
            button.setIconSize(QSize(34, 34))
            button.setFixedSize(40, 40)
            button.setToolTip(f"查看上传图片 {index}")
            button.clicked.connect(lambda checked=False, image=path: self.preview_attachment(image))
            self.thumbnails.addWidget(button)

    def preview_attachment(self, path):
        self.show_original.setChecked(True)
        self.viewer.show_source(Source("上传图片", 1, "", 0, 0, "", image_path=path))

    def configure_web_search(self):
        from ..services.web_search import validate_settings

        dialog = QDialog(self)
        dialog.setWindowTitle("联网搜索设置")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("SearXNG 搜索接口（须启用 JSON）"))
        endpoint = QLineEdit(self.web_options[0])
        endpoint.setPlaceholderText("https://搜索服务域名/search")
        layout.addWidget(endpoint)
        layout.addWidget(QLabel("允许访问的完整域名（以空格分隔，子域名请单独填写）"))
        hosts = QLineEdit(" ".join(self.web_options[1]))
        hosts.setPlaceholderText("www.example.org policy.example.org")
        layout.addWidget(hosts)
        error = QLabel()
        layout.addWidget(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)

        def save():
            try:
                self.web_options = validate_settings(endpoint.text(), hosts.text())
            except ValueError as exc:
                error.setText(str(exc))
                return
            self.web_preferences.setValue("endpoint", self.web_options[0])
            self.web_preferences.setValue("hosts", " ".join(self.web_options[1]))
            dialog.accept()

        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def ask(self):
        query = self.question.toPlainText().strip()
        short_answer = self.answer_model.currentIndex() == 1
        if short_answer and self.images:
            self.status.setText("V2 简短回答仅用于文字资料，请切回当前模型处理图片")
            return
        agent = self.tool_agent.isChecked() and not short_answer
        if (not query or not (agent or self.documents.count() or self.images or self.web_search.isChecked())
                or self.runner.thread is not None or self.closing):
            return
        if self.other_busy():
            self.status.setText("请等待其他知识库任务结束")
            return
        if agent and self.images:
            # 附带图片时自动切换为多模态视觉问答，不阻断用户操作
            agent = False
        web = None
        if self.web_search.isChecked():
            if self.images:
                web = None
            else:
                if not self.web_options[0] and not self.configure_web_search():
                    return
                web = self.web_options
        deep = self.mode.currentIndex() == 1
        verify = self.verify_citations.isChecked()
        scope = self.scope
        self.sources.clear()
        self.running_sources.clear()
        self.blocked_claims.clear()
        self.references.clear()
        self.reference_hint.setText("正在查找支持回答的原文。")
        self.viewer.clear_source()
        self.trace.reset_trace()
        self.trace.setVisible(not agent)
        self.attempts.clear()
        if agent:
            self.trace_button.setChecked(True)
        self.trace_button.setToolTip("")
        self.pending.clear()
        self.body.setCurrentWidget(self.answer)
        self.start_transcript(query)
        self.status.setText("正在规划工具调用" if agent else "正在检索")
        self.running_question = query
        self.draft = ""
        session = self.sessions.currentData()
        images = tuple(self.images)
        self.start(lambda request_id, cancelled: self._answer_events(
            short_answer, session, request_id, query, cancelled,
            deep=deep, scope=scope, verify=verify, images=images, web=web, agent=agent,
        ), session=session)
        self.question.clear()
        self.reset_images()
        self.question.setFocus()

    def _answer_events(self, short_answer, session, request_id, query, cancelled, **options):
        if not short_answer:
            yield from self.service.session_events(session, request_id, query, cancelled, **options)
            return
        from ..core.vision_backend import VisionBackend
        from ..core.context_builder import SYSTEM
        root = Path(__file__).resolve().parents[2]
        adapter = root / "training-runs/text-v2/v2-f16.gguf"
        vision = root.parent / "zhiyuan-lab/models/vision"
        if not adapter.is_file():
            yield {"request_id": request_id, "type": "error", "text": "V2 适配器不存在，请检查 training-runs/text-v2"}
            return
        # Release resident local servers before loading the short-answer model.
        for backend in (self.service.backend, self.service.pretrain_backend):
            if isinstance(backend, VisionBackend):
                backend.close()
        backend = VisionBackend(
            vision / "Qwen3VL-8B-Instruct-Q4_K_M.gguf",
            vision / "mmproj-Qwen3VL-8B-Instruct-F16.gguf",
            vision / "llama-server.exe", lora_path=adapter,
            context=8192, gpu_layers=0, cache_ram_mib=0,
        )
        options.update(backend_override=backend, agent=False,
                       system_prompt=SYSTEM + "直接给出简短答案，通常一至三句话；保留必要条件与来源编号，不使用无关标题。")
        try:
            yield from self.service.session_events(session, request_id, query, cancelled, **options)
        finally:
            backend.close()

    def load_sessions(self, selected=None):
        selected = selected or self.sessions.currentData()
        self.sessions.blockSignals(True)
        self.sessions.clear()
        for row in self.workspace.sessions():
            self.sessions.addItem(row["title"], row["id"])
        index = self.sessions.findData(selected)
        if index >= 0:
            self.sessions.setCurrentIndex(index)
        self.sessions.blockSignals(False)

    def create_session(self):
        self.load_sessions(self.workspace.create_session())
        self.switch_session()

    def switch_session(self):
        session = self.sessions.currentData()
        if self.input_session != session:
            if self.input_session is not None:
                self.session_drafts[self.input_session] = self.question.toPlainText(), tuple(self.images)
            self.input_session = session
            draft, images = self.session_drafts.get(session, ("", ()))
            self.images = list(images)
            self.image_hint.setText(f"已添加 {len(images)} 张图片" if images else "")
            self.refresh_thumbnails()
            self.question.setPlainText(draft)
        self.reload_turns()
        self.pending.clear()
        self.blocked_claims.clear()
        self.trace.reset_trace()
        self.attempts.clear()
        self.viewer.clear_source()
        self.references.clear()
        self.sources.clear()
        if self.runner.thread is not None and self.response_session == self.sessions.currentData():
            self.body.setCurrentWidget(self.answer)
            self.start_transcript(self.running_question, self.draft)
            if self.running_sources:
                self.show_sources(self.running_sources)
            self.status.setText("正在生成")
            return
        self.show_turn()

    def reload_turns(self):
        session = self.sessions.currentData()
        self.session_turns = self.workspace.turns(session)
        self.turn_list.blockSignals(True)
        self.turn_list.clear()
        for turn in reversed(self.session_turns):
            self.turn_list.addItem(turn["question"][:70], turn)
        if self.turn_list.count() == 0:
            self.turn_list.addItem("暂无问答记录")
        self.turn_list.blockSignals(False)

    def show_turn(self):
        if not self.workspace:
            return
        if self.runner.thread is not None and self.response_session == self.sessions.currentData():
            return
        turn = self.turn_list.currentData()
        self.trace.reset_trace()
        self.attempts.clear()
        self.references.clear()
        self.sources.clear()
        self.blocked_claims.clear()
        self.viewer.clear_source()
        if turn:
            tool_trace = turn.get("tool_trace", ())
            self.trace.setVisible(not tool_trace)
            for step in tool_trace:
                self.show_tool_step(step)
            self.body.setCurrentWidget(self.answer)
            self.displayed_question = turn["question"]
            self.render_answer(turn["answer"], turn["status"], {
                int(number): Source(**source) for number, source in turn["citations"].items()
            }, {
                int(number): Source(**source) for number, source in turn.get("provided_sources", {}).items()
            }, blocked_claims=turn.get("blocked_claims", ()), before=turn["id"])
            self.answer.verticalScrollBar().setValue(self.answer.verticalScrollBar().maximum())
        else:
            self.reference_hint.setText("回答中的引用将显示在这里。")
            self.displayed_question = self.displayed_answer = ""
            self.answer.clear()
            self.body.setCurrentIndex(0)
            self.status.setText("可提问" if self.documents.count() else "等待导入")
        self.update_controls()

    def set_scope(self, scope):
        self.scope = scope
        self.scope_button.setVisible(scope is not None)
        if scope is not None:
            doc, heading, term = scope
            record = self.service.store.documents.get(doc)
            title = record.title if record else Path(doc).name
            label = term or (" / ".join(heading) if heading else title)
            self.scope_button.setText(f"{label[:14]} ×")
            self.scope_button.setToolTip(f"清除筛选：{label}")

    def stop_task(self):
        self.runner.stop()
        self.stop.setEnabled(False)
        self.status.setText("正在停止，等待当前步骤结束")

    def on_idle(self):
        self.stop.setEnabled(False)
        if not self.pending and self.timer.isActive():
            self.timer.stop()
        self.update_controls()

    def rename_current_session(self):
        session_id = self.sessions.currentData()
        if not self.workspace or not session_id:
            return
        title, ok = QInputDialog.getText(self, "重命名会话", "新会话名称：", text=self.sessions.currentText())
        if ok and title.strip():
            try:
                self.workspace.rename_session(session_id, title.strip())
                self.load_sessions(session_id)
                self.status.setText("会话名称已更新")
            except Exception as exc:
                QMessageBox.warning(self, "重命名失败", str(exc))

    def export_full_session(self):
        session_id = self.sessions.currentData()
        if not self.workspace or not session_id:
            return
        turns = self.workspace.turns(session_id)
        if not turns:
            self.status.setText("当前会话暂无可导出的问答记录")
            return
        title = self.sessions.currentText() or "知源会话"
        path, _ = QFileDialog.getSaveFileName(self, "导出整段会话", f"{title}.md", "Markdown (*.md)")
        if not path:
            return
        lines = [f"# 会话记录 · {title}", ""]
        for idx, turn in enumerate(turns, 1):
            lines.append(f"## 第 {idx} 轮 · {turn['question']}")
            lines.append("")
            lines.append(turn["answer"] or "（无正文）")
            lines.append("")
            cits = turn.get("citations") or {}
            if cits:
                lines.append("**引用出处：**")
                for num, src in cits.items():
                    snippet = src.get("text", "")[src.get("start", 0):src.get("end", 0)].strip().replace("\n", " ")[:180]
                    lines.append(f"- [{num}] 《{src.get('title', '')}》：{snippet}")
                lines.append("")
        try:
            Path(path).write_text("\n".join(lines), encoding="utf-8")
            self.status.setText(f"已导出整段会话（共 {len(turns)} 轮）")
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def pin_answer_to_memory(self):
        if not self.workspace or not self.displayed_answer.strip():
            return
        from ..services.workspace_memory import WorkspaceMemoryStore

        default_title = " ".join((self.displayed_question or "问答沉淀").split())[:50]
        title, ok = QInputDialog.getText(self, "沉淀为工作区记忆", "记忆标题：", text=default_title)
        if not ok or not title.strip():
            return
        turn = self.turn_list.currentData()
        content = f"问题：{self.displayed_question}\n\n结论：{self.displayed_answer}"
        try:
            store = WorkspaceMemoryStore(self.workspace)
            store.add(
                title.strip(),
                content,
                kind="qa_pin",
                source_turn_id=turn["id"] if isinstance(turn, dict) else "",
                pinned=True,
            )
            self.memory_saved.emit()
            self.status.setText("已沉淀为置顶工作区记忆（自动注入本工作区上下文）")
        except Exception as exc:
            QMessageBox.warning(self, "沉淀失败", str(exc))

    def save_answer(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出回答", "知源回答.txt", "文本 (*.txt)")
        if path:
            try:
                Path(path).write_text(self.displayed_question + "\n\n" + self.displayed_answer, encoding="utf-8")
                self.status.setText("回答已导出")
            except OSError as exc:
                QMessageBox.warning(self, "导出失败", str(exc))

    def give_feedback(self):
        turn = self.turn_list.currentData()
        if not self.workspace or not turn:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("回答反馈")
        dialog.resize(460, 320)
        layout = QVBoxLayout(dialog)
        rating = QComboBox()
        rating.addItems(["有帮助", "信息不准确", "引用有问题", "图片理解有误", "缺少信息"])
        comment = QPlainTextEdit(placeholderText="补充具体问题或正确答案，便于后续复核")
        layout.addWidget(rating)
        layout.addWidget(comment, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            from ..services.document_tools import DocumentTools

            try:
                DocumentTools(self.service).feedback(turn["id"], rating.currentText(), comment.toPlainText())
                self.status.setText("反馈已保存")
            except Exception as exc:
                QMessageBox.warning(self, "反馈未保存", str(exc))

    def update_controls(self):
        count = self.documents.count()
        idle = self.runner.thread is None and not self.closing
        self.document_count.setText(f"{count} 份文档")
        self.show_library.setText(f"知识库 · {count}")
        self.welcome_hint.setText(
            "检索你的资料，按引用回到原文。"
            if count else "导入文档，或上传图片开始提问。"
        )
        can_ask = bool(count or self.images or self.web_search.isChecked() or self.tool_agent.isChecked())
        self.question.setEnabled(not self.closing)
        self.send.setEnabled(bool(can_ask and idle and self.question.toPlainText().strip()))
        self.activity.setVisible(not idle and motion_enabled())
        self.tool_agent.setEnabled(idle)
        self.web_search.setEnabled(idle)
        self.web_settings.setEnabled(idle)
        self.attach.setEnabled(idle)
        self.clear_images.setEnabled(idle and bool(self.images))
        self.clear_images.setVisible(bool(self.images))
        self.stop.setVisible(not idle)
        has_answer = idle and self.body.currentWidget() is self.answer and bool(self.displayed_answer.strip())
        self.copy_answer.setVisible(has_answer)
        self.export_answer.setVisible(has_answer)
        self.pin_memory_button.setVisible(has_answer and bool(self.workspace))
        self.feedback_button.setVisible(has_answer and bool(self.workspace))
        self.import_button.setEnabled(idle)
        self.demo_button.setEnabled(idle and not any(
            self.documents.item(i).toolTip() == str(DEMO_PATH.resolve())
            for i in range(count)
        ))
        selected = idle and self.documents.currentItem() is not None
        self.replace_button.setEnabled(selected)
        record = self.service.store.documents.get(self.selected_document()) if selected else None
        self.rebuild_button.setEnabled(record is not None and record.fmt == "pdf")
        self.remove_button.setEnabled(selected)

    def flush(self):
        if not self.pending:
            return
        self.pending.clear()
        scroll = self.answer.verticalScrollBar()
        position = scroll.value()
        follow = position >= scroll.maximum() - 24
        visible_draft = final_answer(self.draft)
        if not visible_draft and "<think>" in self.draft:
            body_html = "<p style='color:#7d7494; font-size:13px;'>正在整理文档脉络与回答结构…</p>"
        else:
            body_html = markdown_to_html(
                visible_draft,
                dark=self._dark_theme,
                linkable=self.running_sources,
                citation_prefix="cite:",
            )
        self.answer.setHtml(self._stream_prefix_html + body_html)
        scroll.setValue(scroll.maximum() if follow else position)

    def update_jump_latest(self, *_args):
        scroll = self.answer.verticalScrollBar()
        visible = self.body.currentWidget() is self.answer and scroll.maximum() - scroll.value() > 72
        self.jump_latest.setVisible(visible)

    def scroll_to_latest(self):
        scroll = self.answer.verticalScrollBar()
        scroll.setValue(scroll.maximum())

    def show_tool_step(self, event):
        tool = f" · {event['tool']}" if event["tool"] else ""
        step = f"第 {event['step']} 步" if event["step"] else "Agent"
        self.attempts.addItem(f"{step}{tool} · {event['text']}")
        self.attempts.scrollToBottom()

    def on_event(self, event):
        if event["request_id"] != self.request_id:
            return
        kind = event["type"]
        if kind == "delta":
            self.draft += event["text"]
        elif kind == "sources":
            self.running_sources.update(event["sources"])
        if self.response_session:
            visible = self.response_session == self.sessions.currentData()
            if kind in {"done", "error"}:
                self.load_sessions()
                if visible:
                    self.reload_turns()
            if not visible:
                return
        if kind == "delta":
            self.pending.append(event["text"])
        elif kind == "progress":
            self.status.setText(event["text"])
            if event.get("web"):
                self.attempts.addItem(event["text"])
        elif kind == "sources":
            self.show_sources(self.running_sources)
        elif kind == "stage":
            self.trace.update_stage(event)
        elif kind == "tool":
            self.show_tool_step(event)
            if not self.trace_button.isChecked():
                self.trace_button.setChecked(True)
            if event["status"] in {"running", "complete", "fallback"}:
                self.status.setText(f"Agent · {event['text']}")
        elif kind == "verification" and self.runner.cancelled and not self.runner.cancelled.is_set():
            self.status.setText(f'正在核验引用 · 第 {event["attempt"] + 1} 次')
            result = "证据支持" if event["status"] == "supported" else event.get("reason", "证据不足")
            self.attempts.addItem(f'第 {event["attempt"] + 1} 次核验 · {result}')
        elif kind == "supplement":
            if event["status"] == "searching":
                self.attempts.addItem(f'补查 · {event["query"][:42]}')
                self.status.setText("正在补查证据")
            else:
                self.attempts.addItem(f'补查结束 · 新增 {len(event["evidence_ids"])} 条候选证据')
        elif kind == "budget":
            self.trace_button.setToolTip(f'上下文 Token {event["tokens"]} / {event["limit"]}')
        elif kind == "imported":
            self.show_document(event["doc_id"])
            if event["status"] == "replaced":
                if self.scope and self.scope[0] == event["doc_id"]:
                    self.set_scope(None)
                self.viewer.clear_source()
            if event.get("demo"):
                self.question.setPlainText(DEMO_QUESTION)
                self.question.setFocus()
        elif kind == "import_done":
            self.status.setText(event["text"])
            self.import_details = event["details"]
            self.import_report.setVisible(bool(self.import_details))
        elif kind == "removed":
            self.refresh_documents()
            self.status.setText("文档已移出知识库" if event["removed"] else "文档已不在知识库中")
        elif kind == "error":
            self.flush()
            self.status.setText("任务失败")
            self.status.setToolTip(event["text"])
            self.displayed_answer = event["text"]
            self.answer.append(escape(event["text"]))
            self.body.setCurrentWidget(self.answer)
            self.reference_hint.setText("本次任务没有确认的引用。")
        elif kind == "done":
            self.flush()
            self.render_answer(event["text"], event["status"], event.get("citations", {}),
                               event.get("provided_sources", self.running_sources),
                               blocked_claims=event.get("blocked_claims", ()), before=event["request_id"])

    def show_sources(self, sources, citations=None, *, unverified=False):
        self.sources = dict(sources)
        self.confirmed_sources = set(citations or {})
        self.sources.update(citations or {})
        self.references.clear()
        if unverified:
            hint = "本次提供给模型的资料 · 回答未经核验"
        elif citations is None:
            hint = "本次提供给模型的资料"
        elif sources:
            hint = "本次提供给模型的资料 · 已标记最终引用" if citations else "本次提供给模型的资料 · 无确认引用"
        else:
            hint = "点击引用跳到原文。" if citations else "本次回答没有确认的引用。"
        self.reference_hint.setText(hint)
        for number, source in sorted(self.sources.items()):
            label = f"资料 {number}（已引用）" if number in self.confirmed_sources else f"资料 {number}"
            page = f"第 {source.page} 页" if source.page else ""
            details = [label, page, source.section, source.row_label, source.title, source.web_url]
            self.references.addItem(" · ".join(part for part in details if part))
            item = self.references.item(self.references.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, number)
            item.setToolTip(item.text())
        self.references.setFixedHeight(min(125, max(45, 12 + 40 * self.references.count())))

    def set_dark_theme(self, dark: bool):
        self._dark_theme = bool(dark)
        if self._last_render_args is not None and self.body.currentWidget() is self.answer:
            text, status, citations, provided_sources, blocked_claims, before = self._last_render_args
            self.render_answer(
                text, status, citations, provided_sources,
                blocked_claims=blocked_claims, before=before,
            )

    @staticmethod
    def markdown_document(text, *, dark=False, linkable=None, citation_prefix="cite:",
                          unverified=False, blocked_count=0, review_link="qa-review:blocked"):
        document = QTextDocument()
        document.setDefaultStyleSheet(ANSWER_STYLE)
        document.setHtml(markdown_to_html(
            text,
            dark=dark,
            linkable=linkable,
            citation_prefix=citation_prefix,
            unverified=unverified,
            blocked_count=blocked_count,
            review_link=review_link,
        ))
        return document

    def _transcript_prefix_html(self, question, *, before=None, badge=""):
        self.history_sources.clear()
        self.history_claims.clear()
        parts = []
        history = self.session_turns
        if before is not None:
            end = next((index for index, turn in enumerate(history) if turn["id"] == before), len(history))
            history = history[:end]
        if len(history) > VISIBLE_HISTORY:
            parts.append(
                "<p style='color:#7d7494; font-size:12px; text-align:center; margin:4px 0 10px 0;'>"
                "已显示最近的对话，可从「历史记录」定位更早的问答。</p>"
            )
        for index, turn in enumerate(history[-VISIBLE_HISTORY:]):
            unverified = turn["status"] == "unverified"
            linked = turn["provided_sources"] if unverified else turn["citations"]
            numbered = {int(number): Source(**source) for number, source in linked.items()}
            self.history_sources[index] = numbered
            self.history_claims[index] = turn["blocked_claims"]
            parts.append(render_turn_header_html(turn["question"], dark=self._dark_theme))
            body_text = strip_block_notice(turn["answer"])
            if turn["blocked_claims"] and turn["status"] == "no_evidence":
                body_text = ""
            parts.append(markdown_to_html(
                body_text,
                dark=self._dark_theme,
                linkable=numbered,
                citation_prefix=f"cite-history:{index}/",
                unverified=unverified,
                blocked_count=len(turn["blocked_claims"]),
                review_link=f"qa-history-review:{index}",
            ))
        parts.append(render_turn_header_html(question, badge=badge, dark=self._dark_theme))
        return "".join(parts)

    def start_transcript(self, question, draft="", *, before=None):
        self.displayed_question = question
        self.displayed_answer = ""
        self.displayed_markdown = ""
        prefix = self._transcript_prefix_html(question, before=before)
        self._stream_prefix_html = prefix
        if draft:
            prefix += markdown_to_html(final_answer(draft), dark=self._dark_theme, linkable=self.running_sources)
        self.answer.setHtml(prefix)
        cursor = QTextCursor(self.answer.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.answer.verticalScrollBar().setValue(self.answer.verticalScrollBar().maximum())
        return cursor

    def answer_markdown(self, text, status, linkable, blocked, *, citation_prefix="cite:", review_link="qa-review:blocked"):
        text = strip_block_notice(text)
        if blocked and status == "no_evidence":
            text = ""
        markdown = CITATION.sub(lambda match: self.citation_link(match, linkable, citation_prefix), text)
        if blocked:
            markdown += f"\n\n[查看被拦截内容（{len(blocked)} 条）]({review_link})"
        if status == "unverified":
            markdown = "**模型回答未经引用核验**\n\n" + markdown
        return markdown

    def render_answer(self, text, status, citations, provided_sources=None, *, blocked_claims=(), before=None):
        scroll = self.answer.verticalScrollBar()
        position = scroll.value()
        follow = position >= scroll.maximum() - 12
        self.pending.clear()
        self.blocked_claims = list(blocked_claims)
        self._last_render_args = (text, status, dict(citations or {}), dict(provided_sources or {}), list(blocked_claims), before)
        unverified = status == "unverified"
        self.show_sources(provided_sources or {}, citations, unverified=unverified)
        linkable = self.sources if unverified else self.confirmed_sources
        clean_text = strip_block_notice(text)
        if self.blocked_claims and status == "no_evidence":
            clean_text = ""
        badge = {
            "ok": "已核验引用",
            "excerpt": "原文摘录",
            "unverified": "未核验",
        }.get(status, "")
        prefix = self._transcript_prefix_html(self.displayed_question, before=before, badge=badge)
        answer_html = markdown_to_html(
            clean_text,
            dark=self._dark_theme,
            linkable=linkable,
            citation_prefix="cite:",
            unverified=unverified,
            blocked_count=len(self.blocked_claims),
            review_link="qa-review:blocked",
        )
        self.answer.setHtml(prefix + answer_html)
        self.displayed_markdown = clean_text
        temp_doc = QTextDocument()
        temp_doc.setHtml(answer_html)
        self.displayed_answer = temp_doc.toPlainText()
        scroll.setValue(scroll.maximum() if follow else position)
        self.status.setText({
            "ok": "已完成", "excerpt": "原文摘录", "no_evidence": "依据不足",
            "unverified": "已完成 · 未核验", "no_answer": "模型未生成回答",
            "cancelled": "已取消", "failed": "任务失败",
        }.get(status, "已结束"))

    def refresh_documents(self):
        self.documents.clear()
        self.viewer.clear_source()
        for doc_id in self.service.store.documents:
            self.show_document(doc_id)
        if self.scope and self.scope[0] not in self.service.store.documents:
            self.set_scope(None)
        self.update_controls()

    def show_document(self, doc_id):
        record = self.service.store.documents.get(doc_id)
        if record is None:
            return
        item = next((self.documents.item(i) for i in range(self.documents.count())
                     if self.documents.item(i).data(Qt.ItemDataRole.UserRole) == doc_id), None)
        if item is None:
            self.documents.addItem(record.title)
            item = self.documents.item(self.documents.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, doc_id)
        item.setText(record.title)
        item.setToolTip(record.path)
        self.update_controls()
        if self.status.text() == "等待导入":
            self.status.setText("可提问")

    def preview_document(self, item):
        doc_id = item.data(Qt.ItemDataRole.UserRole)
        if doc_id in self.service.store.documents:
            self.show_original.setChecked(True)
            self.viewer.show_source(self.service.document_preview(doc_id))

    def citation_link(self, match, linkable, prefix="cite:"):
        number = int(match.group(1))
        return f"[\\[{number}\\]]({prefix}{number})" if number in linkable else match.group()

    def open_link(self, url):
        number = url.path()
        if url.scheme() == "cite" and number.isdigit() and int(number) in self.sources:
            self.show_original.setChecked(True)
            self.viewer.show_source(self.sources[int(number)])
        elif url.scheme() == "cite-history":
            turn, _, cite = number.partition("/")
            if turn.isdigit() and cite.isdigit():
                source = self.history_sources.get(int(turn), {}).get(int(cite))
                if source:
                    self.show_original.setChecked(True)
                    self.viewer.show_source(source)
        elif url.scheme() == "qa-review" and number == "blocked" and self.blocked_claims:
            self.show_blocked_claims(self.blocked_claims)
        elif url.scheme() == "qa-history-review" and number.isdigit():
            claims = self.history_claims.get(int(number))
            if claims:
                self.show_blocked_claims(claims)

    def show_blocked_claims(self, claims):
        dialog = QDialog(self)
        dialog.setWindowTitle("被引用核验拦截的内容")
        layout = QVBoxLayout(dialog)
        details = QPlainTextEdit(readOnly=True)
        details.setPlainText("\n\n".join(
            f"{i}. {claim['text']}\n拦截原因：{claim['reason']}"
            for i, claim in enumerate(claims, 1)
        ))
        layout.addWidget(details)
        close = QPushButton("关闭")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.resize(640, 360)
        dialog.exec()

    def open_item(self, item):
        self.show_original.setChecked(True)
        self.viewer.show_source(self.sources[item.data(Qt.ItemDataRole.UserRole)])
