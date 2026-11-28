"""使用同一模型对照直接问答与知识库问答。"""

from dataclasses import asdict
import json
from pathlib import Path
from time import perf_counter

from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from .doc_viewer import DocViewer
from .workers import TaskRunner


class ComparePage(QWidget):
    def __init__(self, service, busy):
        super().__init__()
        self.service = service
        self.busy = busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.request_id = None
        self.results = {}
        self.sources = []
        self.record = {}
        self.review = {}
        self.current_question = ""
        self.input = QLineEdit(placeholderText="输入同一个问题")
        self.run = QPushButton("开始对比")
        self.run.clicked.connect(self.compare)
        self.stop = QPushButton("停止", enabled=False)
        self.stop.clicked.connect(self.runner.stop)
        self.save = QPushButton("保存对比记录", enabled=False)
        self.save.clicked.connect(self.save_record)
        self.status = QLabel("使用同一 GGUF 模型分别运行两次")
        if service.backend is None:
            self.status.setText("加载本地 GGUF 模型后可运行同题对比")
            self.run.setEnabled(False)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        for widget in (self.input, self.run, self.stop, self.save):
            row.addWidget(widget)
        layout.addLayout(row)
        layout.addWidget(self.status)
        columns = QHBoxLayout()
        for key, title in (("direct", "模型直答"), ("rag", "知识库问答")):
            column = QVBoxLayout()
            column.addWidget(QLabel(title))
            label = QLabel("未运行")
            answer = QPlainTextEdit(readOnly=True)
            column.addWidget(label)
            column.addWidget(answer)
            review = QFormLayout()
            self.review[key] = {}
            for field, title_text in (
                ("correct", "答案正确"),
                ("supported", "引文支持"),
                ("refusal", "无依据时拒答"),
            ):
                mark = QComboBox()
                mark.addItems(["待核对", "是", "否", "不适用"])
                self.review[key][field] = mark
                review.addRow(title_text, mark)
            column.addLayout(review)
            columns.addLayout(column, 1)
            self.results[key] = (label, answer)
        layout.addLayout(columns, 2)
        self.references = QListWidget()
        self.references.setMaximumHeight(85)
        self.viewer = DocViewer()
        self.references.itemClicked.connect(self.show_source)
        layout.addWidget(self.references)
        layout.addWidget(self.viewer, 1)

    def compare(self):
        if self.busy():
            self.status.setText("正在运行知识库任务，请等待结束")
            return
        query = self.input.text().strip()
        if not query or self.runner.thread is not None or self.service.backend is None:
            return
        self.references.clear()
        self.sources.clear()
        self.viewer.clear_source()
        self.record.clear()
        self.current_question = query
        self.save.setEnabled(False)
        for controls in self.review.values():
            for control in controls.values():
                control.setCurrentIndex(0)
        for label, answer in self.results.values():
            label.setText("等待运行")
            answer.clear()
        self.run.setEnabled(False)
        self.stop.setEnabled(True)
        self.status.setText("正在运行同题对比")

        def job(request_id, cancelled):
            for key in ("direct", "rag"):
                if cancelled.is_set():
                    break
                started = perf_counter()
                first = None
                for event in self.service.events(request_id, query, cancelled, direct=key == "direct"):
                    if event["type"] == "delta" and first is None and event["text"].strip():
                        first = perf_counter() - started
                    if event["type"] in {"done", "error"}:
                        yield {**event, "side": key, "first": first}

        self.request_id = self.runner.start(job)

    def on_event(self, event):
        if event["request_id"] != self.request_id or "side" not in event:
            return
        label, answer = self.results[event["side"]]
        answer.setPlainText(event["text"])
        latency = event["first"]
        status = {"ok": "完成", "no_evidence": "依据不足", "cancelled": "已取消"}.get(
            event.get("status"), "失败",
        )
        label.setText(f"{status} · 首字 {latency:.2f} s" if latency is not None else status)
        self.record[event["side"]] = {
            "status": event.get("status", "failed"), "answer": event["text"], "first_output_s": latency,
            "citations": {number: asdict(source) for number, source in event.get("citations", {}).items()},
        }
        for number, source in event.get("citations", {}).items():
            self.sources.append(source)
            self.references.addItem(f"[{number}] {source.title}")

    def on_idle(self):
        self.status.setText("对比任务已结束")
        self.run.setEnabled(self.service.backend is not None)
        self.stop.setEnabled(False)
        self.save.setEnabled(bool(self.record))

    def save_record(self):
        filename, _ = QFileDialog.getSaveFileName(self, "保存对比记录", "comparison.json", "JSON (*.json)")
        if not filename:
            return
        result = {"request_id": self.request_id, "question": self.current_question, "results": {}}
        for key, item in self.record.items():
            result["results"][key] = {
                **item, "review": {field: widget.currentText() for field, widget in self.review[key].items()},
            }
        try:
            Path(filename).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self.status.setText(f"保存失败：{exc}")
        else:
            self.status.setText("对比结果与人工判定已保存")

    def show_source(self, item):
        self.viewer.show_source(self.sources[self.references.row(item)])
