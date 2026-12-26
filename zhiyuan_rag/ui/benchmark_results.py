"""Two-column summaries, charts and answers from a saved model comparison."""

import math
from pathlib import Path

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QPlainTextEdit, QSizePolicy,
    QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .comparison_widgets import COLORS, SIDES, Choice, button, label, panel, side_header

METRICS = {
    "first_output_s": ("首字延迟", "s"),
    "token_rate": ("生成速率", "token/s"),
    "peak_rss_mib": ("峰值内存", "MiB"),
    "recall_at_5": ("Recall@5", "%"),
    "citation_accuracy": ("引用准确率", "%"),
    "hallucination": ("幻觉率", "%"),
}
MODES = {"deep": "深度检索", "hybrid": "混合检索", "vector": "向量检索", "direct": "模型直答"}


def display_value(value, unit):
    if value is None:
        return "—"
    if unit == "%":
        return f"{value:.1%}"
    return f"{value:.3g} {unit}" if abs(value) < 1 else f"{value:,.2f} {unit}"


def read_runs(report):
    """Map by explicit roles, never by array order. Allow incomplete and legacy reports."""
    if not isinstance(report, dict) or not isinstance(report.get("status", ""), str):
        raise ValueError("对比报告格式无效")
    runs = report.get("runs")
    if not isinstance(runs, list):
        raise ValueError("报告缺少评测列表")
    roles = {}
    for i, run in enumerate(runs):
        if not isinstance(run, dict) or not isinstance(run.get("summary"), dict):
            raise ValueError("报告缺少模型汇总数据")
        if not isinstance(run.get("mode", ""), str):
            raise ValueError("无效的模型运行模式")
        samples = run.get("samples", [])
        if not isinstance(samples, list) or not all(isinstance(s, dict) for s in samples):
            raise ValueError("报告中的逐题记录格式无效")
        for row in [run["summary"], *samples]:
            if not isinstance(row.get("status", ""), str):
                raise ValueError("报告中的评测状态无效")
            for metric in METRICS:
                value = row.get(metric)
                if value is not None and (not isinstance(value, (int, float)) or not 0 <= value < 1e20):
                    raise ValueError("报告中的指标超出范围")
        if "side" in run:
            side = run["side"]
            if not isinstance(side, str) or side not in SIDES or side in roles:
                raise ValueError("报告中的原本、对比角色无效或重复")
            roles[side] = i
    if roles and len(roles) != len(runs):
        raise ValueError("报告中有未指定角色的模型")
    if not roles and runs:
        # Old reports included auxiliary Q4 retrieval runs. Start with like-for-like modes.
        indices = [i for i, run in enumerate(runs) if run.get("mode") == "deep"]
        if len(indices) < 2:
            indices = list(range(len(runs)))
        roles["original"] = indices[0]
        if len(indices) > 1:
            roles["comparison"] = indices[-1]
    return runs, roles


