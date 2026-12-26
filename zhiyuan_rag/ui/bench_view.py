"""Pick two local GGUF models, run the same input, or compare two saved runs."""

import json
from pathlib import Path

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLineEdit, QProgressBar, QSizePolicy, QVBoxLayout, QWidget,
)

from ..optimizer.quant_bench import SIDES, benchmark, load_questions, validate_models
from .benchmark_results import BenchmarkResults, MODES, read_runs
from .comparison_widgets import Choice, ModelPicker, button, label, panel, side_header
from .workers import TaskRunner


class ModelSlot(QWidget):
    def __init__(self, side):
        super().__init__()
        self.side = side
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        card, layout = panel(16)
        box.addWidget(card)
        self.hint = label("等待选择")
        layout.addLayout(side_header(side, trailing=self.hint))
        self.setup = QWidget()
        row = QVBoxLayout(self.setup)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.picker = ModelPicker(side)
        self.picker.clicked.connect(self.choose)
        row.addWidget(self.picker, 1)
        self.path = QLineEdit(placeholderText=f"或粘贴{SIDES[side]}模型路径")
        self.path.setAccessibleName(SIDES[side] + "模型路径")
        self.path.setClearButtonEnabled(True)
        self.path.textChanged.connect(self._changed)
        self.picker.dropped.connect(self.path.setText)
        row.addWidget(self.path)
        layout.addWidget(self.setup, 1)
        self.model_name = label("", "compareModel", flexible=True)
        self.legacy = Choice(f"选择{SIDES[side]}的历史结果")
        self.legacy.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.model_name)
        layout.addWidget(self.legacy)
        self.model_name.hide()
        self.legacy.hide()

    def _changed(self):
        path = self.path.text().strip().strip('"')
        self.picker.set_file(path)
        self.path.setToolTip(path)
        self.hint.setText("已选择" if path else "等待选择")

    def choose(self):
        filename, _ = QFileDialog.getOpenFileName(self, f"选择{SIDES[self.side]}模型", "", "GGUF (*.gguf)")
        if filename:
            self.path.setText(filename)

    def configure(self):
        self.legacy.hide()
        self.model_name.hide()
        self.setup.show()
        self._changed()

    def display(self, runs, index, legacy):
        self.setup.hide()
        self.legacy.setVisible(legacy)
        self.model_name.setVisible(not legacy)
        if legacy:
            with QSignalBlocker(self.legacy):
                self.legacy.clear()
                for item in runs:
                    mode = item.get("mode", "")
                    text = f'{item.get("quant", "历史结果")}  ·  {MODES.get(mode, mode)}  ·  {item.get("model", "")}'
                    self.legacy.addItem(text)
                self.legacy.setCurrentIndex(index)
        if index is None:
            self.hint.setText("未运行")
            self.model_name.setText("没有评测记录")
        else:
            run = runs[index]
            counts = run["summary"]
            self.hint.setText(f'有效 {counts.get("samples", 0)} 题')
            self.model_name.setText(str(run.get("model") or run.get("quant") or "未命名模型"))
        self.model_name.setToolTip(self.model_name.text())


