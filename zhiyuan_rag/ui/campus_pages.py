"""Notice checklists and certificate-based award calculations."""

import json
from pathlib import Path
import sqlite3

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListView, QListWidget,
    QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

from ..services.award_points import FIELDS, calculate_award, recognize_certificate
from ..services.campus_checklist import CampusChecklist
from ..services.qa_service import Source
from .doc_viewer import DocViewer
from .image_preview import ImagePreview
from .workers import TaskRunner


def card():
    widget = QFrame(objectName="campusCard")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(14, 13, 14, 13)
    layout.setSpacing(8)
    return widget, layout


def section(text):
    return QLabel(text, objectName="sectionTitle")


def field_label(text, buddy):
    label = QLabel(text, objectName="campusLabel")
    label.setBuddy(buddy)
    return label


def scrollable(widget):
    area = QScrollArea(objectName="campusScroll", widgetResizable=True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(widget)
    return area


def split_panels(owner, left, right, widths):
    split = QSplitter(childrenCollapsible=False)
    split.setHandleWidth(9)
    split.addWidget(left)
    split.addWidget(right)
    split.setSizes(widths)
    split.setStretchFactor(0, 0)
    split.setStretchFactor(1, 1)
    layout = QVBoxLayout(owner)
    layout.setContentsMargins(14, 12, 14, 14)
    layout.addWidget(split)


def item_list():
    result = QListWidget(objectName="campusItems", wordWrap=True)
    result.setResizeMode(QListView.ResizeMode.Adjust)
    result.setTextElideMode(Qt.TextElideMode.ElideNone)
    result.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return result


def focus_order(*widgets):
    for left, right in zip(widgets, widgets[1:]):
        QWidget.setTabOrder(left, right)


class CampusPage(QWidget):
    def __init__(self, service, busy):
        super().__init__()
        self.service = service
        self.busy = busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.ready)
        self.request = None
        self.status = QLabel(objectName="campusStatus", wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.documents = QComboBox()
        self.documents.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.documents.currentIndexChanged.connect(self.update_controls)
        self.stop = QPushButton("停止", enabled=False)
        self.stop.clicked.connect(self.runner.stop)

    def refresh_documents(self):
        previous = self.documents.currentData()
        self.documents.blockSignals(True)
        self.documents.clear()
        for key, record in self.service.store.documents.items():
            self.documents.addItem(record.title, key)
        index = self.documents.findData(previous)
        if index >= 0:
            self.documents.setCurrentIndex(index)
        self.documents.blockSignals(False)
        self.update_controls()

    def start(self, kind, note, action):
        if self.busy() or self.runner.thread is not None:
            self.status.setText("请等待其他知识库任务结束")
            return

        def job(request_id, cancelled):
            result = action(cancelled)
            yield {"request_id": request_id, "type": "stopped" if cancelled.is_set() else kind, "result": result}

        self.status.setToolTip("")
        self.status.setText(note)
        self.request = self.runner.start(job)
        self.update_controls()

    def on_event(self, event):
        if event["request_id"] != self.request:
            return
        if event["type"] == "error":
            self.status.setText(event["text"].partition("\n")[0] or "任务失败")
            self.status.setToolTip(event["text"])
        elif event["type"] == "stopped":
            self.status.setText("任务已停止")
        else:
            self.show_result(event["type"], event["result"])

    def ready(self):
        self.update_controls()

    def update_controls(self):
        idle = self.runner.thread is None
        self.documents.setEnabled(idle)
        self.stop.setEnabled(not idle)
        return idle


class ChecklistPage(CampusPage):
    progress = Signal(str)
    status_colors = {"已满足": "#176451", "不匹配": "#97393c", "需要补充信息": "#825117"}

    def __init__(self, service, busy):
        super().__init__(service, busy)
        self.progress.connect(self.status.setText)
        self.checklists = CampusChecklist(service)
        self.saved = QComboBox()
        self.saved.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.saved.setPlaceholderText("暂无保存的清单")
        self.items = item_list()
        self.items.itemChanged.connect(self.toggle_item)
        self.items.currentRowChanged.connect(self.show_item)
        self.viewer = DocViewer()
        self.reason = QLabel(wordWrap=True, objectName="campusReason")
        self.reason.setTextFormat(Qt.TextFormat.PlainText)
        self.profile = QPlainTextEdit(placeholderText="填写可核对的个人情况，例如年级、已有材料、提交时间。")
        self.profile.setFixedHeight(104)
        self.generate = QPushButton("生成清单", objectName="primary")
        self.generate.clicked.connect(self.generate_list)
        self.match = QPushButton("逐项匹配")
        self.match.clicked.connect(self.match_list)
        self.export = QPushButton("导出清单")
        self.export.clicked.connect(self.export_list)
        self.summary = QLabel(objectName="muted")
        self.saved.currentIndexChanged.connect(self.load_list)
        self.current = None
        self.profile.textChanged.connect(self.update_controls)

        input_card, inputs = card()
        inputs.addWidget(section("选择通知"))
        inputs.addWidget(field_label("入库通知", self.documents))
        inputs.addWidget(self.documents)
        inputs.addWidget(self.generate)
        inputs.addSpacing(5)
        inputs.addWidget(field_label("已保存清单", self.saved))
        inputs.addWidget(self.saved)
        inputs.addWidget(field_label("个人情况", self.profile))
        inputs.addWidget(self.profile)
        inputs.addWidget(self.match)
        buttons = QHBoxLayout()
        for button in (self.export, self.stop):
            buttons.addWidget(button)
        inputs.addLayout(buttons)
        inputs.addWidget(self.status)
        inputs.addStretch()
        controls = scrollable(input_card)
        controls.setMinimumWidth(235)

        list_card, list_layout = card()
        list_layout.addWidget(section("清单事项"))
        list_layout.addWidget(self.summary)
        list_layout.addWidget(self.items, 1)
        details, detail_layout = card()
        detail_layout.addWidget(section("事项依据"))
        detail_layout.addWidget(self.reason)
        detail_layout.addWidget(self.viewer, 1)
        panes = QSplitter(childrenCollapsible=False)
        panes.setHandleWidth(9)
        panes.addWidget(list_card)
        panes.addWidget(details)
        panes.setSizes([365, 480])
        split_panels(self, controls, panes, [300, 850])
        self.status.setText("选择已入库的申报通知，生成办理清单。")
        self.refresh_documents()
        self.refresh_saved()
        focus_order(self.documents, self.generate, self.saved, self.profile, self.match, self.export,
                    self.stop, self.items, self.viewer.text)

    def update_controls(self):
        idle = super().update_controls()
        self.generate.setEnabled(idle and self.documents.currentData() is not None)
        self.match.setEnabled(idle and self.current is not None and bool(self.profile.toPlainText().strip()))
        self.export.setEnabled(idle and self.current is not None)
        for widget in (self.items, self.profile, self.saved):
            widget.setEnabled(idle)

    def refresh_saved(self, key=None):
        self.saved.blockSignals(True)
        self.saved.clear()
        for row in self.checklists.list_saved():
            self.saved.addItem(f"{row['title']} · {row['created'][:10]}", row["id"])
        index = self.saved.findData(key) if key else -1
        if index >= 0:
            self.saved.setCurrentIndex(index)
        self.saved.blockSignals(False)
        self.load_list()

    def load_list(self):
        key = self.saved.currentData()
        self.current = self.checklists.load(key) if key else None
        self.items.blockSignals(True)
        self.items.clear()
        for data in self.current["items"] if self.current else ():
            match = data.get("match", {})
            status = match.get("status", "待匹配")
            item = QListWidgetItem(f"{data['category']} · {status}\n{data['task']}")
            item.setForeground(QColor(self.status_colors.get(status, "#29464b")))
            item.setToolTip(data["task"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if data["done"] else Qt.CheckState.Unchecked)
            self.items.addItem(item)
        self.items.blockSignals(False)
        self.update_summary()
        self.profile.setPlainText(self.current["profile"] if self.current else "")
        if self.items.count():
            self.items.setCurrentRow(0)
        else:
            self.show_item(-1)
        self.update_controls()

    def toggle_item(self, item):
        index = self.items.row(item)
        done = item.checkState() == Qt.CheckState.Checked
        try:
            self.checklists.set_done(self.current["id"], index, done)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status.setText(str(exc))
            self.load_list()
        else:
            self.current["items"][index]["done"] = done
            self.update_summary()

    def update_summary(self):
        items = self.current["items"] if self.current else []
        summary = (f"已勾选 {sum(item['done'] for item in items)} / {len(items)} 项"
                   if items else "生成清单后可逐项勾选")
        if self.current and self.current["review_required"]:
            summary += "\n部分内容使用规则摘录，请对照原通知核对并补充。"
        self.summary.setText(summary)

    def show_item(self, index):
        if index < 0 or self.current is None:
            self.viewer.clear_source()
            self.viewer.text.setPlaceholderText("选择一项清单事项，查看对应的原文和匹配理由。")
            self.reason.clear()
            self.reason.hide()
            return
        item = self.current["items"][index]
        match = item.get("match", {})
        reason = match.get("reason", "填写个人情况后可以逐项匹配。")
        quote = match.get("user_quote")
        self.reason.setText(f"{reason}\n填写依据 · {quote}" if quote else reason)
        self.reason.show()
        self.viewer.show_source(Source(**item["source"]))

    def generate_list(self):
        doc_id = self.documents.currentData()
        self.start("generated", "正在准备通知分批提取…",
                   lambda stop: self.checklists.generate(doc_id, stop, progress=self.progress.emit))

    def match_list(self):
        key = self.current["id"]
        profile = self.profile.toPlainText()
        self.start("matched", "正在逐项核对个人情况…", lambda stop: self.checklists.match(key, profile, stop))

    def show_result(self, kind, key):
        self.refresh_saved(key)
        self.status.setText("清单已保存，勾选进度会自动保存。" if kind == "generated" else "逐项匹配结果已保存。")

    def export_list(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出清单与已填写的个人情况", "办事清单.json", "JSON (*.json)")
        if path:
            try:
                Path(path).write_text(json.dumps(self.current, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                self.status.setText(str(exc))
            else:
                self.status.setText("清单已导出")


class AwardPage(CampusPage):
    def __init__(self, service, busy):
        super().__init__(service, busy)
        self.image = ImagePreview(max_preview_height=142)
        self.filename = QLabel("支持 PNG、JPEG、WebP", wordWrap=True, objectName="muted")
        self.filename.setTextFormat(Qt.TextFormat.PlainText)
        self.choose = QPushButton("上传获奖截图")
        self.choose.clicked.connect(self.read_image)
        self.calculate = QPushButton("查询制度并计算", objectName="primary")
        self.calculate.clicked.connect(self.calculate_points)
        self.fields = {key: QLineEdit() for key in FIELDS}
        for key, hint in {"赛事名称": "如校园创新竞赛", "赛事级别": "如校级", "奖项": "如一等奖",
                          "日期": "如 2026-11-20", "团队人数": "如 3", "个人排名": "如 2"}.items():
            self.fields[key].setPlaceholderText(hint)
        self.base = QLineEdit(placeholderText="制度未列基础分时填写")
        self.recognized = QPlainTextEdit(readOnly=True, placeholderText="识别原文和看不清的内容")
        self.recognized.setFixedHeight(95)
        self.recognized.hide()
        self.ocr_toggle = QPushButton("识别原文", checkable=True)
        self.ocr_toggle.toggled.connect(self.recognized.setVisible)
        self.ocr_toggle.hide()
        self.result = QLabel(wordWrap=True, objectName="campusScore")
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        self.formula = QLabel(wordWrap=True, objectName="campusFormula")
        self.formula.setTextFormat(Qt.TextFormat.PlainText)
        self.sources = item_list()
        self.sources.setFixedHeight(57)
        self.sources.currentItemChanged.connect(self.show_source)
        self.viewer = DocViewer()
        self.locations = []

        left, left_layout = card()
        left.setMinimumWidth(310)
        left_layout.addWidget(section("获奖信息"))
        fields_panel = QWidget(objectName="campusFields")
        fields_layout = QVBoxLayout(fields_panel)
        fields_layout.setContentsMargins(0, 0, 4, 0)
        fields_layout.setSpacing(7)
        upload = QHBoxLayout()
        upload.addWidget(self.choose)
        upload.addWidget(self.ocr_toggle)
        upload.addStretch()
        fields_layout.addLayout(upload)
        fields_layout.addWidget(self.filename)
        fields_layout.addWidget(self.image)
        fields_layout.addWidget(self.recognized)
        form = QGridLayout(horizontalSpacing=10, verticalSpacing=7)
        for index, (key, field) in enumerate(self.fields.items()):
            cell = QVBoxLayout()
            cell.setSpacing(3)
            cell.addWidget(field_label(key, field))
            cell.addWidget(field)
            form.addLayout(cell, index // 2, index % 2)
        form.setColumnStretch(0, 1)
        form.setColumnStretch(1, 1)
        fields_layout.addLayout(form)
        fields_layout.addWidget(field_label("补充基础分（选填）", self.base))
        fields_layout.addWidget(self.base)
        fields_layout.addStretch()
        left_layout.addWidget(scrollable(fields_panel), 1)
        left_layout.addWidget(field_label("加分制度", self.documents))
        left_layout.addWidget(self.documents)
        buttons = QHBoxLayout()
        buttons.addWidget(self.calculate)
        buttons.addWidget(self.stop)
        left_layout.addLayout(buttons)
        left_layout.addWidget(self.status)
        right, right_layout = card()
        right_layout.addWidget(section("计算结果"))
        banner = QFrame(objectName="campusResultPanel")
        banner_layout = QVBoxLayout(banner)
        banner_layout.setContentsMargins(14, 10, 14, 10)
        banner_layout.setSpacing(3)
        banner_layout.addWidget(self.result)
        banner_layout.addWidget(self.formula)
        right_layout.addWidget(banner)
        right_layout.addWidget(section("制度依据"))
        right_layout.addWidget(self.sources)
        right_layout.addWidget(self.viewer, 1)
        split_panels(self, left, right, [420, 700])
        self.clear_result()
        self.status.setText("上传截图或手动填写，再选择已入库的加分制度。")
        self.refresh_documents()
        self.documents.currentIndexChanged.connect(self.clear_result)
        for field in (*self.fields.values(), self.base):
            field.textEdited.connect(self.clear_result)
        focus_order(self.choose, self.ocr_toggle, self.image.button, self.recognized, *self.fields.values(),
                    self.base, self.documents, self.calculate, self.stop, self.sources, self.viewer.text)

    def refresh_documents(self):
        selected = self.documents.currentData()
        super().refresh_documents()
        if selected != self.documents.currentData():
            self.clear_result()

    def update_controls(self):
        idle = super().update_controls()
        self.choose.setEnabled(idle)
        self.calculate.setEnabled(idle and self.documents.currentData() is not None)
        for field in (*self.fields.values(), self.base):
            field.setEnabled(idle)

    def clear_result(self):
        self.locations = []
        self.sources.clear()
        self.viewer.clear_source()
        self.viewer.text.setPlaceholderText("计算后点击制度依据，查看对应原文。")
        self.result.setText("等待计算")
        self.formula.setText("核对获奖信息后，点击「查询制度并计算」。")
        self.sources.hide()

    def read_image(self):
        if self.busy():
            self.status.setText("请等待其他知识库任务结束")
            return
        filename, _ = QFileDialog.getOpenFileName(self, "上传获奖截图", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if not filename:
            return
        path = Path(filename)
        self.clear_result()
        self.image.show_image(None)
        self.ocr_toggle.setChecked(False)
        self.ocr_toggle.hide()
        self.recognized.clear()
        for field in self.fields.values():
            field.clear()
        self.base.clear()
        self.filename.setText(path.name)
        self.start("image", "正在识别获奖截图…",
                   lambda stop: recognize_certificate(path, stop, text_backend=self.service.backend))

    def calculate_points(self):
        doc_id = self.documents.currentData()
        fields = {key: field.text().strip() for key, field in self.fields.items()}
        base = self.base.text().strip()
        if not self.busy():
            self.clear_result()
        self.start("score", "正在查找制度里的加分规则…", lambda stop: calculate_award(self.service, doc_id, fields, base))

    def show_result(self, kind, result):
        if kind == "image":
            png, fields, text, uncertain = result
            self.image.show_image(png)
            self.recognized.setPlainText(text + (f"\n\n待核对 · {uncertain}" if uncertain else ""))
            self.ocr_toggle.show()
            for key, field in self.fields.items():
                field.setText(fields.get(key, ""))
            self.status.setText("核对识别字段，补齐必要信息后查询制度。")
        else:
            answer, self.locations = result
            title, _, formula = answer.partition("\n")
            self.result.setText(title if formula else "暂无法计算")
            self.formula.setText(formula or answer)
            for index, source in enumerate(self.locations, 1):
                page = f"第 {source.page} 页" if source.page else "文档正文"
                label = " · ".join(part for part in (page, source.section, source.row_label) if part)
                item = QListWidgetItem(f"[{index}] {label}\n{source.title}")
                item.setToolTip(source.title)
                self.sources.addItem(item)
            if self.locations:
                self.sources.setFixedHeight(57 if len(self.locations) == 1 else 107)
                self.sources.show()
                self.sources.setCurrentRow(0)
            self.status.setText("查询完成")

    def show_source(self, item):
        if item is not None:
            self.viewer.show_source(self.locations[self.sources.row(item)])