class BenchmarkResults(QTabWidget):
    def __init__(self):
        super().__init__(objectName="compareTabs")
        self.runs = {}
        self.figure = None
        self.addTab(self._overview(), "指标对比")
        self.addTab(self._answers(), "逐题回答")
        self.setTabEnabled(1, False)

    def _overview(self):
        body = QWidget()
        layout = QHBoxLayout(body)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(14)
        left, box = panel(15)
        self.table = QTableWidget(len(METRICS), 3, objectName="compareTable")
        self.table.setHorizontalHeaderLabels(["评测指标", *SIDES.values()])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setMinimumSectionSize(34)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setMinimumWidth(310)
        self.table.setMinimumHeight(160)
        self.table.setCursor(Qt.CursorShape.PointingHandCursor)
        for index, (name, _) in enumerate(METRICS.values()):
            for col, value in enumerate((name, "—", "—")):
                entry = QTableWidgetItem(value)
                entry.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(index, col, entry)
        self.table.selectRow(0)
        self.table.currentCellChanged.connect(self.plot)
        box.addWidget(self.table, 1)
        box.addWidget(label("点选指标查看图表。缺少有效样本时显示 —。"))
        layout.addWidget(left, 5)

        right, chart = panel(16)
        row = QHBoxLayout()
        self.chart_name = label("首字延迟", "sectionTitle")
        row.addWidget(self.chart_name)
        row.addStretch()
        self.mode = Choice("切换图表")
        self.mode.addItems(["柱状图", "箱线图"])
        self.mode.currentIndexChanged.connect(self.plot)
        row.addWidget(self.mode)
        self.export = button("导出 PNG", self.save)
        self.export.setEnabled(False)
        row.addWidget(self.export)
        chart.addLayout(row)
        self.message = label("选择模型并开始对比，或打开已保存的报告。", "compareEmpty")
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        chart.addWidget(self.message, 1)
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure
            from matplotlib.font_manager import fontManager
        except ImportError:
            self.message.setText("绘图需要安装 Matplotlib")
            self.mode.setEnabled(False)
        else:
            available = {font.name for font in fontManager.ttflist}
            self.chart_font = next((font for font in ("Microsoft YaHei", "PingFang SC",
                                    "Noto Sans CJK SC", "SimHei") if font in available), None)
            self.figure = Figure(figsize=(4.4, 2.5), layout="constrained")
            self.canvas = FigureCanvasQTAgg(self.figure)
            self.canvas.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
            self.canvas.setVisible(False)
            self.axis = self.figure.add_subplot()
            chart.addWidget(self.canvas, 1)
        self.delta = label("")
        chart.addWidget(self.delta)
        layout.addWidget(right, 6)
        return body

    def _answers(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        self.questions = Choice("选择评测问题")
        self.questions.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.questions.currentIndexChanged.connect(self.show_question)
        layout.addWidget(self.questions)
        self.answers = {}
        columns = QHBoxLayout()
        columns.setSpacing(14)
        for side in SIDES:
            card, body = panel()
            detail = label("")
            body.addLayout(side_header(side, trailing=detail))
            text = QPlainTextEdit(readOnly=True, objectName="compareAnswer")
            text.setAccessibleName(SIDES[side] + "模型回答")
            body.addWidget(text, 1)
            columns.addWidget(card, 1)
            self.answers[side] = (detail, text)
        layout.addLayout(columns, 1)
        return page

    def display(self, runs):
        self.runs = runs
        for i, (metric, (_, unit)) in enumerate(METRICS.items()):
            for j, side in enumerate(SIDES, 1):
                value = runs.get(side, {}).get("summary", {}).get(metric)
                cell = self.table.item(i, j)
                cell.setText(display_value(value, unit))
                cell.setToolTip(cell.text())
        selected = self.questions.currentData()
        self.samples = {}
        titles = {}
        for side, run in runs.items():
            self.samples[side] = {}
            for index, sample in enumerate(run.get("samples", []), 1):
                key = str(sample.get("question_id", index))
                self.samples[side][key] = sample
                titles.setdefault(key, str(sample.get("question") or key))
        with QSignalBlocker(self.questions):
            self.questions.clear()
            for n, (key, title) in enumerate(titles.items(), 1):
                self.questions.addItem(f"{n} / {len(titles)}     {title}", key)
            if titles:
                self.questions.setCurrentIndex(max(0, self.questions.findData(selected)))
        self.setTabEnabled(1, bool(titles))
        if not titles:
            self.setCurrentIndex(0)
        self.show_question()
        self.plot()

    def show_question(self):
        key = self.questions.currentData()
        self.questions.setToolTip(self.questions.currentText())
        statuses = {"ok": "已完成", "failed": "失败", "no_evidence": "依据不足", "cancelled": "已取消"}
        for side, (info, body) in self.answers.items():
            sample = self.samples.get(side, {}).get(key)
            if sample is None:
                info.setText("未运行")
                body.clear()
                body.setPlaceholderText("该模型没有此题的记录。")
                continue
            status = statuses.get(str(sample.get("status")), "已记录")
            latency = sample.get("first_output_s")
            info.setText(f"{status}  ·  首字 {display_value(latency, 's')}" if latency is not None else status)
            body.setPlaceholderText("没有可显示的回答。")
            body.setPlainText(str(sample.get("answer", "")))

    def plot(self):
        if self.figure is None:
            return
        metric = list(METRICS)[max(0, self.table.currentRow())]
        name, unit = METRICS[metric]
        self.chart_name.setText(name)
        box = bool(self.mode.currentIndex())
        series = {}
        for side, run in self.runs.items():
            if box:
                values = [s[metric] for s in run.get("samples", []) if s.get(metric) is not None
                          and s.get("status") in {"ok", "no_evidence"}]
                if values:
                    series[side] = values
            else:
                value = run["summary"].get(metric)
                if value is not None:
                    series[side] = value
        self.export.setEnabled(bool(series))
        self.canvas.setVisible(bool(series))
        self.message.setVisible(not series)
        self.delta.clear()
        self.axis.clear()
        if not series:
            tip = "选择两份模型并开始对比，或打开已保存的报告。"
            if self.runs:
                tip = ("幻觉率需要逐题人工标注。" if metric == "hallucination" else
                       "当前指标暂无有效样本，请查看其他指标。")
            self.message.setText(tip)
            return

        ax = self.axis
        ax.spines[["top", "left", "right"]].set_visible(False)
        ax.spines["bottom"].set_color("#dae3dc")
        ax.tick_params(axis="both", colors="#63766c", labelsize=9, pad=7, length=0)
        ax.grid(axis="y", color="#e5ebe6", linewidth=.8)
        ax.set_axisbelow(True)
        font = {"fontfamily": self.chart_font} if self.chart_font else {}
        ax.set_ylabel(f"{name if font else metric}  ({unit})", fontsize=9, color="#63766c", **font)
        scale = 100 if unit == "%" else 1
        for i, side in enumerate(SIDES):
            if side not in series:
                continue
            color = COLORS[side]
            if box:
                ax.boxplot([v * scale for v in series[side]], positions=[i], widths=.4, manage_ticks=False,
                           patch_artist=True, boxprops={"facecolor": color, "color": color, "alpha": .7},
                           medianprops={"color": "#1d392c", "linewidth": 2},
                           whiskerprops={"color": color}, capprops={"color": color})
            else:
                value = series[side] * scale
                ax.bar(i, value, width=.43, color=color)
                ax.annotate(f"{value:.3g}", (i, value), xytext=(0, 6), textcoords="offset points",
                            ha="center", color=color, fontsize=10, weight="bold")
        ax.set_xticks([0, 1], ["A   原本", "B   对比"] if font else ["A", "B"], **font)
        ax.set_xlim(-.63, 1.63)
        if not box:
            ax.set_ylim(0, max(series.values()) * scale * 1.3 or 1)
        self.canvas.draw_idle()
        if box:
            self.delta.setText("箱线图显示各题分布，横线为中位数。")
        elif len(series) == 2:
            a, b = series["original"], series["comparison"]
            if math.isclose(a, b):
                self.delta.setText("两边的汇总值相同")
            elif unit == "%":
                self.delta.setText(f"B 比 A {'高' if b > a else '低'} {abs(b-a)*100:.1f} 个百分点")
            elif a:
                self.delta.setText(f"B 比 A {'高' if b > a else '低'} {abs(b-a)/a:.1%}")
            else:
                self.delta.setText(f"B 比 A 高 {display_value(b-a, unit)}")
        else:
            self.delta.setText("仅一边有有效数据")

    def save(self):
        if not self.export.isEnabled():
            return
        filename, _ = QFileDialog.getSaveFileName(self, "导出评测图", "comparison.png", "PNG 图像 (*.png)")
        if filename:
            try:
                self.figure.savefig(filename, dpi=180)
            except (OSError, ValueError) as error:
                self.delta.setText(f"导出失败 · {error}")
            else:
                self.delta.setText(f"已导出 {Path(filename).name}")
