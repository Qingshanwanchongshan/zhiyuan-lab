"""Document organization, recognition review, comparison, tables and checklists."""

import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTabWidget,
    QTableWidget, QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget,
)

from ..services.document_tools import DocumentTools, calculate, compare_table_rows, csv_text, numeric
from ..services.qa_service import Source
from .doc_viewer import DocViewer
from .workers import TaskRunner


class DocumentToolsPage(QWidget):
    documents_changed = Signal()
    workspace_requested = Signal(str)

    def __init__(self, service, busy):
        super().__init__()
        self.service = service
        self.tools = DocumentTools(service)
        self.busy = busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.request = None
        self.report = ""
        self.block_revision = None
        self.result_rows = []
        layout = QVBoxLayout(self)
        self.status = QLabel("选择文档后，可切换分析工具", objectName="muted")
        row = QHBoxLayout()
        self.document = QComboBox()
        self.document.currentIndexChanged.connect(self.load_document)
        self.refresh_button = QPushButton("刷新文档")
        self.refresh_button.clicked.connect(self.refresh)
        self.stop_button = QPushButton("停止")
        self.stop_button.clicked.connect(self.runner.stop)
        self.stop_button.setEnabled(False)
        row.addWidget(self.document, 1)
        row.addWidget(self.refresh_button)
        row.addWidget(self.stop_button)
        layout.addLayout(row)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.status)
        self._catalog_page()
        self._review_page()
        self._compare_page()
        self._table_page()
        self._cross_table_page()
        self._analysis_page()
        self._backup_page()
        self.refresh()

    def _page(self, name):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.tabs.addTab(page, name)
        return layout

    def _button(self, text, callback, layout):
        button = QPushButton(text)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def _catalog_page(self):
        layout = self._page("分类与搜索")
        self.search = QLineEdit(placeholderText="搜索正文、标题、标签、日期和来源，空格分隔多个关键词")
        self.search.textChanged.connect(self.search_catalog)
        self.folder_filter = QLineEdit(placeholderText="筛选文件夹")
        self.folder_filter.textChanged.connect(self.search_catalog)
        self.kind_filter = QComboBox()
        self.kind_filter.addItems(["所有格式", "pdf", "docx", "md", "txt", "png", "jpg", "jpeg", "webp"])
        self.kind_filter.currentIndexChanged.connect(self.search_catalog)
        row = QHBoxLayout()
        for widget in (self.search, self.folder_filter, self.kind_filter):
            row.addWidget(widget)
        layout.addLayout(row)
        self.catalog = QListWidget()
        self.catalog.itemClicked.connect(self.select_catalog)
        splitter = QSplitter()
        splitter.addWidget(self.catalog)
        details = QWidget(objectName="panel")
        details.setMinimumWidth(290)
        details.setMaximumWidth(360)
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(20, 22, 20, 20)
        details_layout.setSpacing(18)
        details_layout.addWidget(QLabel("文档信息", objectName="sectionTitle"))
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setVerticalSpacing(10)
        self.metadata_fields = {}
        for key, label in (("folder", "文件夹"), ("tags", "标签"), ("published", "发布日期 YYYY-MM-DD"),
                           ("source", "来源"), ("notes", "备注")):
            field = QLineEdit()
            self.metadata_fields[key] = field
            form.addRow(label, field)
        details_layout.addLayout(form)
        details_layout.addStretch()
        save = self._button("保存文档信息", self.save_metadata, details_layout)
        save.setObjectName("primary")
        self._button("查找正文相似文档", self.find_similar, details_layout)
        splitter.addWidget(details)
        splitter.setSizes([780, 320])
        layout.addWidget(splitter, 1)

    def _review_page(self):
        layout = self._page("扫描件纠错")
        hint = QLabel(
            "用途：仅当导入扫描版 PDF 或图片出现文字识别错字时，可在此手工修正并重新索引；普通电子文档无需核对。",
            objectName="muted",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.blocks = QComboBox()
        self.blocks.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.blocks.setMinimumContentsLength(12)
        self.blocks.currentIndexChanged.connect(self.load_block)
        actions = QHBoxLayout()
        actions.addWidget(self.blocks, 1)
        save_btn = self._button("保存修改并更新索引", self.correct_block, actions)
        save_btn.setObjectName("primary")
        save_btn.setMinimumWidth(148)
        layout.addLayout(actions)
        splitter = QSplitter()
        self.block_text = QPlainTextEdit()
        self.viewer = DocViewer()
        splitter.addWidget(self.block_text)
        splitter.addWidget(self.viewer)
        layout.addWidget(splitter, 1)

    def _compare_page(self):
        layout = self._page("版本对比")
        self.old_revision = QComboBox()
        self.new_revision = QComboBox()
        selections = QHBoxLayout()
        selections.addWidget(QLabel("旧版"))
        selections.addWidget(self.old_revision, 1)
        selections.addWidget(QLabel("新版"))
        selections.addWidget(self.new_revision, 1)
        self._button("开始对比", self.compare, selections).setObjectName("primary")
        self._button("导出报告", self.export_comparison, selections)
        layout.addLayout(selections)
        self.comparison = QPlainTextEdit(readOnly=True)
        self.comparison.hide()
        self.comparison_count = QLabel("选择两版文件后查看变化", objectName="muted")
        layout.addWidget(self.comparison_count)
        columns = QSplitter()
        self.before_text = QPlainTextEdit(readOnly=True)
        self.before_text.setPlaceholderText("旧版内容")
        self.after_text = QPlainTextEdit(readOnly=True)
        self.after_text.setPlaceholderText("新版内容")
        columns.addWidget(self.before_text)
        columns.addWidget(self.after_text)
        layout.addWidget(columns, 1)

    def _table_page(self):
        layout = self._page("表格分析")
        self.tables = QComboBox()
        self.tables.currentIndexChanged.connect(self.load_table)
        self.table_filter = QLineEdit(placeholderText="按行内容筛选表格")
        self.table_filter.textChanged.connect(self.filter_table)
        toolbar = QHBoxLayout()
        toolbar.addWidget(self.tables, 1)
        toolbar.addWidget(self.table_filter, 1)
        self._button("导出 CSV", self.export_table, toolbar)
        layout.addLayout(toolbar)
        self.table = QTableWidget()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.column = QComboBox()
        row.addWidget(self.column)
        self._button("汇总当前筛选行", self.summarize_column, row)
        row.addStretch()
        layout.addLayout(row)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        row = QHBoxLayout()
        self.expression = QLineEdit(placeholderText="输入算式，例如 10 * 0.8 / 3")
        row.addWidget(self.expression)
        self._button("计算", self.calculate, row)
        layout.addLayout(row)

    def _checklist_page(self):
        layout = self._page("办事清单")
        hint = QLabel("生成事项请结合原文核对，勾选进度会自动保存。", objectName="muted")
        layout.addWidget(hint)
        self.saved_checklists = QComboBox()
        self.saved_checklists.currentIndexChanged.connect(self.load_checklist)
        toolbar = QHBoxLayout()
        toolbar.addWidget(self.saved_checklists, 1)
        self._button("生成清单", self.generate_checklist, toolbar).setObjectName("primary")
        self._button("导出清单", self.export_checklist, toolbar)
        layout.addLayout(toolbar)
        self.checklist = QListWidget()
        self.checklist.itemChanged.connect(self.toggle_item)
        self.checklist.currentItemChanged.connect(self.show_check_evidence)
        self.check_evidence = QTextBrowser()
        self.check_evidence.setPlaceholderText("选择清单事项，查看对应的原文依据。")
        split = QSplitter()
        split.addWidget(self.checklist)
        split.addWidget(self.check_evidence)
        split.setSizes([550, 450])
        layout.addWidget(split, 1)

    def _cross_table_page(self):
        layout = self._page("跨表核对")
        self.cross_left = QComboBox()
        self.cross_right_document = QComboBox()
        self.cross_right_document.currentIndexChanged.connect(self.load_cross_document)
        self.cross_right_table = QComboBox()
        self.cross_left.currentIndexChanged.connect(self.update_cross_keys)
        self.cross_right_table.currentIndexChanged.connect(self.update_cross_keys)
        self.cross_key = QComboBox()
        form = QFormLayout()
        form.addRow("当前文档表格", self.cross_left)
        form.addRow("对照文档", self.cross_right_document)
        form.addRow("对照表格", self.cross_right_table)
        form.addRow("唯一键列", self.cross_key)
        layout.addLayout(form)
        row = QHBoxLayout()
        self._button("核对行与单元格", self.compare_tables, row).setObjectName("primary")
        self._button("导出核对结果", self.export_cross_table, row)
        row.addStretch()
        layout.addLayout(row)
        self.cross_results = QTableWidget(0, 5)
        self.cross_results.setHorizontalHeaderLabels(["变化", "键值", "列", "当前表格", "对照表格"])
        self.cross_results.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cross_results.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.cross_results, 1)
        self.cross_result_rows = []

    def load_cross_document(self):
        self.cross_right_table.clear()
        for table in self.tools.tables(self.cross_right_document.currentData()):
            self.cross_right_table.addItem(f'第 {table["page"]} 页 · 表格 {table["block"] + 1}', table)

    def update_cross_keys(self):
        self.cross_key.clear()
        left, right = self.cross_left.currentData(), self.cross_right_table.currentData()
        if left and right:
            self.cross_key.addItems([name for name in left["rows"][0] if name in right["rows"][0]])

    def compare_tables(self):
        left, right = self.cross_left.currentData(), self.cross_right_table.currentData()
        if not left or not right:
            self.status.setText("请选择两张表格")
            return
        try:
            rows = compare_table_rows(left["rows"], right["rows"], self.cross_key.currentText())
            self.cross_result_rows = rows
            self.cross_results.setRowCount(len(rows))
            for index, row in enumerate(rows):
                for column, text in enumerate(row):
                    self.cross_results.setItem(index, column, QTableWidgetItem(text))
            self.cross_results.resizeRowsToContents()
            self.status.setText(f"发现 {len(rows)} 项差异")
        except Exception as exc:
            self.error(exc)

    def export_cross_table(self):
        self.export_text(csv_text([["变化", "键值", "列", "当前表格", "对照表格"], *self.cross_result_rows]),
                         "跨表核对.csv", encoding="utf-8-sig")

    def _analysis_page(self):
        layout = self._page("条件与问题分析")
        self.profile = QPlainTextEdit(placeholderText="填写需要核对的条件，例如年级、团队人数、奖项类别，或输入具体问题")
        self.profile.setMaximumHeight(160)
        layout.addWidget(self.profile, 1)
        self.saved_reports = QComboBox()
        self.saved_reports.currentIndexChanged.connect(self.load_report)
        toolbar = QHBoxLayout()
        self._button("分析并保存", self.analyze, toolbar).setObjectName("primary")
        toolbar.addWidget(self.saved_reports, 1)
        self._button("导出结果", lambda: self.export_text(self.analysis.toPlainText(), "条件分析.txt"), toolbar)
        layout.addLayout(toolbar)
        self.analysis = QPlainTextEdit(readOnly=True)
        layout.addWidget(self.analysis, 2)

    def _backup_page(self):
        layout = self._page("备份恢复")
        layout.addWidget(QLabel("备份包含知识库历史、会话、清单、元数据和可访问的原始附件。恢复会创建新目录。"))
        self._button("导出完整工作区备份", self.backup_workspace, layout)
        self._button("从备份恢复到新目录", self.restore_workspace, layout)
        self.backup_result = QPlainTextEdit(readOnly=True)
        layout.addWidget(self.backup_result, 1)
        self.restored_path = None
        self.open_restored = self._button("打开恢复后的工作区", self.open_restored_workspace, layout)
        self.open_restored.setEnabled(False)

    def open_restored_workspace(self):
        if self.restored_path:
            self.workspace_requested.emit(self.restored_path)

    def backup_workspace(self):
        from ..services.workspace_backup import export_workspace

        path, _ = QFileDialog.getSaveFileName(self, "导出备份", "知源备份.zip", "ZIP (*.zip)")
        if path:
            self.run(lambda cancelled: export_workspace(self.tools.workspace, path), "backup")

    def restore_workspace(self):
        from ..services.workspace_backup import restore_workspace
        from uuid import uuid4

        path, _ = QFileDialog.getOpenFileName(self, "选择备份", "", "ZIP (*.zip)")
        if not path:
            return
        parent = QFileDialog.getExistingDirectory(self, "选择恢复位置")
        if parent:
            destination = Path(parent) / f"知源恢复-{uuid4().hex[:8]}"
            self.run(lambda cancelled: restore_workspace(path, destination), "restore")

    def reload_workspace(self):
        self.tools = DocumentTools(self.service)
        self.refresh()

    def refresh(self):
        selected = self.document.currentData()
        self.service.sync_workspace()
        self.document.blockSignals(True)
        self.document.clear()
        self.cross_right_document.clear()
        self.old_revision.clear()
        self.new_revision.clear()
        for doc_id, record in self.service.store.documents.items():
            self.document.addItem(record.title, doc_id)
            self.cross_right_document.addItem(record.title, doc_id)
            for revision in self.tools.revisions(doc_id):
                label = f'{record.title} · 修订 {revision["id"]}'
                self.old_revision.addItem(label, revision["id"])
                self.new_revision.addItem(label, revision["id"])
        index = self.document.findData(selected)
        if index >= 0:
            self.document.setCurrentIndex(index)
        self.document.blockSignals(False)
        self.search_catalog()
        self.load_document()
        if hasattr(self, "checklists"):
            self.refresh_checklists()
        self.saved_reports.clear()
        for report in self.tools.reports():
            self.saved_reports.addItem(f'{report["title"]} · {report["created"]}', report)

    def load_document(self):
        doc_id = self.document.currentData()
        self.blocks.clear()
        self.tables.clear()
        self.cross_left.clear()
        if doc_id is None:
            return
        meta = self.tools.metadata(doc_id)
        for key, field in self.metadata_fields.items():
            field.setText(meta[key])
        with self.tools.workspace.connect() as db:
            self.block_revision = self.tools.workspace.document_revision(db, doc_id)
        for index, block in enumerate(self.service.store.blocks.get(doc_id, [])):
            rec = block.meta.get("recognition")
            state = "已校正" if rec == "reviewed" else ("扫描件待核对" if rec == "vision_unreviewed" else "电子原文")
            snippet = " ".join(block.text.split())[:22]
            self.blocks.addItem(f"第 {block.page_no} 页 · 第 {index + 1} 段 · {state}（{snippet}）", index)
        for table in self.tools.tables(doc_id):
            self.tables.addItem(f'第 {table["page"]} 页 · 表格 {table["block"] + 1}', table)
            self.cross_left.addItem(f'第 {table["page"]} 页 · 表格 {table["block"] + 1}', table)

    def search_catalog(self):
        self.catalog.clear()
        kind = self.kind_filter.currentText() if self.kind_filter.currentIndex() > 0 else ""
        for row in self.tools.catalog(self.search.text(), self.folder_filter.text(), kind):
            item = QListWidgetItem(f'{row["title"]} · {row["kind"]} · {row["folder"]} · {row["tags"]}')
            item.setData(Qt.ItemDataRole.UserRole, row["id"])
            self.catalog.addItem(item)

    def select_catalog(self, item):
        self.document.setCurrentIndex(self.document.findData(item.data(Qt.ItemDataRole.UserRole)))

    def save_metadata(self):
        try:
            self.tools.save_metadata(self.document.currentData(), **{
                key: field.text() for key, field in self.metadata_fields.items()})
            self.search_catalog()
            self.status.setText("文档信息已保存")
        except Exception as exc:
            self.error(exc)

    def find_similar(self):
        self.run(self.tools.similar_documents, "similar")

    def analyze(self):
        doc_id, text = self.document.currentData(), self.profile.toPlainText()
        if doc_id is not None:
            self.run(lambda cancelled: self.tools.analyze(doc_id, text, cancelled), "analysis")

    def load_report(self):
        report = self.saved_reports.currentData()
        self.analysis.setPlainText(report["content"] if report else "")

    def load_block(self):
        self.viewer.clear_source()
        self.block_text.clear()
        doc_id, index = self.document.currentData(), self.blocks.currentData()
        if doc_id is None or index is None:
            return
        block = self.service.store.blocks[doc_id][index]
        self.block_text.setPlainText(block.text)
        self.viewer.show_source(Source(self.document.currentText(), block.page_no, block.text, 0, 0, "",
                                       image_path=block.meta.get("image_path", ""),
                                       bbox=tuple(block.meta.get("bbox", ()))))

    def correct_block(self):
        doc_id, index = self.document.currentData(), self.blocks.currentData()
        if doc_id is None or index is None:
            return
        text, revision = self.block_text.toPlainText(), self.block_revision
        self.run(lambda cancelled: self.tools.correct_block(doc_id, index, text, revision), "corrected")

    def compare(self):
        try:
            if self.old_revision.currentData() is None or self.new_revision.currentData() is None:
                raise ValueError("请先导入文档")
            changes = self.tools.compare(self.old_revision.currentData(), self.new_revision.currentData())
            parts = [f"旧版 {self.old_revision.currentText()}\n新版 {self.new_revision.currentText()}"]
            for index, change in enumerate(changes, 1):
                parts.append(f"\n变更 {index}（{change['kind']}）")
                for key, label in (("before", "原文"), ("after", "新版")):
                    for block in change[key]:
                        parts.append(f"{label} · 第 {block['page_no']} 页\n{block['text']}")
            if not changes:
                parts.append("两版解析文本一致")
            self.report = "\n\n".join(parts)
            self.comparison.setPlainText(self.report)
            self.comparison_count.setText(f"发现 {len(changes)} 组文本变化 · 左侧旧版，右侧新版")
            for target, key in ((self.before_text, "before"), (self.after_text, "after")):
                sections = []
                for index, change in enumerate(changes, 1):
                    blocks = change[key]
                    text = "\n\n".join(f"第 {block['page_no']} 页\n{block['text']}" for block in blocks)
                    sections.append(f"变更 {index}\n\n{text or '此处无对应内容'}")
                target.setPlainText("\n\n────────────\n\n".join(sections) or "两版解析文本一致")
        except Exception as exc:
            self.error(exc)

    def export_comparison(self):
        self.export_text(self.comparison.toPlainText(), "差异报告.txt")

    def load_table(self):
        table = self.tables.currentData()
        self.result_rows = table["rows"] if table else []
        self.column.clear()
        if self.result_rows:
            self.column.addItems(self.result_rows[0])
        self.filter_table()

    def filtered_rows(self):
        rows = self.result_rows
        query = self.table_filter.text().casefold()
        return [row for row in rows[1:] if query in " ".join(row).casefold()] if rows else []

    def filter_table(self):
        headers = self.result_rows[0] if self.result_rows else []
        rows = self.filtered_rows()
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, cell in enumerate(row):
                self.table.setItem(index, column, QTableWidgetItem(cell))

    def summarize_column(self):
        try:
            column = self.column.currentIndex()
            if column < 0:
                raise ValueError("请选择表格列")
            values = [numeric(row[column]) for row in self.filtered_rows()]
            if not values:
                raise ValueError("当前筛选没有数据行")
            self.summary.setText(f"{self.column.currentText()} · {len(values)} 项 · 合计 {sum(values)} · "
                                 f"平均 {sum(values) / len(values)} · 最小 {min(values)} · 最大 {max(values)}")
        except Exception as exc:
            self.error(exc)

    def calculate(self):
        try:
            self.summary.setText(f"{self.expression.text()} = {calculate(self.expression.text())}")
        except Exception as exc:
            self.error(exc)

    def export_table(self):
        if self.result_rows:
            self.export_text(csv_text([self.result_rows[0], *self.filtered_rows()]), "表格.csv", encoding="utf-8-sig")

    def generate_checklist(self):
        doc_id = self.document.currentData()
        if doc_id is not None:
            self.run(lambda cancelled: self.tools.generate_checklist(doc_id, cancelled), "checklist")

    def refresh_checklists(self):
        self.saved_checklists.clear()
        for row in self.tools.checklists():
            self.saved_checklists.addItem(f'{row["title"]} · 修订 {row["revision"]}', row)

    def load_checklist(self):
        self.checklist.blockSignals(True)
        self.checklist.clear()
        self.check_evidence.clear()
        row = self.saved_checklists.currentData()
        if row:
            for data in json.loads(row["items"]):
                item = QListWidgetItem(f'{data.get("category", "事项")} · {data["task"]}')
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if data["done"] else Qt.CheckState.Unchecked)
                item.setData(Qt.ItemDataRole.UserRole, data)
                self.checklist.addItem(item)
        self.checklist.blockSignals(False)

    def toggle_item(self, item):
        row = self.saved_checklists.currentData()
        if row:
            try:
                self.tools.toggle_item(row["id"], self.checklist.row(item), item.checkState() == Qt.CheckState.Checked)
            except Exception as exc:
                self.error(exc)

    def show_check_evidence(self, item):
        if item:
            data = item.data(Qt.ItemDataRole.UserRole)
            self.check_evidence.setPlainText(f'第 {data["page"]} 页 · 原文依据\n\n{data["evidence"]}')

    def export_checklist(self):
        row = self.saved_checklists.currentData()
        if row:
            saved = next(item for item in self.tools.checklists() if item["id"] == row["id"])
            text = [f'{saved["title"]} · 修订 {saved["revision"]}']
            for item in json.loads(saved["items"]):
                text.append(f'[{"x" if item["done"] else " "}] {item["task"]}\n第 {item["page"]} 页 · {item["evidence"]}')
            self.export_text("\n\n".join(text), "办事清单.txt")

    def export_text(self, text, default, encoding="utf-8"):
        if not text:
            return
        path, _ = QFileDialog.getSaveFileName(self, "保存", default)
        if path:
            try:
                Path(path).write_text(text, encoding=encoding)
                self.status.setText(f"已保存 {path}")
            except OSError as exc:
                self.error(exc)

    def run(self, action, kind):
        if self.runner.thread is not None or self.busy(self):
            self.status.setText("请等待当前知识库任务结束")
            return

        def job(request_id, cancelled):
            result = action(cancelled)
            yield {"request_id": request_id, "type": kind, "result": result,
                   "cancelled": cancelled.is_set()}

        self.tabs.setEnabled(False)
        self.document.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.status.setText("正在处理，首次请求将加载视觉模型")
        self.request = self.runner.start(job)

    def on_event(self, event):
        if event["request_id"] != self.request:
            return
        if event["type"] == "error":
            self.status.setText(event["text"])
        elif event.get("cancelled"):
            self.status.setText("任务已停止")
        else:
            self.status.setText("处理完成")
            if event["type"] == "corrected":
                self.documents_changed.emit()
            if event["type"] == "similar":
                matches = event["result"]
                text = "\n".join(f'{item["left"]} ↔ {item["right"]} · 正文三字片段交并比 {item["text_overlap"]}' for item in matches)
                QMessageBox.information(self, "相似文档", text or "未找到正文重合率达到 70% 的文档")
            if event["type"] in {"backup", "restore"}:
                self.backup_result.setPlainText(event["result"])
            if event["type"] == "restore":
                self.restored_path = event["result"]
                self.open_restored.setEnabled(True)

    def on_idle(self):
        self.tabs.setEnabled(True)
        self.document.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.refresh()

    def error(self, exc):
        QMessageBox.warning(self, "无法完成操作", str(exc))
