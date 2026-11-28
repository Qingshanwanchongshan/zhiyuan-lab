"""Desktop entry point for image-question evaluations."""

from datetime import datetime
import json
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from ..services.visual_eval import evaluate
from .workers import TaskRunner


class VisualEvalPage(QWidget):
    def __init__(self, service, busy):
        super().__init__()
        self.service, self.busy = service, busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.dataset = None
        layout = QVBoxLayout(self)
        self.status = QLabel("题集每行包含 id、question、images 和可选的 answers。图片路径相对于题集目录。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.select = QPushButton("选择 JSONL 题集")
        self.select.clicked.connect(self.select_dataset)
        self.start = QPushButton("运行多模态评测")
        self.start.clicked.connect(self.run)
        self.stop = QPushButton("停止")
        self.stop.clicked.connect(self.runner.stop)
        self.stop.setEnabled(False)
        self.compare = QPushButton("比较两次评测汇总")
        self.compare.clicked.connect(self.compare_results)
        for button in (self.select, self.start, self.stop, self.compare):
            row.addWidget(button)
        layout.addLayout(row)
        self.results = QPlainTextEdit(readOnly=True)
        layout.addWidget(self.results, 1)

    def select_dataset(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择题集", "", "JSONL (*.jsonl)")
        if path:
            self.dataset = path
            self.status.setText(path)

    def run(self):
        if self.busy(self) or self.runner.thread is not None:
            self.status.setText("请等待其他任务结束")
            return
        if not self.dataset:
            self.status.setText("请先选择题集")
            return
        directory = QFileDialog.getExistingDirectory(self, "选择评测结果的上级目录")
        if not directory:
            return
        output = Path(directory) / datetime.now().strftime("visual-eval-%Y%m%d-%H%M%S-%f")
        dataset = self.dataset
        self.select.setEnabled(False)
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.results.clear()
        self.runner.start(lambda request_id, cancelled: evaluate(self.service, dataset, output, request_id, cancelled))

    def on_event(self, event):
        self.status.setText(event.get("text", ""))
        if "result" in event:
            row = event["result"]
            self.results.appendPlainText(f'{row["id"]} · {row["seconds"]:.1f} 秒 · 短语匹配 {row["literal_pass"]}\n{row["answer"]}\n')
        if "summary" in event:
            self.results.appendPlainText(json.dumps(event["summary"], ensure_ascii=False, indent=2))

    def on_idle(self):
        self.select.setEnabled(True)
        self.start.setEnabled(True)
        self.stop.setEnabled(False)

    def compare_results(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择两个 summary.json", "", "JSON (*.json)")
        if len(paths) != 2:
            return
        try:
            parts = []
            for path in paths:
                summary = json.loads(Path(path).read_text(encoding="utf-8"))
                parts.append(f"{path}\n{json.dumps(summary, ensure_ascii=False, indent=2)}")
            self.results.setPlainText("\n\n".join(parts))
        except Exception as exc:
            self.status.setText(str(exc))
