"""Evidence-backed document conflict and impact analysis."""

from pathlib import Path
from PySide6.QtWidgets import QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout

from ..services.document_tools import DocumentTools
from .workers import TaskRunner


class ConflictDialog(QDialog):
    def __init__(self, service, parent):
        super().__init__(parent)
        self.tools = DocumentTools(service)
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.closing = False
        self.setWindowTitle("文档冲突与变化影响")
        self.resize(850, 680)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.before, self.after = QComboBox(), QComboBox()
        service.sync_workspace()
        for key, record in service.store.documents.items():
            for revision in self.tools.revisions(key):
                title = f'{record.title} · 修订 {revision["id"]}'
                self.before.addItem(title, revision["id"])
                self.after.addItem(title, revision["id"])
        form.addRow("资料 A", self.before)
        form.addRow("资料 B", self.after)
        self.subject = QLineEdit(placeholderText="可填写关注事项，例如团队加分系数、报名条件")
        form.addRow("关注事项", self.subject)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.start = QPushButton("分析冲突与影响")
        self.start.clicked.connect(self.run)
        self.stop = QPushButton("停止")
        self.stop.clicked.connect(self.runner.stop)
        export = QPushButton("导出报告")
        export.clicked.connect(self.export)
        for button in (self.start, self.stop, export):
            row.addWidget(button)
        layout.addLayout(row)
        self.result = QPlainTextEdit(readOnly=True)
        layout.addWidget(self.result, 1)
        self.status = QLabel("报告会自动保存到资料分析中的分析记录。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.stop.setEnabled(False)

    def run(self):
        if self.parent().busy() or self.runner.thread is not None:
            self.status.setText("请等待当前任务结束")
            return
        before, after, subject = self.before.currentData(), self.after.currentData(), self.subject.text()
        if before is None or after is None:
            self.status.setText("请先导入文档")
            return

        def job(request_id, cancelled):
            result = self.tools.conflicts(before, after, subject, cancelled)
            yield {"request_id": request_id, "type": "report", "text": result or "任务已停止"}

        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.status.setText("正在对照原文分析")
        self.runner.start(job)

    def on_event(self, event):
        if event["type"] == "error":
            self.status.setText(event["text"])
        else:
            self.result.setPlainText(event["text"])
            self.status.setText("处理结束，分析结论请结合引文复核")

    def on_idle(self):
        self.start.setEnabled(True)
        self.stop.setEnabled(False)
        if self.closing:
            self.close()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出报告", "冲突分析.txt", "文本 (*.txt)")
        if path:
            try:
                Path(path).write_text(self.result.toPlainText(), encoding="utf-8")
            except OSError as exc:
                self.status.setText(str(exc))

    def closeEvent(self, event):
        if self.runner.thread is not None:
            self.closing = True
            self.runner.stop()
            event.ignore()
        else:
            event.accept()
