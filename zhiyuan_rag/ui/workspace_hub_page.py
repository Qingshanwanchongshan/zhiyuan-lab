"""Workspace Hub: multi-workspace management, rules/templates, folder sync, memory, and deep research."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from ..services.change_radar import analyze_document_impact
from ..services.research_report import generate_research_report
from ..services.workspace_manager import WORKSPACE_TEMPLATES, WorkspaceManager, get_template
from ..services.workspace_memory import MEMORY_KINDS, WorkspaceMemoryStore
from .workers import TaskRunner


class CreateWorkspaceDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("新建项目工作区")
        self.resize(520, 420)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_input = QLineEdit(placeholderText="例如：2026 课题组论文、标书审查、校园综测")
        self.template_combo = QComboBox()
        for tpl in WORKSPACE_TEMPLATES.values():
            self.template_combo.addItem(f"{tpl.name} — {tpl.tagline[:28]}", tpl.id)
        self.desc_input = QLineEdit(placeholderText="工作区用途或所属团队说明（选填）")
        self.instructions_input = QPlainTextEdit(
            placeholderText="工作区专属指令（类 AGENTS.md）：例如回答风格、专有约束、项目背景…"
        )
        self.instructions_input.setFixedHeight(110)
        self.folder_input = QLineEdit(placeholderText="可选：绑定本地资料文件夹，创建后可一键增量同步")
        pick_folder = QPushButton("选择目录")
        pick_folder.clicked.connect(self._pick_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_input, 1)
        folder_row.addWidget(pick_folder)
        form.addRow("工作区名称", self.name_input)
        form.addRow("场景模板", self.template_combo)
        form.addRow("简要描述", self.desc_input)
        form.addRow("挂载目录", folder_row)
        form.addRow("专属指令", self.instructions_input)
        layout.addLayout(form)
        buttons = QDialogButtonBox()
        ok_btn = buttons.addButton("创建工作区", QDialogButtonBox.ButtonRole.AcceptRole)
        ok_btn.setObjectName("primary")
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _pick_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择要挂载的本地资料目录")
        if folder:
            self.folder_input.setText(folder)

    def _validate(self):
        if not self.name_input.text().strip():
            QMessageBox.warning(self, "提示", "请输入工作区名称")
            return
        self.accept()

    def values(self) -> dict:
        folder = self.folder_input.text().strip()
        return {
            "name": self.name_input.text().strip(),
            "template": self.template_combo.currentData(),
            "description": self.desc_input.text().strip(),
            "instructions": self.instructions_input.toPlainText().strip(),
            "sync_folders": [folder] if folder else [],
        }


class WorkspaceHubPage(QWidget):
    workspace_switched = Signal(str)
    workspace_meta_changed = Signal()
    documents_changed = Signal()

    def __init__(self, service, manager: WorkspaceManager, busy):
        super().__init__()
        self.service = service
        self.manager = manager
        self.busy = busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.request = None
        self._selected_ws_id: str | None = None
        self._memory_store = WorkspaceMemoryStore(service.workspace) if service.workspace else None

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self._build_workspaces_tab()
        self._build_sync_radar_tab()
        self._build_memory_tab()
        self._build_research_tab()

        footer = QHBoxLayout()
        self.status = QLabel("工作区就绪", objectName="muted")
        self.status.setWordWrap(True)
        self.stop_button = QPushButton("停止任务", enabled=False)
        self.stop_button.clicked.connect(self.runner.stop)
        footer.addWidget(self.status, 1)
        footer.addWidget(self.stop_button)
        root.addLayout(footer)

        self.refresh_all()

    # ------------------------------------------------------------------ Tab 1: 多工作区管理
    def _build_workspaces_tab(self):
        tab = QWidget()
        split = QSplitter(childrenCollapsible=False)
        left = QFrame(objectName="panel")
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("所有项目工作区", objectName="sectionTitle"))
        self.ws_list = QListWidget()
        self.ws_list.currentItemChanged.connect(self._load_selected_workspace)
        left_layout.addWidget(self.ws_list, 1)

        btn_row1 = QHBoxLayout()
        self.btn_switch = QPushButton("切换到此工作区", objectName="primary")
        self.btn_switch.clicked.connect(self._switch_selected)
        self.btn_create = QPushButton("新建工作区")
        self.btn_create.clicked.connect(self.create_workspace_flow)
        btn_row1.addWidget(self.btn_switch)
        btn_row1.addWidget(self.btn_create)
        left_layout.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        self.btn_import_pkg = QPushButton("导入项目包/库")
        self.btn_import_pkg.clicked.connect(self._import_package)
        self.btn_export_pkg = QPushButton("导出项目包")
        self.btn_export_pkg.clicked.connect(self._export_package)
        self.btn_delete_ws = QPushButton("移除")
        self.btn_delete_ws.clicked.connect(self._delete_selected)
        for b in (self.btn_import_pkg, self.btn_export_pkg, self.btn_delete_ws):
            btn_row2.addWidget(b)
        left_layout.addLayout(btn_row2)

        right = QFrame(objectName="panel")
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(QLabel("工作区配置、场景模板与专属指令", objectName="sectionTitle"))
        form = QFormLayout()
        self.ed_name = QLineEdit()
        self.ed_template = QComboBox()
        for tpl in WORKSPACE_TEMPLATES.values():
            self.ed_template.addItem(tpl.name, tpl.id)
        self.ed_desc = QLineEdit()
        self.ed_pinned = QCheckBox("置顶到工作区列表顶部")
        self.ed_categories = QLineEdit(placeholderText="留空使用模板默认，多个用中文或英文逗号分隔")
        self.ed_instructions = QPlainTextEdit(
            placeholderText="类似 AGENTS.md：写入本项目背景、回答规范、审查要点，将自动注入当前工作区问答与 Agent。"
        )
        self.ed_instructions.setMinimumHeight(110)
        self.ed_glossary = QPlainTextEdit(
            placeholderText="项目术语词典，每行一条「术语：定义」，例如：\n综测：综合素质测评"
        )
        self.ed_glossary.setFixedHeight(95)
        self.ed_db_label = QLabel(objectName="muted")
        self.ed_db_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.ed_team_label = QLabel(objectName="muted")

        form.addRow("名称", self.ed_name)
        form.addRow("场景模板", self.ed_template)
        form.addRow("描述", self.ed_desc)
        form.addRow("置顶", self.ed_pinned)
        form.addRow("清单分类", self.ed_categories)
        form.addRow("数据库路径", self.ed_db_label)
        form.addRow("团队绑定", self.ed_team_label)
        right_layout.addLayout(form)
        right_layout.addWidget(QLabel("工作区专属指令（Workspace Instructions）"))
        right_layout.addWidget(self.ed_instructions, 1)
        right_layout.addWidget(QLabel("术语词典"))
        right_layout.addWidget(self.ed_glossary)
        save_row = QHBoxLayout()
        save_row.addStretch()
        self.btn_save_ws = QPushButton("保存工作区设置", objectName="primary")
        self.btn_save_ws.clicked.connect(self._save_selected_workspace)
        save_row.addWidget(self.btn_save_ws)
        right_layout.addLayout(save_row)

        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([340, 620])
        layout = QVBoxLayout(tab)
        layout.addWidget(split)
        self.tabs.addTab(tab, "工作区与指令")

    # ------------------------------------------------------------------ Tab 2: 文件夹同步 & 变更雷达
    def _build_sync_radar_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        split = QSplitter(childrenCollapsible=False)

        left = QFrame(objectName="panel")
        ll = QVBoxLayout(left)
        ll.addWidget(QLabel("挂载本地文件夹（增量同步）", objectName="sectionTitle"))
        ll.addWidget(QLabel("像 IDE 打开项目目录一样，挂载文件夹后可一键增量导入新增或修改的文档与图片。", objectName="muted", wordWrap=True))
        self.folder_list = QListWidget()
        ll.addWidget(self.folder_list, 1)
        frow = QHBoxLayout()
        btn_add_dir = QPushButton("添加目录")
        btn_add_dir.clicked.connect(self._add_sync_folder)
        btn_rm_dir = QPushButton("移除目录")
        btn_rm_dir.clicked.connect(self._remove_sync_folder)
        self.btn_sync_now = QPushButton("立即扫描同步", objectName="primary")
        self.btn_sync_now.clicked.connect(self.sync_folders_now)
        for b in (btn_add_dir, btn_rm_dir, self.btn_sync_now):
            frow.addWidget(b)
        ll.addLayout(frow)
        self.sync_log = QPlainTextEdit(readOnly=True, placeholderText="同步结果明细将显示在这里")
        self.sync_log.setFixedHeight(140)
        ll.addWidget(self.sync_log)

        right = QFrame(objectName="panel")
        rl = QVBoxLayout(right)
        rl.addWidget(QLabel("文档变更雷达（影响与冲突体检）", objectName="sectionTitle"))
        rl.addWidget(QLabel("快速检查文档修订变化、已过期的核查清单以及高重叠潜在冲突文档。", objectName="muted", wordWrap=True))
        drow = QHBoxLayout()
        self.radar_doc = QComboBox()
        self.btn_run_radar = QPushButton("运行变更体检", objectName="primary")
        self.btn_run_radar.clicked.connect(self._run_change_radar)
        drow.addWidget(self.radar_doc, 1)
        drow.addWidget(self.btn_run_radar)
        rl.addLayout(drow)
        self.radar_output = QPlainTextEdit(readOnly=True, placeholderText="选择文档并运行体检，查看变更摘要与影响范围。")
        rl.addWidget(self.radar_output, 1)

        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([480, 480])
        layout.addWidget(split)
        self.tabs.addTab(tab, "目录同步与变更雷达")

    # ------------------------------------------------------------------ Tab 3: 工作区长期记忆
    def _build_memory_tab(self):
        tab = QWidget()
        split = QSplitter(childrenCollapsible=False)

        left = QFrame(objectName="panel")
        ll = QVBoxLayout(left)
        ll.addWidget(QLabel("工作区长期记忆与笔记", objectName="sectionTitle"))
        frow = QHBoxLayout()
        self.mem_search = QLineEdit(placeholderText="搜索记忆标题、内容或标签…")
        self.mem_search.textChanged.connect(self.refresh_memories)
        self.mem_filter_kind = QComboBox()
        self.mem_filter_kind.addItem("全部类型", "")
        for k, label in MEMORY_KINDS.items():
            self.mem_filter_kind.addItem(label, k)
        self.mem_filter_kind.currentIndexChanged.connect(self.refresh_memories)
        frow.addWidget(self.mem_search, 1)
        frow.addWidget(self.mem_filter_kind)
        ll.addLayout(frow)
        self.mem_list = QListWidget()
        self.mem_list.currentItemChanged.connect(self._load_memory)
        ll.addWidget(self.mem_list, 1)
        btn_new_mem = QPushButton("新建空白记忆")
        btn_new_mem.clicked.connect(self._clear_memory_editor)
        ll.addWidget(btn_new_mem)

        right = QFrame(objectName="panel")
        rl = QVBoxLayout(right)
        rl.addWidget(QLabel("记忆内容与知识库沉淀", objectName="sectionTitle"))
        form = QFormLayout()
        self.mem_title = QLineEdit(placeholderText="简洁标题，例如：差旅住宿标准口头补充说明")
        self.mem_kind = QComboBox()
        for k, label in MEMORY_KINDS.items():
            self.mem_kind.addItem(label, k)
        self.mem_tags = QLineEdit(placeholderText="可选标签，逗号分隔")
        self.mem_pinned = QCheckBox("置顶（自动注入本工作区问答上下文）")
        form.addRow("标题", self.mem_title)
        form.addRow("类型", self.mem_kind)
        form.addRow("标签", self.mem_tags)
        form.addRow("上下文注入", self.mem_pinned)
        rl.addLayout(form)
        self.mem_content = QPlainTextEdit(placeholderText="填写经过人工确认的团队约定、项目事实、问答结论或术语说明…")
        rl.addWidget(self.mem_content, 1)
        arow = QHBoxLayout()
        btn_save_mem = QPushButton("保存记忆", objectName="primary")
        btn_save_mem.clicked.connect(self._save_memory)
        btn_pin_kb = QPushButton("沉淀入知识库 (Pin-to-KB)")
        btn_pin_kb.clicked.connect(self._promote_memory)
        btn_del_mem = QPushButton("删除")
        btn_del_mem.clicked.connect(self._delete_memory)
        for b in (btn_save_mem, btn_pin_kb, btn_del_mem):
            arow.addWidget(b)
        rl.addLayout(arow)

        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([380, 580])
        layout = QVBoxLayout(tab)
        layout.addWidget(split)
        self.tabs.addTab(tab, "长期记忆与沉淀")

    # ------------------------------------------------------------------ Tab 4: 专题深度研究报告
    def _build_research_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        card = QFrame(objectName="panel")
        cl = QVBoxLayout(card)
        cl.addWidget(QLabel("专题深度研究报告（Deep Research）", objectName="sectionTitle"))
        cl.addWidget(QLabel("自动拆解主题并调用工作区混合检索、表格统计、变更雷达与记忆，输出带逐字引用的结构化长报告。", objectName="muted", wordWrap=True))
        top = QHBoxLayout()
        self.research_topic = QLineEdit(placeholderText="输入研究主题，例如：汇总全部申报条件、核心表格数据与版本变化")
        self.btn_run_research = QPushButton("生成专题报告", objectName="primary")
        self.btn_run_research.clicked.connect(self._run_research)
        self.btn_export_research = QPushButton("导出 Markdown", enabled=False)
        self.btn_export_research.clicked.connect(self._export_research)
        top.addWidget(self.research_topic, 1)
        top.addWidget(self.btn_run_research)
        top.addWidget(self.btn_export_research)
        cl.addLayout(top)
        self.research_output = QPlainTextEdit(readOnly=True, placeholderText="生成的专题研究报告将显示在这里，并自动保存到工作区分析报告中。")
        cl.addWidget(self.research_output, 1)
        layout.addWidget(card)
        self.tabs.addTab(tab, "专题研究报告")

    # ------------------------------------------------------------------ 刷新与联动
    def reload_workspace(self):
        self._memory_store = WorkspaceMemoryStore(self.service.workspace) if self.service.workspace else None
        self.refresh_all()

    def refresh_all(self):
        self.refresh_workspaces()
        self.refresh_sync_folders()
        self.refresh_radar_docs()
        self.refresh_memories()

    def refresh_workspaces(self):
        active_id = self.manager.active.id
        target_id = self._selected_ws_id or active_id
        self.ws_list.blockSignals(True)
        self.ws_list.clear()
        select_row = 0
        for row_idx, profile in enumerate(self.manager.list_workspaces()):
            tpl = get_template(profile.template)
            prefix = "★ " if profile.pinned else ""
            current_tag = " [当前]" if profile.id == active_id else ""
            team_tag = " · 团队" if profile.team_binding else ""
            item = QListWidgetItem(f"{prefix}{profile.name}{current_tag}\n{tpl.name}{team_tag}")
            item.setData(Qt.ItemDataRole.UserRole, profile.id)
            self.ws_list.addItem(item)
            if profile.id == target_id:
                select_row = row_idx
        self.ws_list.blockSignals(False)
        if self.ws_list.count():
            self.ws_list.setCurrentRow(select_row)
            self._load_selected_workspace(self.ws_list.currentItem())

    def _load_selected_workspace(self, item, _prev=None):
        if item is None:
            return
        ws_id = item.data(Qt.ItemDataRole.UserRole)
        self._selected_ws_id = ws_id
        profile = self.manager.get(ws_id)
        self.ed_name.setText(profile.name)
        idx = self.ed_template.findData(profile.template)
        if idx >= 0:
            self.ed_template.setCurrentIndex(idx)
        self.ed_desc.setText(profile.description)
        self.ed_pinned.setChecked(profile.pinned)
        self.ed_categories.setText("，".join(profile.custom_categories))
        self.ed_instructions.setPlainText(profile.instructions)
        self.ed_glossary.setPlainText("\n".join(f"{k}：{v}" for k, v in profile.glossary.items()))
        self.ed_db_label.setText(profile.db_path)
        if profile.team_binding:
            tb = profile.team_binding
            self.ed_team_label.setText(f"{tb.get('host', '')}:{tb.get('port', '')} ({tb.get('username', '未登录')})")
        else:
            self.ed_team_label.setText("未绑定团队节点（可在「设置与工具 → 团队资料与审核」中绑定）")
        self.btn_switch.setEnabled(ws_id != self.manager.active.id)

    def _parse_glossary(self) -> dict[str, str]:
        result = {}
        for line in self.ed_glossary.toPlainText().splitlines():
            line = line.strip()
            if not line:
                continue
            for sep in ("：", ":"):
                if sep in line:
                    k, v = line.split(sep, 1)
                    if k.strip() and v.strip():
                        result[k.strip()] = v.strip()
                    break
        return result

    def _save_selected_workspace(self):
        if not self._selected_ws_id:
            return
        cats = [c.strip() for c in self.ed_categories.text().replace("，", ",").split(",") if c.strip()]
        try:
            self.manager.update_workspace(
                self._selected_ws_id,
                name=self.ed_name.text(),
                template=self.ed_template.currentData(),
                description=self.ed_desc.text(),
                pinned=self.ed_pinned.isChecked(),
                custom_categories=cats,
                instructions=self.ed_instructions.toPlainText(),
                glossary=self._parse_glossary(),
            )
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.refresh_workspaces()
        self.workspace_meta_changed.emit()
        self.status.setText("工作区设置已保存并立即生效")

    def create_workspace_flow(self):
        dialog = CreateWorkspaceDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            profile = self.manager.create_workspace(**dialog.values())
        except Exception as exc:
            QMessageBox.warning(self, "创建失败", str(exc))
            return
        self._selected_ws_id = profile.id
        self.refresh_workspaces()
        self.workspace_switched.emit(profile.id)

    def _switch_selected(self):
        if not self._selected_ws_id or self._selected_ws_id == self.manager.active.id:
            return
        self.workspace_switched.emit(self._selected_ws_id)

    def _delete_selected(self):
        if not self._selected_ws_id:
            return
        profile = self.manager.get(self._selected_ws_id)
        box = QMessageBox(self)
        box.setWindowTitle("移除工作区")
        box.setText(f"确定要从列表中移除工作区「{profile.name}」吗？")
        box.setInformativeText("选择“仅从列表移除”会保留磁盘上的数据库文件。")
        keep_btn = box.addButton("仅从列表移除", QMessageBox.ButtonRole.AcceptRole)
        del_btn = box.addButton("移除并删除数据文件", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (keep_btn, del_btn):
            return
        was_active = profile.id == self.manager.active.id
        try:
            next_active = self.manager.delete_workspace(profile.id, delete_files=(clicked is del_btn))
        except Exception as exc:
            QMessageBox.warning(self, "无法移除", str(exc))
            return
        self._selected_ws_id = next_active.id
        self.refresh_workspaces()
        if was_active:
            self.workspace_switched.emit(next_active.id)
        else:
            self.workspace_meta_changed.emit()

    def _export_package(self):
        if not self.service.workspace:
            QMessageBox.warning(self, "提示", "当前未启用持久化工作区")
            return
        active = self.manager.active
        path, _ = QFileDialog.getSaveFileName(
            self, "导出工作区项目包", f"{active.name}.zyws", "知源工作区包 (*.zyws);;ZIP (*.zip)"
        )
        if not path:
            return
        self._run_bg("export_pkg", "正在打包导出工作区…", lambda _stop: self.manager.export_package(active.id, self.service.workspace, path))

    def _import_package(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入工作区项目包或 SQLite 数据库", "", "工作区包或数据库 (*.zyws *.zip *.sqlite3 *.db)"
        )
        if not path:
            return
        p = Path(path)
        try:
            if p.suffix.lower() in {".sqlite3", ".db"}:
                profile = self.manager.ensure_registered(p, name=p.stem)
            else:
                profile = self.manager.import_package(p)
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self._selected_ws_id = profile.id
        self.refresh_workspaces()
        self.workspace_switched.emit(profile.id)

    # ------------------------------------------------------------------ 文件夹同步与变更雷达
    def refresh_sync_folders(self):
        self.folder_list.clear()
        for folder in self.manager.active.sync_folders:
            self.folder_list.addItem(folder)

    def _add_sync_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择要挂载的本地文件夹")
        if not folder:
            return
        current = list(self.manager.active.sync_folders)
        current.append(folder)
        self.manager.update_workspace(self.manager.active.id, sync_folders=current)
        self.refresh_sync_folders()
        self.status.setText("已挂载本地目录，点击「立即扫描同步」即可导入")

    def _remove_sync_folder(self):
        row = self.folder_list.currentRow()
        if row < 0:
            return
        current = list(self.manager.active.sync_folders)
        current.pop(row)
        self.manager.update_workspace(self.manager.active.id, sync_folders=current)
        self.refresh_sync_folders()

    def sync_folders_now(self):
        if not self.manager.active.sync_folders:
            self.status.setText("请先添加至少一个本地文件夹")
            return
        ws_id = self.manager.active.id
        self._run_bg("sync_folders", "正在扫描并同步挂载目录…", lambda stop: self.manager.sync_workspace_folders(ws_id, self.service, stop))

    def refresh_radar_docs(self):
        self.radar_doc.clear()
        for doc_id, record in self.service.store.documents.items():
            self.radar_doc.addItem(record.title, doc_id)

    def _run_change_radar(self):
        doc_id = self.radar_doc.currentData()
        if not doc_id:
            self.radar_output.setPlainText("当前工作区暂无可体检文档。")
            return
        try:
            report = analyze_document_impact(self.service, doc_id)
        except Exception as exc:
            self.radar_output.setPlainText(f"体检失败：{exc}")
            return
        self.radar_output.setPlainText(report.summary_text())

    # ------------------------------------------------------------------ 长期记忆
    def refresh_memories(self):
        self.mem_list.blockSignals(True)
        self.mem_list.clear()
        if self._memory_store is not None:
            items = self._memory_store.list(
                query=self.mem_search.text(),
                kind=self.mem_filter_kind.currentData() or "",
            )
            for item in items:
                pin = "📌 " if item["pinned"] else ""
                kb_tag = " [已入库]" if item["kb_doc_id"] else ""
                kind_label = MEMORY_KINDS.get(item["kind"], item["kind"])
                li = QListWidgetItem(f"{pin}{item['title']}{kb_tag}\n{kind_label} · {item['updated_at'][:10]}")
                li.setData(Qt.ItemDataRole.UserRole, item["id"])
                self.mem_list.addItem(li)
        self.mem_list.blockSignals(False)

    def _load_memory(self, item, _prev=None):
        if item is None or self._memory_store is None:
            return
        try:
            data = self._memory_store.get(item.data(Qt.ItemDataRole.UserRole))
        except Exception:
            return
        self.mem_title.setText(data["title"])
        idx = self.mem_kind.findData(data["kind"])
        if idx >= 0:
            self.mem_kind.setCurrentIndex(idx)
        self.mem_tags.setText(data["tags"])
        self.mem_pinned.setChecked(data["pinned"])
        self.mem_content.setPlainText(data["content"])

    def _clear_memory_editor(self):
        self.mem_list.clearSelection()
        self.mem_list.setCurrentRow(-1)
        self.mem_title.clear()
        self.mem_tags.clear()
        self.mem_pinned.setChecked(False)
        self.mem_content.clear()
        self.mem_title.setFocus()

    def _save_memory(self):
        if self._memory_store is None:
            return
        item = self.mem_list.currentItem()
        try:
            if item is not None:
                self._memory_store.update(
                    item.data(Qt.ItemDataRole.UserRole),
                    title=self.mem_title.text(),
                    kind=self.mem_kind.currentData(),
                    tags=self.mem_tags.text(),
                    pinned=self.mem_pinned.isChecked(),
                    content=self.mem_content.toPlainText(),
                )
            else:
                self._memory_store.add(
                    self.mem_title.text(),
                    self.mem_content.toPlainText(),
                    kind=self.mem_kind.currentData(),
                    tags=self.mem_tags.text(),
                    pinned=self.mem_pinned.isChecked(),
                )
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.refresh_memories()
        self.workspace_meta_changed.emit()
        self.status.setText("工作区记忆已保存")

    def _promote_memory(self):
        if self._memory_store is None:
            return
        item = self.mem_list.currentItem()
        if item is None:
            self._save_memory()
            if self.mem_list.count() == 0:
                return
            item = self.mem_list.item(0)
        mem_id = item.data(Qt.ItemDataRole.UserRole)
        self._run_bg("promote_mem", "正在将记忆沉淀并索引到知识库…", lambda _stop: self._memory_store.promote_to_kb(self.service, mem_id))

    def _delete_memory(self):
        if self._memory_store is None:
            return
        item = self.mem_list.currentItem()
        if item is None:
            return
        self._memory_store.delete(item.data(Qt.ItemDataRole.UserRole))
        self._clear_memory_editor()
        self.refresh_memories()
        self.workspace_meta_changed.emit()
        self.status.setText("已删除该条工作区记忆")

    # ------------------------------------------------------------------ 专题研究报告
    def _run_research(self):
        topic = self.research_topic.text().strip()
        if not topic:
            self.status.setText("请输入专题研究主题")
            return
        ws_name = self.manager.active.name
        self._run_bg(
            "research",
            f"正在进行专题深度研究：{topic[:30]}…",
            lambda stop: generate_research_report(self.service, topic, stop, workspace_name=ws_name),
        )

    def _export_research(self):
        text = self.research_output.toPlainText().strip()
        if not text:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出专题研究报告", "专题研究报告.md", "Markdown (*.md)")
        if path:
            Path(path).write_text(text, encoding="utf-8")
            self.status.setText(f"专题报告已导出至 {path}")

    # ------------------------------------------------------------------ 后台任务统一调度
    def _run_bg(self, kind: str, note: str, action):
        if self.busy(self) or self.runner.thread is not None:
            self.status.setText("请等待其他知识库任务结束")
            return

        def job(request_id, cancelled):
            result = action(cancelled)
            yield {"request_id": request_id, "type": "stopped" if cancelled.is_set() else kind, "result": result}

        self.status.setText(note)
        self.stop_button.setEnabled(True)
        self.request = self.runner.start(job)

    def on_event(self, event):
        if event.get("request_id") != self.request:
            return
        kind = event.get("type")
        if kind == "error":
            self.status.setText(f"失败：{event.get('text', '')}")
            return
        if kind == "stopped":
            self.status.setText("任务已停止")
            return
        res = event.get("result")
        if kind == "export_pkg":
            self.status.setText(f"项目包已导出：{res}")
        elif kind == "sync_folders":
            summary = (
                f"扫描 {res['scanned']} 个文件：新增 {res['imported']}、更新 {res['replaced']}、"
                f"跳过重复 {res['duplicate']}、失败 {res['failed']}"
            )
            self.status.setText(summary)
            self.sync_log.setPlainText("\n".join([summary, *res.get("details", [])]))
            self.refresh_radar_docs()
            self.documents_changed.emit()
        elif kind == "promote_mem":
            self.status.setText("已将工作区记忆沉淀为知识库文档并完成索引")
            self.refresh_memories()
            self.refresh_radar_docs()
            self.documents_changed.emit()
        elif kind == "research":
            self.research_output.setPlainText(res["markdown"])
            self.btn_export_research.setEnabled(True)
            self.status.setText(f"专题研究完成，汇总 {len(res['sources'])} 条原文引用（已存入分析报告）")

    def on_idle(self):
        self.stop_button.setEnabled(False)
