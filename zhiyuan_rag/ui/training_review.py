"""Training logs and saved answer comparison inside the Zhiyuan workspace."""

import json
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit, QStackedWidget,
    QPushButton, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from lab_data import Config, merge_answers, read_jsonl, read_training, summarize


def panel():
    widget = QWidget(objectName="panel")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    return widget, layout


def item(text, color=None):
    entry = QTableWidgetItem(str(text))
    if color:
        entry.setForeground(QColor(color))
    return entry


def table(headers):
    result = QTableWidget(0, len(headers))
    result.setHorizontalHeaderLabels(headers)
    result.verticalHeader().hide()
    result.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    result.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    result.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    result.setAlternatingRowColors(True)
    result.setWordWrap(False)
    result.verticalHeader().setDefaultSectionSize(31)
    return result


def readout(height):
    view = QPlainTextEdit(readOnly=True, objectName="sourceText")
    view.setMaximumHeight(height)
    view.setMinimumHeight(46)
    return view


class LossChart(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(235)
        self.setAccessibleName("单步损失和最近 25 步均值")
        self.steps = []

    def set_steps(self, steps):
        self.steps = steps
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        plot = QRectF(49, 21, max(1, self.width() - 67), max(1, self.height() - 59))
        painter.fillRect(self.rect(), QColor("#ffffff"))
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        if not self.steps:
            painter.setPen(QColor("#536a73"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无训练日志")
            return
        peak = max(value for _, _, value in self.steps) * 1.06 or 1.0
        end = self.steps[-1][0]
        for i in range(5):
            height = plot.bottom() - plot.height() * i / 4
            painter.setPen(QColor("#e0eaea"))
            painter.drawLine(QPointF(plot.left(), height), QPointF(plot.right(), height))
            painter.setPen(QColor("#536a73"))
            painter.drawText(QRectF(0, height - 10, 42, 20), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             f"{peak * i / 4:.2f}")
        for index in range(5):
            step = round(end * index / 4)
            x = plot.left() + plot.width() * index / 4
            if index == 4:
                label = QRectF(x - 35, plot.bottom() + 4, 35, 24)
                align = Qt.AlignmentFlag.AlignRight
            else:
                label = QRectF(x - 24, plot.bottom() + 4, 49, 24)
                align = Qt.AlignmentFlag.AlignHCenter
            painter.drawText(label, align, f"{step}")
        painter.drawText(QRectF(plot.left(), plot.bottom() + 19, plot.width(), 20), Qt.AlignmentFlag.AlignHCenter, "训练步")

        def position(step, value):
            return QPointF(plot.left() + plot.width() * step / end,
                           plot.bottom() - plot.height() * value / peak)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(66, 134, 151, 88))
        for step, _, value in self.steps:
            painter.drawEllipse(position(step, value), 2.0, 2.0)
        values = [value for _, _, value in self.steps]
        running_sum = 0.0
        line = QPainterPath()
        for i, value in enumerate(values):
            running_sum += value
            if i >= 25:
                running_sum -= values[i - 25]
            if i >= 24:
                point = position(self.steps[i][0], running_sum / 25)
                line.moveTo(point) if i == 24 else line.lineTo(point)
        painter.setPen(QPen(QColor("#16756e"), 2.3))
        painter.drawPath(line)


class TrainingReviewPage(QWidget):
    def __init__(self, root: Path):
        super().__init__()
        self.setObjectName("trainingReview")
        self.root = root
        self.results = root / "artifacts" / "current"
        self.validation_path = None
        self.rows = []
        self.visible_rows = []
        self.status_label = QLabel(objectName="muted")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_signature = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 12, 20, 15)
        layout.setSpacing(9)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("评测数据", objectName="sectionTitle"))
        heading.addStretch()
        choose_results = QPushButton("选择结果")
        choose_results.clicked.connect(self.choose_results)
        heading.addWidget(choose_results)
        open_results = QPushButton("打开结果目录")
        open_results.clicked.connect(self.open_results)
        heading.addWidget(open_results)
        reload_button = QPushButton("刷新")
        reload_button.clicked.connect(self.refresh_now)
        heading.addWidget(reload_button)
        layout.addLayout(heading)
        layout.addWidget(self.status_label)
        self.tabs = QTabWidget()
        self.answer_view = QStackedWidget()
        empty, empty_layout = panel()
        empty.setObjectName("reviewEmpty")
        empty_layout.setContentsMargins(36, 32, 36, 32)
        empty_layout.addStretch()
        empty_title = QLabel("载入验证题集", objectName="reviewEmptyTitle")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(empty_title)
        self.empty_hint = QLabel(objectName="muted")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_hint)
        choose_validation = QPushButton("选择题集", objectName="primary")
        choose_validation.clicked.connect(self.choose_validation)
        empty_layout.addWidget(choose_validation, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_layout.addStretch()
        self.answer_view.addWidget(empty)
        self.answer_view.addWidget(self.build_answers())
        self.tabs.addTab(self.answer_view, "实答对比")
        self.tabs.addTab(self.build_losses(), "训练曲线与验证 loss")
        layout.addWidget(self.tabs, 1)
        self.refresh_now()
        self.timer = QTimer(self)
        self.timer.setInterval(4000)
        self.timer.timeout.connect(self.refresh_answers)
        self.timer.start()

    def build_answers(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(8)
        self.metrics = {}
        cards = QHBoxLayout()
        for version, color in (("300", "#176c64"), ("500", "#256d88")):
            card, box = panel()
            title = QLabel(f"{version} 条版", objectName="sectionTitle")
            title.setStyleSheet(f"color: {color}")
            counts = QLabel("等待评测")
            counts.setStyleSheet("font-size: 17px; font-weight: 700")
            detail = QLabel(objectName="muted")
            box.addWidget(title)
            box.addWidget(counts)
            box.addWidget(detail)
            self.metrics[version] = (counts, detail)
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        split = QSplitter(Qt.Orientation.Horizontal)
        questions, left = panel()
        top = QHBoxLayout()
        top.addWidget(QLabel("验证题", objectName="sectionTitle"))
        top.addStretch()
        self.filter = QComboBox()
        self.filter.addItems(("全部", "已完成对比", "两版通过情况不同", "有依据", "依据不足", "待评测"))
        self.filter.currentIndexChanged.connect(self.populate_table)
        top.addWidget(self.filter)
        left.addLayout(top)
        self.questions = table(("问题", "类型", "300 条", "500 条"))
        headers = self.questions.horizontalHeader()
        headers.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for i in (1, 2, 3):
            headers.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self.questions.itemSelectionChanged.connect(self.display_selected)
        left.addWidget(self.questions, 1)
        split.addWidget(questions)

        detail, right = panel()
        self.question = QLabel("选择一道验证题", objectName="questionTitle")
        self.question.setTextFormat(Qt.TextFormat.PlainText)
        self.question.setWordWrap(True)
        right.addWidget(self.question)
        self.reference = QLabel(objectName="muted")
        self.reference.setTextFormat(Qt.TextFormat.PlainText)
        self.reference.setWordWrap(True)
        self.reference.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right.addWidget(self.reference)
        right.addWidget(QLabel("提供给模型的原文"))
        self.evidence = readout(105)
        right.addWidget(self.evidence, 1)
        grid = QGridLayout()
        self.answers = {}
        for column, version in enumerate(("300", "500")):
            title = QLabel(f"{version} 条版回答", objectName="sectionTitle")
            feedback = QLabel(objectName="muted")
            answer = readout(240)
            grid.addWidget(title, 0, column)
            grid.addWidget(feedback, 1, column)
            grid.addWidget(answer, 2, column)
            self.answers[version] = (feedback, answer)
        right.addLayout(grid, 2)
        split.addWidget(detail)
        split.setSizes([440, 590])
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        foot = QLabel("先按规则评分，人工复核结论优先。可点选题目查看原文和回答。", objectName="muted")
        layout.addWidget(foot)
        return view

    def build_losses(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(8)
        graph, box = panel()
        control = QHBoxLayout()
        control.addWidget(QLabel("训练损失", objectName="sectionTitle"))
        self.stage = QComboBox()
        for name in ("100", "300", "500"):
            self.stage.addItem(f"{name} 条", name)
        self.stage.setCurrentIndex(2)
        self.stage.currentIndexChanged.connect(self.paint_stage)
        control.addWidget(self.stage)
        control.addStretch()
        control.addWidget(QLabel("散点  ·  单步 loss       实线  ·  25 步均值", objectName="muted"))
        box.addLayout(control)
        self.loss_meta = QLabel(objectName="muted")
        box.addWidget(self.loss_meta)
        self.loss_chart = LossChart()
        box.addWidget(self.loss_chart, 1)
        layout.addWidget(graph, 2)
        validation, box = panel()
        box.addWidget(QLabel("独立验证集损失", objectName="sectionTitle"))
        self.loss_table = table(("模型", "全部题目", "有依据题", "依据不足题"))
        self.loss_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.loss_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.loss_table.setMinimumHeight(158)
        box.addWidget(self.loss_table)
        box.addWidget(QLabel("给定标准答案计算交叉熵。实答通过数在「实答对比」中查看。", objectName="muted"))
        layout.addWidget(validation, 1)
        return view

    def open_results(self):
        directory = self.results if self.results.is_dir() else self.results.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def choose_results(self):
        directory = QFileDialog.getExistingDirectory(self, "选择包含 answers.jsonl 的评测目录", str(self.results.parent))
        if directory:
            self.results = Path(directory)
            self.refresh_now()

    def choose_validation(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择验证题集", str(self.root), "JSONL (*.jsonl)")
        if file:
            self.validation_path = Path(file)
            self.refresh_now()

    def refresh_now(self):
        self.status_signature = None
        self.refresh_answers()
        self.paint_stage()
        try:
            config = Config(self.root / "config.json")
            scores = json.loads(config.validation_loss.read_text(encoding="utf-8"))["validation"]
            self.loss_table.setRowCount(len(scores))
            for i, (name, values) in enumerate(scores.items()):
                self.loss_table.setItem(i, 0, item("原模型" if name == "base" else f"{name} 条版"))
                for column, key in enumerate(("mean_per_example", "answerable", "unanswerable"), 1):
                    self.loss_table.setItem(i, column, item(f"{values[key]:.3f}"))
        except (OSError, ValueError, KeyError):
            self.loss_table.setRowCount(0)

    def refresh_answers(self):
        try:
            answers = self.results / "answers.jsonl"
            status_file = self.results / "status.json"
            reviews_file = self.results / "reviews.jsonl"
            validation = self.validation_path or Config(self.root / "config.json").validation
            signature = tuple((path.stat().st_mtime_ns, path.stat().st_size) if path.exists() else None
                              for path in (validation, answers, status_file, reviews_file))
            if signature == self.status_signature:
                return
            questions = read_jsonl(validation)
            if not questions:
                self.show_empty("题集中没有记录，请选择包含验证题的 JSONL 文件。")
                self.status_signature = signature
                return
            saved = read_jsonl(answers, allow_partial=True) if answers.exists() else []
            reviews = read_jsonl(reviews_file) if reviews_file.exists() else []
            state = json.loads(status_file.read_text(encoding="utf-8")) if status_file.exists() else {}
            self.rows = merge_answers(questions, saved, reviews)
            completed = sum(len(row["outcomes"]) == 2 for row in self.rows)
            status = {"running": "正在生成", "complete": "评测完成", "stopped": "评测中断"}.get(state.get("state"), "待评测")
            self.status_label.setText(f"{status}　｜　已配对 {completed} / {len(questions)} 题　｜　两版都读取同一段验证原文")
            self.status_label.setToolTip(state.get("message", ""))
            for version, (counts, detail) in self.metrics.items():
                values = summarize(self.rows, version)
                counts.setText(f"通过 {values['answerable'] + values['unanswerable']} / {values['total']}"
                               if values["total"] else "等待评测")
                reviewed = f"　·　人工复核 {values['reviewed']} 题" if values["reviewed"] else ""
                detail.setText(f"答案及引用 {values['answerable']}/{values['answerable_total']}　·　"
                               f"正确拒答 {values['unanswerable']}/{values['unanswerable_total']}{reviewed}")
            self.populate_table()
            self.status_signature = signature
            self.answer_view.setCurrentIndex(1)
        except FileNotFoundError:
            self.show_empty("当前工作区没有找到验证题集。载入题集后，可查看逐题原文与回答对比。")
        except (OSError, ValueError, KeyError) as error:
            self.show_empty("评测数据读取失败。请确认题集和结果目录中的 JSONL 文件可以读取。", str(error))

    def show_empty(self, hint, detail=""):
        self.rows = []
        self.visible_rows = []
        self.status_signature = None
        self.status_label.setText("暂无可展示的验证结果")
        self.status_label.setToolTip(detail)
        self.empty_hint.setText(hint)
        self.answer_view.setCurrentIndex(0)

    def populate_table(self):
        selected = self.questions.currentRow()
        previous_id = self.visible_rows[selected]["id"] if 0 <= selected < len(self.visible_rows) else None
        mode = self.filter.currentIndex()

        def accept(row):
            outcomes = row["outcomes"]
            if mode == 1:
                return len(outcomes) == 2
            if mode == 2:
                return len(outcomes) == 2 and outcomes["300"]["pass"] != outcomes["500"]["pass"]
            if mode in (3, 4):
                return row["answerable"] == (mode == 3)
            if mode == 5:
                return len(outcomes) < 2
            return True

        self.visible_rows = [row for row in self.rows if accept(row)]
        self.questions.blockSignals(True)
        self.questions.setRowCount(len(self.visible_rows))
        to_select = 0
        for index, row in enumerate(self.visible_rows):
            self.questions.setItem(index, 0, item(row["question"]))
            self.questions.setItem(index, 1, item("有依据" if row["answerable"] else "依据不足", "#587079"))
            for col, version in enumerate(("300", "500"), 2):
                outcome = row["outcomes"].get(version)
                text, color = ("待评测", "#687a80") if outcome is None else (
                    ("通过", "#126c5b") if outcome["pass"] else ("复核", "#a2532b"))
                self.questions.setItem(index, col, item(text, color))
            if row["id"] == previous_id:
                to_select = index
        if self.visible_rows:
            self.questions.selectRow(to_select)
        self.questions.blockSignals(False)
        self.display_selected()

    def display_selected(self):
        index = self.questions.currentRow()
        if not 0 <= index < len(self.visible_rows):
            self.question.setText("没有符合条件的题目")
            self.reference.clear()
            self.evidence.clear()
            for feedback, answer in self.answers.values():
                feedback.clear()
                feedback.setToolTip("")
                answer.clear()
            return
        row = self.visible_rows[index]
        self.question.setText(row["question"])
        self.reference.setText(f"参考答案　{row['messages'][-1]['content']}")
        self.evidence.setPlainText(row["messages"][1]["content"].partition("\n\n资料：\n")[2])
        for version, (feedback, answer) in self.answers.items():
            outcome = row["outcomes"].get(version)
            feedback.setText(outcome["detail"] if outcome else "待评测")
            feedback.setToolTip(outcome.get("review_note", "") if outcome else "")
            answer.setPlainText(outcome["answer"] if outcome else "")

    def paint_stage(self):
        try:
            data = read_training(Config(self.root / "config.json"), self.stage.currentData())
            self.loss_chart.set_steps(data["steps"])
            self.loss_meta.setText(f"{len(data['steps'])} 步　·　平均 {data['mean']:.3f}　·　"
                                   f"末 25 步均值 {data['last25']:.3f}　·　最长 {data['max_tokens']} token")
        except (OSError, ValueError, KeyError) as error:
            self.loss_chart.set_steps([])
            self.loss_meta.setText("当前阶段暂无训练日志")
            self.loss_meta.setToolTip(str(error))
