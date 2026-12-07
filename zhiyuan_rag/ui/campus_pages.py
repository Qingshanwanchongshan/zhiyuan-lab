"""Notice checklists and certificate-based award calculations."""

import json
from pathlib import Path
import sqlite3

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListView, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

from ..services.award_points import (
    FIELDS, calculate_award, calculate_batch_awards, format_batch_report, recognize_certificate,
)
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

    def __init__(self, service, busy, *, categories_provider=None):
        super().__init__(service, busy)
        self.categories_provider = categories_provider
        self.progress.connect(self.status.setText)
        self.checklists = CampusChecklist(service)
        self.saved = QComboBox()
        self.saved.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.saved.setPlaceholderText("暂无保存的清单")
        self.saved_profiles = QComboBox()
        self.saved_profiles.setPlaceholderText("选择常用对象/个人画像")
        self.saved_profiles.currentIndexChanged.connect(self.apply_saved_profile)
        self.save_profile_btn = QPushButton("保存画像")
        self.save_profile_btn.clicked.connect(self.save_current_profile)
        self.items = item_list()
        self.items.itemChanged.connect(self.toggle_item)
        self.items.currentRowChanged.connect(self.show_item)
        self.viewer = DocViewer()
        self.reason = QLabel(wordWrap=True, objectName="campusReason")
        self.reason.setTextFormat(Qt.TextFormat.PlainText)
        self.profile = QPlainTextEdit(placeholderText="填写可核对的对象/个人情况，例如年级、资质、已有材料、提交时间。")
        self.profile.setFixedHeight(104)
        self.generate = QPushButton("生成清单", objectName="primary")
        self.generate.clicked.connect(self.generate_list)
        self.match = QPushButton("逐项匹配")
        self.match.clicked.connect(self.match_list)
        self.export = QPushButton("导出 JSON")
        self.export.clicked.connect(self.export_list)
        self.export_ics_btn = QPushButton("导出日历 (.ics)")
        self.export_ics_btn.clicked.connect(self.export_ics)
        self.summary = QLabel(objectName="muted")
        self.saved.currentIndexChanged.connect(self.load_list)
        self.current = None
        self.profile.textChanged.connect(self.update_controls)

        input_card, inputs = card()
        inputs.addWidget(section("核查清单 · 做什么用？"))
        guide = QLabel(
            "把长篇通知、招标文件或管理制度自动拆成一条条待办项，再对照你的条件逐项核查是否满足、缺什么材料，并可导出日历。",
            objectName="muted",
        )
        guide.setWordWrap(True)
        inputs.addWidget(guide)
        inputs.addWidget(field_label("入库文档", self.documents))
        inputs.addWidget(self.documents)
        inputs.addWidget(self.generate)
        inputs.addSpacing(5)
        inputs.addWidget(field_label("已保存清单", self.saved))
        inputs.addWidget(self.saved)
        profile_row = QHBoxLayout()
        profile_row.addWidget(self.saved_profiles, 1)
        profile_row.addWidget(self.save_profile_btn)
        inputs.addWidget(field_label("对象/个人画像（可保存复用）", self.profile))
        inputs.addLayout(profile_row)
        inputs.addWidget(self.profile)
        inputs.addWidget(self.match)
        buttons = QHBoxLayout()
        for button in (self.export, self.export_ics_btn, self.stop):
            buttons.addWidget(button)
        inputs.addLayout(buttons)
        inputs.addWidget(self.status)
        inputs.addStretch()
        controls = scrollable(input_card)
        controls.setMinimumWidth(250)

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
        self.refresh_profiles()
        focus_order(self.documents, self.generate, self.saved, self.profile, self.match, self.export,
                    self.export_ics_btn, self.stop, self.items, self.viewer.text)

    def reload_workspace(self):
        self.checklists = CampusChecklist(self.service)
        self.refresh_documents()
        self.refresh_saved()
        self.refresh_profiles()

    def refresh_profiles(self):
        self.saved_profiles.blockSignals(True)
        self.saved_profiles.clear()
        self.saved_profiles.addItem("选择已保存画像…", "")
        for row in self.checklists.list_profiles():
            self.saved_profiles.addItem(row["name"], row["content"])
        self.saved_profiles.blockSignals(False)

    def apply_saved_profile(self):
        content = self.saved_profiles.currentData()
        if content:
            self.profile.setPlainText(content)

    def save_current_profile(self):
        text = self.profile.toPlainText().strip()
        if not text:
            self.status.setText("请先填写个人或对象情况")
            return
        name, ok = QInputDialog.getText(self, "保存常用画像", "画像名称（如：本科大三/项目组资质）：")
        if ok and name.strip():
            try:
                self.checklists.save_profile(name.strip(), text)
                self.refresh_profiles()
                self.status.setText(f"画像「{name.strip()}」已保存，可在其他清单直接复用")
            except Exception as exc:
                self.status.setText(str(exc))

    def update_controls(self):
        idle = super().update_controls()
        self.generate.setEnabled(idle and self.documents.currentData() is not None)
        self.match.setEnabled(idle and self.current is not None and bool(self.profile.toPlainText().strip()))
        self.export.setEnabled(idle and self.current is not None)
        self.export_ics_btn.setEnabled(idle and self.current is not None)
        for widget in (self.items, self.profile, self.saved, self.saved_profiles, self.save_profile_btn):
            widget.setEnabled(idle)

    def refresh_saved(self, key=None):
        self.saved.blockSignals(True)
        self.saved.clear()
        for row in self.checklists.list_saved():
            stale = " [源文档已更新]" if row.get("stale") else ""
            self.saved.addItem(f"{row['title']} · {row['created'][:10]}{stale}", row["id"])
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
            summary += "\n部分内容使用规则摘录，请对照原文档核对并补充。"
        if self.current and self.current.get("stale"):
            summary += "\n⚠ 源文档已更新至新版本，建议重新生成清单或核对变更。"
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
        categories = self.categories_provider() if self.categories_provider else None
        self.start(
            "generated", "正在准备文档分批提取…",
            lambda stop: self.checklists.generate(
                doc_id, stop, progress=self.progress.emit, categories=categories, allow_rule_fallback=True,
            ),
        )

    def export_ics(self):
        if self.current is None:
            return
        try:
            ics_text = self.checklists.export_ics(self.current["id"])
        except Exception as exc:
            self.status.setText(str(exc))
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出截止日期日历", f"{self.current['title']}.ics", "iCalendar (*.ics)")
        if path:
            try:
                Path(path).write_text(ics_text, encoding="utf-8")
            except OSError as exc:
                self.status.setText(str(exc))
            else:
                self.status.setText("日历文件 (.ics) 已导出，可直接导入系统/钉钉/飞书日历")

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
        self.calculate = QPushButton("单条查询计算", objectName="primary")
        self.calculate.clicked.connect(self.calculate_points)
        self.add_batch_btn = QPushButton("加入批量表")
        self.add_batch_btn.clicked.connect(self.add_to_batch)
        self.batch_entries = []
        self.last_batch_result = None
        self.batch_list = item_list()
        self.batch_list.setFixedHeight(86)
        self.batch_dedupe = QComboBox()
        self.batch_dedupe.addItem("不按项目去重", "")
        self.batch_dedupe.addItem("同赛事名称取最高分", "赛事名称")
        self.batch_dedupe.addItem("同赛事级别取最高分", "赛事级别")
        self.batch_cap = QLineEdit(placeholderText="总分封顶上限（选填）")
        self.batch_calc_btn = QPushButton("批量汇总核算")
        self.batch_calc_btn.clicked.connect(self.calculate_batch)
        self.batch_clear_btn = QPushButton("清空批量表")
        self.batch_clear_btn.clicked.connect(self.clear_batch)
        self.batch_export_md = QPushButton("导出报告 (.md)", enabled=False)
        self.batch_export_md.clicked.connect(lambda: self.export_batch("markdown"))
        self.batch_export_csv = QPushButton("导出表格 (.csv)", enabled=False)
        self.batch_export_csv.clicked.connect(lambda: self.export_batch("csv"))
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
        left_layout.addWidget(section("规则核算 · 做什么用？"))
        award_guide = QLabel(
            "上传证书/单据截图或手动填写字段，自动对照所选制度表算出精确分值，支持多条批量汇总、同项取高与封顶。",
            objectName="muted",
        )
        award_guide.setWordWrap(True)
        left_layout.addWidget(award_guide)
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
        buttons.addWidget(self.add_batch_btn)
        buttons.addWidget(self.stop)
        left_layout.addLayout(buttons)
        left_layout.addWidget(self.status)
        right, right_layout = card()
        right_layout.addWidget(section("计算结果与批量汇总"))
        banner = QFrame(objectName="campusResultPanel")
        banner_layout = QVBoxLayout(banner)
        banner_layout.setContentsMargins(14, 10, 14, 10)
        banner_layout.setSpacing(3)
        banner_layout.addWidget(self.result)
        banner_layout.addWidget(self.formula)
        right_layout.addWidget(banner)
        batch_controls = QHBoxLayout()
        batch_controls.addWidget(self.batch_dedupe)
        batch_controls.addWidget(self.batch_cap)
        batch_controls.addWidget(self.batch_calc_btn)
        batch_controls.addWidget(self.batch_clear_btn)
        right_layout.addLayout(batch_controls)
        right_layout.addWidget(self.batch_list)
        export_row = QHBoxLayout()
        export_row.addWidget(self.batch_export_md)
        export_row.addWidget(self.batch_export_csv)
        export_row.addStretch()
        right_layout.addLayout(export_row)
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

    def reload_workspace(self):
        self.clear_batch()
        self.refresh_documents()

    def refresh_documents(self):
        selected = self.documents.currentData()
        super().refresh_documents()
        if selected != self.documents.currentData():
            self.clear_result()

    def update_controls(self):
        idle = super().update_controls()
        has_doc = self.documents.currentData() is not None
        self.choose.setEnabled(idle)
        self.calculate.setEnabled(idle and has_doc)
        self.add_batch_btn.setEnabled(idle)
        self.batch_calc_btn.setEnabled(idle and has_doc and bool(self.batch_entries))
        self.batch_clear_btn.setEnabled(idle and bool(self.batch_entries))
        for field in (*self.fields.values(), self.base, self.batch_cap, self.batch_dedupe):
            field.setEnabled(idle)

    def add_to_batch(self):
        fields = {key: field.text().strip() for key, field in self.fields.items() if field.text().strip()}
        if not fields.get("奖项"):
            self.status.setText("请至少填写「奖项」后再加入批量表")
            return
        base = self.base.text().strip()
        label = fields.get("赛事名称") or f"{fields.get('赛事级别', '')}{fields.get('奖项', '')}"
        self.batch_entries.append({"label": label, "fields": fields, "base": base})
        desc = " · ".join(f"{k}:{v}" for k, v in fields.items())
        self.batch_list.addItem(f"#{len(self.batch_entries)} {label}（{desc}）")
        self.status.setText(f"已加入批量表（共 {len(self.batch_entries)} 项），可继续添加或点击「批量汇总核算」")
        self.update_controls()

    def clear_batch(self):
        self.batch_entries.clear()
        self.batch_list.clear()
        self.last_batch_result = None
        self.batch_export_md.setEnabled(False)
        self.batch_export_csv.setEnabled(False)
        self.update_controls()

    def calculate_batch(self):
        doc_id = self.documents.currentData()
        entries = list(self.batch_entries)
        dedupe_by = self.batch_dedupe.currentData() or None
        cap = self.batch_cap.text().strip() or None
        self.start(
            "batch", "正在批量核算制度总分…",
            lambda _stop: calculate_batch_awards(self.service, doc_id, entries, dedupe_by=dedupe_by, max_cap=cap),
        )

    def export_batch(self, fmt: str):
        if not self.last_batch_result:
            return
        ext = "csv" if fmt == "csv" else "md"
        filt = "CSV (*.csv)" if fmt == "csv" else "Markdown (*.md)"
        path, _ = QFileDialog.getSaveFileName(self, "导出批量核算报告", f"规则批量核算报告.{ext}", filt)
        if not path:
            return
        try:
            Path(path).write_text(format_batch_report(self.last_batch_result, fmt=fmt), encoding="utf-8-sig" if fmt == "csv" else "utf-8")
            self.status.setText(f"批量核算报告已导出至 {path}")
        except OSError as exc:
            self.status.setText(str(exc))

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
        elif kind == "batch":
            self.last_batch_result = result
            self.batch_export_md.setEnabled(True)
            self.batch_export_csv.setEnabled(True)
            self.locations = result["sources"]
            cap_note = f"（已按上限 {result['cap']} 分封顶，原始合计 {result['raw_total']} 分）" if result["capped"] else ""
            self.result.setText(f"批量核算总分：{result['final_total']} 分{cap_note}")
            lines = []
            for row in result["entries"]:
                score_s = f"{row['score']} 分" if row["score"] is not None else "待核对"
                lines.append(f"[{row['index']}] {row['label']} → {score_s}（{row['reason']}）")
            self.formula.setText("\n".join(lines))
            self.sources.clear()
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
            self.status.setText(f"已完成 {len(result['entries'])} 项批量核算，可导出 Markdown 或 CSV 报告")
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