class BenchView(QWidget):
    def __init__(self, service, busy):
        super().__init__(objectName="benchmarkPage")
        self.service, self.busy = service, busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.request = None
        self.dataset = None
        self.runs = []
        self.selected = {}
        self.showing_report = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(13)
        top = QHBoxLayout()
        self.intro = label("选择两份模型，共用同一个问题或题集。", "compareLead", flexible=True)
        top.addWidget(self.intro, 1)
        self.load = button("打开报告", self.read)
        self.new = button("新建对比", self.configure, "primary")
        top.addWidget(self.load)
        top.addWidget(self.new)
        self.new.hide()
        layout.addLayout(top)

        self.slots = {}
        columns = QHBoxLayout()
        columns.setSpacing(14)
        for side in SIDES:
            slot = ModelSlot(side)
            slot.legacy.activated.connect(lambda index, key=side: self.select_legacy(key, index))
            self.slots[side] = slot
            columns.addWidget(slot, 1)
        layout.addLayout(columns)
        current = getattr(service.backend, "model_path", None) or getattr(
            getattr(service.backend, "model", None), "model_path", None)
        if isinstance(current, (str, Path)) and Path(current).suffix.lower() == ".gguf" and Path(current).is_file():
            self.slots["original"].path.setText(str(current))

        self.composer, controls = panel(12)
        row = QHBoxLayout()
        self.input = QLineEdit(placeholderText="输入两边要回答的问题，或选择 JSONL 题集", objectName="compareInput")
        self.input.setAccessibleName("共同问题")
        self.input.returnPressed.connect(self.run_bench)
        row.addWidget(self.input, 1)
        self.choose_set = button("选择题集", self.toggle_dataset)
        self.run = button("开始对比", self.run_bench, "primary")
        self.stop = button("停止", self.stop_bench)
        self.stop.hide()
        for action in (self.choose_set, self.run, self.stop):
            row.addWidget(action)
        controls.addLayout(row)
        layout.addWidget(self.composer)
        info = QHBoxLayout()
        self.status = label("", flexible=True)
        self.status.setWordWrap(True)
        self.status.setMaximumHeight(46)
        info.addWidget(self.status, 1)
        self.progress = QProgressBar(textVisible=False, objectName="compareProgress")
        self.progress.setFixedSize(158, 6)
        self.progress.hide()
        info.addWidget(self.progress)
        layout.addLayout(info)
        self.results = BenchmarkResults()
        layout.addWidget(self.results, 1)
        self.results.hide()
        self._hint()

    def _hint(self):
        mode = "共用当前知识库，均使用深度检索" if self.service.store.documents else "知识库为空，两边均由模型直答"
        self.status.setText(mode + ("。题集取前 30 题。" if self.dataset else "。"))

    def showEvent(self, event):
        super().showEvent(event)
        if not self.showing_report and self.runner.thread is None:
            self._hint()

    def configure(self):
        self.new.hide()
        self.composer.show()
        self.showing_report = False
        self.intro.setText("选择两份模型，共用同一个问题或题集。")
        self.intro.setToolTip("")
        for slot in self.slots.values():
            slot.configure()
        self.runs = []
        self.selected = {}
        self.results.hide()
        self.results.display({})
        self._hint()

    def toggle_dataset(self):
        if self.dataset:
            self.dataset = None
            self.input.setReadOnly(False)
            self.input.setText(self.last_question)
            self.input.setToolTip("")
            self.choose_set.setText("选择题集")
        else:
            path, _ = QFileDialog.getOpenFileName(self, "选择评测题集", "", "JSONL (*.jsonl)")
            if not path:
                return
            self.dataset = Path(path)
            self.last_question = self.input.text()
            self.input.setReadOnly(True)
            self.input.setText("评测题集   /   " + self.dataset.name)
            self.input.setToolTip(path)
            self.choose_set.setText("移除题集")
        self._hint()

    def run_bench(self):
        if self.busy() or self.runner.thread is not None:
            self.status.setText("请等待其他工作区任务结束")
            return
        models = {side: slot.path.text().strip().strip('"') for side, slot in self.slots.items()}
        question = self.input.text().strip()
        try:
            validate_models(models)
            if self.dataset:
                questions = load_questions(self.dataset)
            elif question:
                questions = [{"id": "1", "question": question}]
            else:
                raise ValueError("请输入问题或选择题集")
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        output, _ = QFileDialog.getSaveFileName(self, "保存对比报告", "benchmark.json", "JSON (*.json)")
        if not output:
            return
        if self.dataset and self.dataset.resolve() == Path(output).resolve():
            self.status.setText("报告不能覆盖题集文件")
            return
        self._running(True)
        self.status.setText("正在准备两份模型…")
        self.progress.setRange(0, 2 * len(questions))
        self.progress.setValue(0)

        def job(request_id, cancelled):
            for event in benchmark(self.service, questions, models, output, cancellation=cancelled):
                yield {**event, "request_id": request_id}

        self.request = self.runner.start(job)

    def _running(self, active):
        for control in (self.load, self.input, self.choose_set, *self.slots.values()):
            control.setEnabled(not active)
        if not self.showing_report:
            for slot in self.slots.values():
                if active:
                    slot.hint.setText("等待运行")
                else:
                    slot._changed()
        self.run.setVisible(not active)
        self.stop.setVisible(active)
        self.stop.setEnabled(active)
        self.progress.setVisible(active)

    def stop_bench(self):
        self.runner.stop()
        self.stop.setEnabled(False)
        self.status.setText("正在停止，已完成的部分会保存在报告中。")

    def on_event(self, event):
        if event["request_id"] != self.request:
            return
        if event["type"] == "bench_done":
            self.read_file(event["path"])
        elif event["type"] == "progress":
            offset = 0 if event["side"] == "original" else event["total"]
            self.progress.setValue(offset + event["current"])
            hint = f'{event["current"]} / {event["total"]} 题' if event["current"] else "正在加载"
            self.slots[event["side"]].hint.setText(hint)
            if self.stop.isEnabled():
                self.status.setText(event["text"])
        else:
            self.status.setText(event["text"])

    def on_idle(self):
        self._running(False)
        self.request = None

    def read(self):
        filename, _ = QFileDialog.getOpenFileName(self, "打开模型对比报告", "", "JSON (*.json)")
        if filename:
            self.read_file(filename)

    def read_file(self, filename):
        try:
            report = json.loads(Path(filename).read_text(encoding="utf-8-sig"))
            runs, selected = read_runs(report)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.status.setText(f"无法读取对比报告 · {exc}")
            return
        self.showing_report = True
        self.runs, self.selected = runs, selected
        self.composer.hide()
        self.results.show()
        self.new.show()
        self.intro.setText(f"对比报告   /   {Path(filename).name}")
        self.intro.setToolTip(str(filename))
        status = {"completed": "评测完成", "cancelled": "已停止，显示已收集的结果",
                  "failed": "评测中断", "running": "评测尚未结束"}.get(report.get("status"), "已打开报告")
        if runs and "side" not in runs[0] and len(runs) > 2:
            status += "   ·   旧版报告，可在两栏中切换要比较的记录"
        elif runs:
            mode = runs[0].get("mode")
            status += "   ·   " + MODES.get(mode, "历史评测")
        self.status.setText(status)
        self.display_pair()
        self.results.setCurrentIndex(1 if self.results.questions.count() == 1 else 0)

    def select_legacy(self, side, index):
        other = "original" if side == "comparison" else "comparison"
        if self.selected.get(other) == index:
            self.selected[other] = self.selected[side]
        self.selected[side] = index
        self.display_pair()

    def display_pair(self):
        for side, slot in self.slots.items():
            slot.display(self.runs, self.selected.get(side), len(self.runs) > 2)
        self.results.display({side: self.runs[index] for side, index in self.selected.items()})
