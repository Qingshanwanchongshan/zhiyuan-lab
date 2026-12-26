"""Compare a single model's direct and knowledge-grounded answers."""

from dataclasses import asdict
import json
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLineEdit, QListWidget,
    QPlainTextEdit, QVBoxLayout, QWidget,
)

from .comparison_widgets import Choice, button, label, panel, side_header
from .doc_viewer import DocViewer
from .workers import TaskRunner

ANSWERS = {"direct": ("original", "模型直答"), "rag": ("comparison", "结合知识库")}
STATUSES = {"ok": "已完成", "no_evidence": "依据不足", "excerpt": "原文摘录", "cancelled": "已停止",
            "failed": "生成失败", "unverified": "待核对"}


class ComparePage(QWidget):
    benchmark_requested = Signal()

    def __init__(self, service, busy):
        super().__init__(objectName="comparePage")
        self.service, self.busy = service, busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.request_id = None
        self.results, self.times, self.copy_buttons = {}, {}, {}
        self.record, self.review = {}, {}
        self.sources = []
        self.current_question = ""
        self.failure = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        bar = QHBoxLayout()
        bar.addWidget(label("同一模型回答两次，查看知识库对回答的影响。", "compareLead", flexible=True), 1)
        bar.addWidget(button("切换到模型对比", self.benchmark_requested.emit))
        layout.addLayout(bar)
        composer, box = panel(12)
        row = QHBoxLayout()
        self.input = QLineEdit(placeholderText="输入一个问题，按回车开始对比", objectName="compareInput")
        self.input.setAccessibleName("同题对比问题")
        self.input.setClearButtonEnabled(True)
        self.input.returnPressed.connect(self.compare)
        self.run = button("开始对比", self.compare, "primary")
        self.stop = button("停止生成", self.stop_comparison)
        self.stop.hide()
        row.addWidget(self.input, 1)
        row.addWidget(self.run)
        row.addWidget(self.stop)
        box.addLayout(row)
        layout.addWidget(composer)
        columns = QHBoxLayout()
        columns.setSpacing(14)
        for key, (side, description) in ANSWERS.items():
            card, body = panel(20)
            state = label("待提问", "compareBadge")
            body.addLayout(side_header(side, description, state))
            text = QPlainTextEdit(readOnly=True, objectName="compareAnswer")
            text.setAccessibleName(description + "回答")
            text.setPlaceholderText("直接向模型提问，不读取知识库。" if key == "direct" else
                                    "检索相关文档，回答后可核对引用原文。")
            body.addWidget(text, 1)
            footer = QHBoxLayout()
            timer = label("", flexible=True)
            footer.addWidget(timer, 1)
            if key == "rag":
                self.sources_button = button("查看引用", self.show_references)
                self.sources_button.setEnabled(False)
                footer.addWidget(self.sources_button)
            copy = button("复制", lambda checked=False, k=key: self.copy(k))
            copy.setEnabled(False)
            footer.addWidget(copy)
            body.addLayout(footer)
            columns.addWidget(card, 1)
            self.results[key] = (state, text)
            self.times[key], self.copy_buttons[key] = timer, copy
        layout.addLayout(columns, 1)
        footer = QHBoxLayout()
        self.status = label("", flexible=True)
        self.status.setWordWrap(True)
        self.status.setMaximumHeight(54)
        footer.addWidget(self.status, 1)
        self.review_button = button("人工核对", self.show_review)
        self.save = button("保存记录", self.save_record)
        self.save.setEnabled(False)
        self.review_button.setEnabled(False)
        footer.addWidget(self.review_button)
        footer.addWidget(self.save)
        layout.addLayout(footer)
        self._dialogs()
        if service.backend is None:
            self.run.setEnabled(False)
            self.status.setText("请在设置中配置本地模型并重启。也可切换到「模型对比」直接选择两份模型。")
        else:
            self.status.setText("两边使用相同问题，按原本、对比的顺序运行。")

    def _dialogs(self):
        self.review_dialog = QDialog(self)
        self.review_dialog.setWindowTitle("人工核对")
        self.review_dialog.setMinimumWidth(520)
        grid = QGridLayout(self.review_dialog)
        grid.setContentsMargins(24, 20, 24, 20)
        grid.setSpacing(14)
        for column, (key, (side, _)) in enumerate(ANSWERS.items(), 1):
            grid.addLayout(side_header(side), 0, column)
            self.review[key] = {}
            for n, (field, title) in enumerate((("correct", "答案正确"), ("supported", "引文支持"),
                                                ("refusal", "无依据时拒答")), 1):
                if column == 1:
                    grid.addWidget(label(title, "compareLead"), n, 0)
                choice = Choice(f"{key} {title}")
                choice.addItems(["待核对", "是", "否", "不适用"])
                grid.addWidget(choice, n, column)
                self.review[key][field] = choice
        grid.addWidget(button("完成", self.review_dialog.accept, "primary"), 4, 2)

        self.source_dialog = QDialog(self)
        self.source_dialog.setWindowTitle("对比回答的引用原文")
        self.source_dialog.resize(760, 610)
        layout = QVBoxLayout(self.source_dialog)
        layout.setContentsMargins(20, 20, 20, 20)
        self.references = QListWidget()
        self.references.setMaximumHeight(116)
        self.viewer = DocViewer()
        self.references.currentRowChanged.connect(self.show_source)
        layout.addWidget(self.references)
        layout.addWidget(self.viewer, 1)

    def show_review(self):
        self.review_dialog.exec()

    def copy(self, key):
        QApplication.clipboard().setText(self.results[key][1].toPlainText())
        self.status.setText(f"已复制{ANSWERS[key][1]}的内容")

    def show_references(self):
        if self.sources:
            self.references.setCurrentRow(0)
            self.source_dialog.exec()

    def show_source(self, row):
        if 0 <= row < len(self.sources):
            self.viewer.show_source(self.sources[row])

    def stop_comparison(self):
        self.runner.stop()
        self.stop.setEnabled(False)
        self.status.setText("正在停止生成…")

    def compare(self):
        if self.service.backend is None or self.runner.thread is not None:
            return
        if self.busy():
            self.status.setText("正在运行其他工作区任务，请等待结束")
            return
        query = self.input.text().strip()
        if not query:
            self.status.setText("请先输入问题")
            self.input.setFocus()
            return
        self.references.clear()
        self.sources.clear()
        self.viewer.clear_source()
        self.sources_button.setText("查看引用")
        self.sources_button.setEnabled(False)
        self.record.clear()
        self.failure = ""
        self.current_question = query
        self.input.setReadOnly(True)
        self.save.setEnabled(False)
        self.review_button.setEnabled(False)
        for key, (state, answer) in self.results.items():
            for control in self.review[key].values():
                control.setCurrentIndex(0)
            state.setText("等待中")
            answer.clear()
            answer.setPlaceholderText("")
            self.times[key].clear()
            self.copy_buttons[key].setEnabled(False)
        self.run.hide()
        self.stop.show()
        self.stop.setEnabled(True)

        def job(request_id, cancelled):
            for key in ANSWERS:
                if cancelled.is_set():
                    break
                started = perf_counter()
                first = None
                yield {"type": "start", "request_id": request_id, "side": key}
                for event in self.service.events(request_id, query, cancelled, direct=key == "direct"):
                    if event["type"] == "delta" and first is None and event["text"].strip():
                        first = perf_counter() - started
                    if event["type"] in {"delta", "done", "error"}:
                        yield {**event, "side": key, "first": first, "elapsed": perf_counter() - started}

        self.request_id = self.runner.start(job)

    def on_event(self, event):
        if event["request_id"] != self.request_id:
            return
        if "side" not in event:
            self.failure = event.get("text", "对比任务中断")
            return
        key = event["side"]
        state, answer = self.results[key]
        if event["type"] == "start":
            state.setText("生成中")
            self.status.setText(f"正在运行{ANSWERS[key][1]}…")
            return
        if event["type"] == "delta":
            answer.moveCursor(QTextCursor.MoveOperation.End)
            answer.insertPlainText(event["text"])
            return
        # Always replace drafts with the final verified text and its actual citations.
        answer.setPlainText(event["text"])
        status = event.get("status", "failed")
        state.setText(STATUSES.get(status, "生成失败"))
        latency = event["first"]
        timing = f'用时 {event["elapsed"]:.2f} s'
        if latency is not None:
            timing = f"首字 {latency:.2f} s  ·  " + timing
        self.times[key].setText(timing)
        self.times[key].setToolTip(timing)
        self.copy_buttons[key].setEnabled(bool(event["text"]))
        self.record[key] = {
            "side": ANSWERS[key][0], "status": status, "answer": event["text"],
            "first_output_s": latency, "elapsed_s": event["elapsed"],
            "citations": {number: asdict(source) for number, source in event.get("citations", {}).items()},
        }
        for number, source in event.get("citations", {}).items():
            self.sources.append(source)
            self.references.addItem(f"[{number}] {source.title}")
        if self.sources:
            self.sources_button.setText(f"查看引用  {len(self.sources)}")
            self.sources_button.setEnabled(True)

    def on_idle(self):
        for key, (state, _) in self.results.items():
            if key not in self.record:
                state.setText("已中断" if self.failure else "未运行")
            for control in self.review[key].values():
                control.setEnabled(key in self.record)
        if self.failure:
            self.status.setText(self.failure)
        elif len(self.record) != 2 or any(r["status"] == "cancelled" for r in self.record.values()):
            self.status.setText("已停止，保留已生成的内容。")
        elif any(r["status"] == "failed" for r in self.record.values()):
            self.status.setText("部分回答未能生成，请查看对应栏的提示。")
        else:
            self.status.setText("对比完成，可核对两边的回答并保存记录。")
        self.input.setReadOnly(False)
        self.run.show()
        self.stop.hide()
        self.review_button.setEnabled(bool(self.record))
        self.save.setEnabled(bool(self.record))

    def save_record(self):
        filename, _ = QFileDialog.getSaveFileName(self, "保存同题对比记录", "comparison.json", "JSON (*.json)")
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
            self.status.setText(f"保存失败 · {exc}")
        else:
            self.status.setText("对比结果与人工判定已保存")
