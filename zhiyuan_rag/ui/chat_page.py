"""知识库、对话与原文三栏。"""

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QSize
from PySide6.QtGui import QIcon, QPixmap, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox,
    QPlainTextEdit, QPushButton, QToolButton,
    QSplitter, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from ..core.verifier import CITATION
from ..infra.resource import resource_path
from ..services.qa_service import Source, strip_block_notice
from .doc_viewer import DocViewer
from .trace_panel import TracePanel
from .workers import TaskRunner

DEMO_PATH = resource_path("ui", "demo_notice.md")
DEMO_QUESTION = "报名截止日期是哪天？"
DOCUMENT_FILTER = "文档与图片 (*.pdf *.docx *.md *.markdown *.txt *.png *.jpg *.jpeg *.webp *.bmp)"


def panel_layout(panel):
    panel.setObjectName("panel")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(18, 20, 18, 18)
    layout.setSpacing(12)
    return layout


class ChatPage(QWidget):
    def __init__(self, service):
        super().__init__()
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
        self.import_details = []
        self.images = []
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self.flush)
        self.timer.start()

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
        self.answer.document().setDefaultStyleSheet(
            "p { line-height: 155%; margin-bottom: 14px; }"
            "a { color: #37704a; text-decoration: none; }"
            "h1, h2, h3 { color: #244b32; }"
        )
        self.answer.anchorClicked.connect(self.open_link)
        self.question = QLineEdit(placeholderText="输入关于文档的问题")
        self.question.setAccessibleName("问题")
        self.question.returnPressed.connect(self.ask)
        self.question.textChanged.connect(self.update_controls)
        self.send = QPushButton("发送")
        self.send.setObjectName("primary")
        self.send.clicked.connect(self.ask)
        self.stop = QPushButton("停止")
        self.stop.clicked.connect(self.stop_task)
        self.stop.setEnabled(False)
        self.mode = QComboBox()
        self.mode.addItems(["快速问答", "深度问答"])
        self.mode.setAccessibleName("检索模式")
        self.verify_citations = QCheckBox("引用核验")
        self.verify_citations.setChecked(True)
        self.verify_citations.setToolTip("取消勾选后直接显示模型回答，深度问答仍会重排检索结果。")
        self.status = QLabel("等待导入", objectName="muted")
        self.status.setWordWrap(True)
        self.trace_button = QPushButton("检索过程", checkable=True)
        self.scope_button = QPushButton()
        self.scope_button.hide()
        self.scope_button.clicked.connect(lambda: self.set_scope(None))
        self.trace = TracePanel()
        self.attempts = QListWidget()
        self.attempts.setAccessibleName("引用核验与补查记录")
        self.attempts.setMaximumHeight(90)
        process = QWidget()
        process_layout = QVBoxLayout(process)
        process_layout.setContentsMargins(0, 0, 0, 0)
        process_layout.addWidget(self.trace)
        process_layout.addWidget(self.attempts)
        process.hide()
        self.trace_button.toggled.connect(process.setVisible)
        center = QWidget()
        centered = QHBoxLayout(center)
        centered.setContentsMargins(0, 0, 0, 0)
        centered.addStretch()
        conversation = QWidget(objectName="conversation")
        conversation.setMaximumWidth(940)
        center_layout = QVBoxLayout(conversation)
        center_layout.setContentsMargins(24, 8, 24, 12)
        center_layout.setSpacing(16)
        centered.addWidget(conversation, 1)
        centered.addStretch()
        controls = QHBoxLayout()
        controls.setSpacing(10)
        self.show_original = QPushButton("查看原文", checkable=True)
        self.show_original.toggled.connect(lambda visible: self.source_panel.setVisible(visible))
        for widget in (self.mode, self.verify_citations, self.trace_button):
            controls.addWidget(widget)
        controls.addStretch()
        self.sessions = QComboBox()
        self.sessions.setAccessibleName("问答会话")
        self.sessions.currentIndexChanged.connect(self.switch_session)
        self.new_session = QPushButton("新建会话")
        self.new_session.setObjectName("quiet")
        self.new_session.clicked.connect(self.create_session)
        self.turn_list = QComboBox()
        self.turn_list.setAccessibleName("会话问答记录")
        self.turn_list.currentIndexChanged.connect(self.show_turn)
        self.turn_list.hide()
        self.show_library = QPushButton("知识库", checkable=True)
        self.show_library.toggled.connect(left.setVisible)
        self.history_button = QPushButton("历史记录", checkable=True)
        self.history_button.toggled.connect(self.turn_list.setVisible)
        for button in (self.show_library, self.history_button, self.show_original):
            button.setObjectName("quiet")
        if self.workspace:
            history_controls = QHBoxLayout()
            history_controls.addWidget(self.show_library)
            self.sessions.setMaximumWidth(260)
            history_controls.addWidget(self.sessions, 1)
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
        self.question_title = QLabel(objectName="questionTitle")
        self.question_title.setTextFormat(Qt.TextFormat.PlainText)
        self.question_title.setWordWrap(True)
        self.question_title.hide()
        self.question_title.setMaximumWidth(680)
        question_row = QHBoxLayout()
        question_row.addStretch()
        question_row.addWidget(self.question_title)
        center_layout.addLayout(question_row)
        self.body = QStackedWidget()
        welcome = QWidget()
        welcome_layout = QVBoxLayout(welcome)
        welcome_layout.setContentsMargins(0, 20, 0, 40)
        welcome_layout.addStretch(1)
        title = QLabel("查询文档与图片", objectName="welcomeTitle")
        title.setWordWrap(True)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.welcome_hint = QLabel(objectName="muted")
        self.welcome_hint.setWordWrap(True)
        self.welcome_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        welcome_layout.addWidget(title)
        welcome_layout.addWidget(self.welcome_hint)
        welcome_layout.addSpacing(28)
        welcome_actions = QHBoxLayout()
        welcome_actions.setSpacing(14)
        welcome_actions.addStretch()
        import_documents = QPushButton("导入资料\n建立可检索的知识库", objectName="welcomeAction")
        import_documents.setMinimumSize(210, 90)
        import_documents.clicked.connect(self.import_files)
        read_image = QPushButton("图片提问\n读取截图、表格与图表", objectName="welcomeAction")
        read_image.setMinimumSize(210, 90)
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
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.scope_button)
        self.copy_answer = QPushButton("复制", objectName="quiet")
        self.copy_answer.clicked.connect(lambda: QApplication.clipboard().setText(self.answer.toPlainText()))
        self.export_answer = QPushButton("导出", objectName="quiet")
        self.export_answer.clicked.connect(self.save_answer)
        self.feedback_button = QPushButton("反馈", objectName="quiet")
        self.feedback_button.clicked.connect(self.give_feedback)
        for button in (self.copy_answer, self.export_answer, self.feedback_button):
            button.hide()
            status_row.addWidget(button)
        center_layout.addLayout(status_row)
        compose = QHBoxLayout()
        self.attach = QPushButton("添加图片")
        self.attach.setObjectName("quiet")
        self.attach.clicked.connect(self.attach_images)
        self.clear_images = QPushButton("清除图片")
        self.clear_images.setObjectName("quiet")
        self.clear_images.clicked.connect(self.reset_images)
        self.image_hint = QLabel()
        attachments = QHBoxLayout()
        attachments.addWidget(self.attach)
        attachments.addWidget(self.clear_images)
        attachments.addWidget(self.image_hint)
        self.thumbnails = QHBoxLayout()
        attachments.addLayout(self.thumbnails)
        attachments.addStretch()
        attachments.addWidget(self.stop)
        attachments.addWidget(self.send)
        composer = QWidget(objectName="composer")
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(18, 10, 14, 12)
        composer_layout.setSpacing(8)
        compose.addWidget(self.question, 1)
        composer_layout.addLayout(compose)
        composer_layout.addLayout(attachments)
        center_layout.addWidget(composer)
        center_layout.addLayout(controls)
        self.question.setObjectName("questionInput")
        self.question.setMinimumHeight(56)
        self.question.setPlaceholderText("输入问题，或添加图片后提问…")

        self.references = QListWidget()
        self.references.setObjectName("referenceList")
        self.references.setAccessibleName("回答引用")
        self.references.setMaximumHeight(125)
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

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)
        for widget in (left, center, right):
            splitter.addWidget(widget)
        left.hide()
        right.hide()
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

    def start(self, job, *, session=None):
        self.send.setEnabled(False)
        self.import_button.setEnabled(False)
        self.demo_button.setEnabled(False)
        self.stop.setEnabled(True)
        self.response_session = session
        self.request_id = self.runner.start(job)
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
            from ..services.visual_documents import store_attachment

            try:
                root = self.workspace.path.parent if self.workspace else Path.cwd() / "data"
                self.images.extend(str(store_attachment(path, root / "attachments")) for path in files)
                self.images = list(dict.fromkeys(self.images))
                self.image_hint.setText(f"已添加 {len(self.images)} 张图片")
                self.refresh_thumbnails()
                self.update_controls()
            except Exception as exc:
                QMessageBox.warning(self, "图片读取失败", str(exc))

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

    def ask(self):
        query = self.question.text().strip()
        if not query or not (self.documents.count() or self.images) or self.runner.thread is not None or self.closing:
            return
        if self.other_busy():
            self.status.setText("请等待其他知识库任务结束")
            return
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
        self.attempts.clear()
        self.trace_button.setToolTip("")
        self.pending.clear()
        self.answer.clear()
        self.question_title.setText(query)
        self.question_title.show()
        self.body.setCurrentWidget(self.answer)
        self.status.setText("正在检索")
        self.running_question = query
        self.draft = ""
        session = self.sessions.currentData()
        images = tuple(self.images)
        self.start(lambda request_id, cancelled: self.service.session_events(
            session, request_id, query, cancelled, deep=deep, scope=scope, verify=verify, images=images,
        ), session=session)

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
        self.reset_images()
        self.reload_turns()
        self.pending.clear()
        self.blocked_claims.clear()
        self.trace.reset_trace()
        self.attempts.clear()
        self.viewer.clear_source()
        self.references.clear()
        self.sources.clear()
        self.question.clear()
        if self.runner.thread is not None and self.response_session == self.sessions.currentData():
            self.question_title.setText(self.running_question)
            self.question_title.show()
            self.body.setCurrentWidget(self.answer)
            self.answer.setPlainText(self.draft)
            if self.running_sources:
                self.show_sources(self.running_sources)
            self.status.setText("正在生成")
            return
        self.show_turn()

    def reload_turns(self):
        session = self.sessions.currentData()
        self.turn_list.blockSignals(True)
        self.turn_list.clear()
        for turn in reversed(self.workspace.turns(session)):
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
        self.references.clear()
        self.sources.clear()
        self.blocked_claims.clear()
        self.viewer.clear_source()
        if turn:
            self.question_title.setText(turn["question"])
            self.question_title.show()
            self.body.setCurrentWidget(self.answer)
            self.render_answer(turn["answer"], turn["status"], {
                int(number): Source(**source) for number, source in turn["citations"].items()
            }, {
                int(number): Source(**source) for number, source in turn.get("provided_sources", {}).items()
            }, blocked_claims=turn.get("blocked_claims", ()))
        else:
            self.reference_hint.setText("回答中的引用将显示在这里。")
            self.question_title.hide()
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
        self.update_controls()

    def save_answer(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出回答", "知源回答.txt", "文本 (*.txt)")
        if path:
            try:
                Path(path).write_text(self.question_title.text() + "\n\n" + self.answer.toPlainText(), encoding="utf-8")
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
            "在下方输入问题，回答会附上可定位的原文引用。"
            if count else "导入文档建立知识库，或添加图片直接提问。"
        )
        self.question.setEnabled(bool(count or self.images))
        self.send.setEnabled(bool((count or self.images) and idle and self.question.text().strip()))
        self.attach.setEnabled(idle)
        self.clear_images.setEnabled(idle and bool(self.images))
        self.clear_images.setVisible(bool(self.images))
        self.stop.setVisible(not idle)
        has_answer = idle and self.body.currentWidget() is self.answer and bool(self.answer.toPlainText().strip())
        self.copy_answer.setVisible(has_answer)
        self.export_answer.setVisible(has_answer)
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
        scroll = self.answer.verticalScrollBar()
        position = scroll.value()
        follow = position >= scroll.maximum() - 12
        cursor = QTextCursor(self.answer.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText("".join(self.pending))
        self.pending.clear()
        scroll.setValue(scroll.maximum() if follow else position)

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
        elif kind == "sources":
            self.show_sources(self.running_sources)
        elif kind == "stage":
            self.trace.update_stage(event)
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
                self.question.setText(DEMO_QUESTION)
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
            self.answer.append(escape(event["text"]))
            self.body.setCurrentWidget(self.answer)
            self.reference_hint.setText("本次任务没有确认的引用。")
        elif kind == "done":
            self.flush()
            self.render_answer(event["text"], event["status"], event.get("citations", {}),
                               event.get("provided_sources", self.running_sources),
                               blocked_claims=event.get("blocked_claims", ()))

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
            details = [label, page, source.section, source.row_label, source.title]
            self.references.addItem(" · ".join(part for part in details if part))
            item = self.references.item(self.references.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, number)
            item.setToolTip(item.text())

    def render_answer(self, text, status, citations, provided_sources=None, *, blocked_claims=()):
        scroll = self.answer.verticalScrollBar()
        position = scroll.value()
        follow = position >= scroll.maximum() - 12
        self.pending.clear()
        self.blocked_claims = list(blocked_claims)
        unverified = status == "unverified"
        self.show_sources(provided_sources or {}, citations, unverified=unverified)
        linkable = self.sources if unverified else self.confirmed_sources
        text = strip_block_notice(text)
        if self.blocked_claims and status == "no_evidence":
            text = ""
        markdown = CITATION.sub(lambda match: self.citation_link(match, linkable), text)
        if self.blocked_claims:
            markdown += f"\n\n[查看被拦截内容（{len(self.blocked_claims)} 条）](qa-review:blocked)"
        if unverified:
            markdown = "**模型回答未经引用核验**\n\n" + markdown
        self.answer.document().setMarkdown(
            markdown, QTextDocument.MarkdownFeature.MarkdownDialectGitHub
            | QTextDocument.MarkdownFeature.MarkdownNoHTML,
        )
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

    def citation_link(self, match, linkable):
        number = int(match.group(1))
        return f"[\\[{number}\\]](cite:{number})" if number in linkable else match.group()

    def open_link(self, url):
        number = url.path()
        if url.scheme() == "cite" and number.isdigit() and int(number) in self.sources:
            self.show_original.setChecked(True)
            self.viewer.show_source(self.sources[int(number)])
        elif url.scheme() == "qa-review" and number == "blocked" and self.blocked_claims:
            self.show_blocked_claims()

    def show_blocked_claims(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("被引用核验拦截的内容")
        layout = QVBoxLayout(dialog)
        details = QPlainTextEdit(readOnly=True)
        details.setPlainText("\n\n".join(
            f"{i}. {claim['text']}\n拦截原因：{claim['reason']}"
            for i, claim in enumerate(self.blocked_claims, 1)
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
