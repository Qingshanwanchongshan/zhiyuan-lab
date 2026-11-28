"""回读量化实验的逐题记录并导出图表。"""

import json
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..optimizer.quant_bench import benchmark, load_questions
from .workers import TaskRunner

METRICS = {
    "first_output_s": ("首字延迟", "s"),
    "token_rate": ("生成速率", "token/s"),
    "peak_rss_mib": ("峰值内存", "MiB"),
    "recall_at_5": ("Recall@5", ""),
    "citation_accuracy": ("引用准确率", ""),
    "hallucination": ("幻觉率", ""),
}


class BenchView(QWidget):
    def __init__(self, service, busy):
        super().__init__()
        self.service = service
        self.busy = busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.request = None
        self.runs = []
        self.figure = None
        self.mode = QComboBox()
        self.mode.addItems(["柱状图", "箱线图"])
        self.mode.currentIndexChanged.connect(self.plot)
        self.metric = QComboBox()
        self.metric.addItems([name for name, _ in METRICS.values()])
        self.metric.currentIndexChanged.connect(self.plot)
        self.load = QPushButton("打开评测结果")
        self.load.clicked.connect(self.read)
        self.run = QPushButton("运行三档压测")
        self.run.clicked.connect(self.run_bench)
        self.stop = QPushButton("停止", enabled=False)
        self.stop.clicked.connect(self.runner.stop)
        self.export = QPushButton("导出 PNG", enabled=False)
        self.export.clicked.connect(self.save)
        self.status = QLabel("打开压测生成的 JSON 文件")
        self.table = QTableWidget(0, len(METRICS) + 2)
        self.table.setHorizontalHeaderLabels(["量化 · 模式", "有效题数", *[n for n, _ in METRICS.values()]])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        controls = QHBoxLayout()
        for item in (self.run, self.stop, self.load, self.metric, self.mode, self.export):
            controls.addWidget(item)
        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addWidget(self.status)
        layout.addWidget(self.table, 1)
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure
        except ImportError:
            self.status.setText("打开评测 JSON 查看数据。绘图需要 Matplotlib。")
        else:
            self.figure = Figure(layout="constrained")
            self.canvas = FigureCanvasQTAgg(self.figure)
            self.axis = self.figure.add_subplot()
            layout.addWidget(self.canvas, 2)

    def read(self):
        filename, _ = QFileDialog.getOpenFileName(self, "打开评测结果", "", "JSON 文件 (*.json)")
        if not filename:
            return
        self.read_file(filename)

    def run_bench(self):
        if self.busy() or self.runner.thread is not None:
            self.status.setText("请等待其他工作区任务结束")
            return
        if not self.service.store.documents:
            self.status.setText("请先导入评测使用的文档")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("配置量化压测")
        form = QFormLayout(dialog)
        paths = {}
        for label in ("Q2_K", "Q4_K_M", "Q8_0", "评测题集"):
            field = QLineEdit()
            paths[label] = field
            chooser = QPushButton("选择文件")
            pattern = "JSONL (*.jsonl)" if label == "评测题集" else "GGUF (*.gguf)"

            def choose(checked=False, entry=field, files=pattern):
                filename, _ = QFileDialog.getOpenFileName(dialog, "选择评测输入", "", files)
                if filename:
                    entry.setText(filename)

            chooser.clicked.connect(choose)
            row = QHBoxLayout()
            row.addWidget(field, 1)
            row.addWidget(chooser)
            form.addRow(label, row)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        dialog.resize(520, 235)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = {key: widget.text().strip() for key, widget in paths.items()}
        if any(not value or not Path(value).is_file() for value in values.values()):
            self.status.setText("请选择三个模型和一份有效的题集")
            return
        questions_path = values.pop("评测题集")
        output, _ = QFileDialog.getSaveFileName(self, "保存压测报告", "benchmark.json", "JSON (*.json)")
        if not output:
            return
        if Path(output).resolve() == Path(questions_path).resolve():
            self.status.setText("结果路径不能覆盖题集")
            return
        self.status.setText("正在准备压测")
        self.run.setEnabled(False)
        self.stop.setEnabled(True)

        def job(request_id, cancelled):
            questions = load_questions(questions_path)
            for event in benchmark(self.service, questions, values, output, cancellation=cancelled):
                yield {**event, "request_id": request_id}

        self.request = self.runner.start(job)

    def on_event(self, event):
        if event["request_id"] != self.request:
            return
        if event["type"] == "bench_done":
            self.read_file(event["path"])
            if event["status"] == "cancelled":
                self.status.setText("已停止，已保存本次收集的逐题数据")
        else:
            self.status.setText(event.get("text", ""))

    def on_idle(self):
        self.run.setEnabled(True)
        self.stop.setEnabled(False)

    def read_file(self, filename):
        try:
            report = json.loads(Path(filename).read_text(encoding="utf-8"))
            runs = report["runs"]
            cells = []
            for item in runs:
                summary = item["summary"]
                values = [f'{item["quant"]} · {item["mode"]}', str(summary["samples"])]
                for key in METRICS:
                    value = summary.get(key)
                    values.append(f"{value:.3g}" if value is not None else "—")
                cells.append(values)
        except (ValueError, KeyError, OSError, TypeError) as exc:
            self.status.setText(f"读取评测结果失败：{exc}")
            return
        self.runs = runs
        self.table.setRowCount(len(cells))
        for row, values in enumerate(cells):
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.status.setText(f'{Path(filename).name} · {report.get("platform", "")}')
        self.plot()

    def plot(self):
        if self.figure is None or not self.runs:
            return
        name = list(METRICS)[self.metric.currentIndex()]
        _, unit = METRICS[name]
        self.axis.clear()
        labels = [f'{run["quant"]}\n{run["mode"]}' for run in self.runs]
        if self.mode.currentIndex() == 0:
            points = [(i, run["summary"].get(name)) for i, run in enumerate(self.runs)]
            points = [(i, value) for i, value in points if value is not None]
            if points:
                positions, values = zip(*points)
                self.axis.bar(positions, values, color="#28786e")
        else:
            points = []
            for index, run in enumerate(self.runs):
                values = [row[name] for row in run["samples"] if row.get(name) is not None
                          and row.get("status") in {"ok", "no_evidence"}]
                if values:
                    points.append((index, values))
            if points:
                positions, values = zip(*points)
                self.axis.boxplot(values, positions=positions, manage_ticks=False)
        self.axis.set_ylabel(f"{name} ({unit})" if unit else name)
        self.axis.set_xticks(range(len(labels)), labels)
        self.axis.set_xlim(-0.6, len(labels) - 0.4)
        self.canvas.draw_idle()
        self.export.setEnabled(bool(points))

    def save(self):
        filename, _ = QFileDialog.getSaveFileName(self, "导出评测图", "benchmark.png", "PNG 图像 (*.png)")
        if filename:
            self.figure.savefig(filename, dpi=180)
