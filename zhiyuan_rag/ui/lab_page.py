"""训练前（未微调基座）与训练后（当前模型）同题对比工作台。

- 左侧保留「训练前模型回答」完整展示位与可热插拔接入接口（支持本地 GGUF / 多模态 GGUF / OpenAI 兼容 API），
  暂未接入模型时清晰展示接口状态与接入指引，并可选用当前模型无知识库直答占位。
- 右侧运行当前训练后模型（支持完整文档阅读、混合检索与工具 Agent），采用正规 Agent 排版（含表格与可点击引用）。
"""

from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QGridLayout, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QSplitter,
    QTextBrowser, QVBoxLayout, QWidget,
)

from ..core.context_builder import ANSWER_SYSTEM
from ..core.pretrain_backend import OpenAICompatibleBackend, build_pretrain_backend
from ..services.qa_service import final_answer
from .doc_viewer import DocViewer
from .markdown_renderer import markdown_to_html
from .workers import TaskRunner


COMPARISON_SYSTEM = (
    f"{ANSWER_SYSTEM}\n"
    "编号资料是当前知识库本次检索或通读到的原文，也是回答的唯一依据。"
    "姓名、等级、职责、数字和日期须严格按原文书写；表格与多级别问题须完整覆盖全部已提供资料。"
    "禁止补充常识或编造未提及内容；若所有片段均无法回答问题，明确说明「资料中没有找到足够的依据。」"
)


class PretrainConfigDialog(QDialog):
    """配置或热接入训练前（未微调基座）模型接口。"""

    def __init__(self, service, config=None, parent=None):
        super().__init__(parent)
        self.service = service
        self.config = config
        self.setWindowTitle("配置训练前模型接口")
        self.resize(560, 360)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "在此接入未经训练/未微调的基座模型，接入后可在「训练前后对比」页同题并行展示训练前与训练后的回答差异。"
            "若当前暂未准备基座模型，可保持「暂不接入（仅保留接口）」。",
            objectName="muted",
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        form.setSpacing(10)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("暂不接入（仅保留接口）", "none")
        self.mode_combo.addItem("OpenAI 兼容接口（llama-server / Ollama / vLLM / API）", "openai_api")
        self.mode_combo.addItem("本地文本 GGUF 模型（llama-cpp-python）", "llama_cpp")
        self.mode_combo.addItem("本地多模态 GGUF 模型（复用 llama-server）", "vision_server")

        snap = config.snapshot if config is not None else None
        current_kind = str(snap.get("model.pretrain_backend", "none") if snap else "none")
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(current_kind)))
        form.addRow("接入方式", self.mode_combo)

        self.label_edit = QLineEdit(
            str(snap.get("model.pretrain_label", "训练前基座模型") if snap else (service.pretrain_label or "训练前基座模型"))
        )
        self.label_edit.setPlaceholderText("例如：Qwen3-8B 未微调原模型")
        form.addRow("显示名称", self.label_edit)

        path_row = QHBoxLayout()
        self.path_edit = QLineEdit(str(snap.get("model.pretrain_path", "") if snap else ""))
        self.path_edit.setPlaceholderText("选择本地 .gguf 模型权重文件")
        browse_path = QPushButton("浏览…")
        browse_path.clicked.connect(lambda: self._browse(self.path_edit, "选择训练前模型权重", "GGUF (*.gguf)"))
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse_path)
        self.path_container = QWidget()
        self.path_container.setLayout(path_row)
        path_row.setContentsMargins(0, 0, 0, 0)
        form.addRow("模型权重路径", self.path_container)

        proj_row = QHBoxLayout()
        self.proj_edit = QLineEdit(str(snap.get("model.pretrain_projector", "") if snap else ""))
        self.proj_edit.setPlaceholderText("留空则自动复用当前视觉投影文件")
        browse_proj = QPushButton("浏览…")
        browse_proj.clicked.connect(lambda: self._browse(self.proj_edit, "选择视觉投影文件", "GGUF (*.gguf)"))
        proj_row.addWidget(self.proj_edit, 1)
        proj_row.addWidget(browse_proj)
        self.proj_container = QWidget()
        self.proj_container.setLayout(proj_row)
        proj_row.setContentsMargins(0, 0, 0, 0)
        form.addRow("视觉投影（可选）", self.proj_container)

        self.api_url_edit = QLineEdit(str(snap.get("model.pretrain_api_url", "") if snap else ""))
        self.api_url_edit.setPlaceholderText("例如：http://127.0.0.1:8080/v1 或 http://127.0.0.1:11434/v1")
        form.addRow("API 地址", self.api_url_edit)

        self.api_model_edit = QLineEdit(str(snap.get("model.pretrain_model_name", "") if snap else ""))
        self.api_model_edit.setPlaceholderText("例如：qwen3:8b-base（服务端默认模型可留空）")
        form.addRow("模型标识", self.api_model_edit)

        self.api_key_edit = QLineEdit(str(snap.get("model.pretrain_api_key", "") if snap else ""))
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("本地服务可留空")
        form.addRow("API Key（可选）", self.api_key_edit)

        layout.addLayout(form)
        layout.addStretch()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存并生效")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.mode_combo.currentIndexChanged.connect(self._sync_fields)
        self._sync_fields()

    def _browse(self, target: QLineEdit, title: str, filt: str):
        path, _ = QFileDialog.getOpenFileName(self, title, target.text(), filt)
        if path:
            target.setText(path)

    def _sync_fields(self):
        kind = self.mode_combo.currentData()
        self.path_container.setEnabled(kind in {"llama_cpp", "vision_server"})
        self.proj_container.setEnabled(kind == "vision_server")
        is_api = kind == "openai_api"
        self.api_url_edit.setEnabled(is_api)
        self.api_model_edit.setEnabled(is_api)
        self.api_key_edit.setEnabled(is_api)

    def _save(self):
        kind = self.mode_combo.currentData()
        label = self.label_edit.text().strip() or "训练前基座模型"
        path = self.path_edit.text().strip()
        projector = self.proj_edit.text().strip()
        api_url = self.api_url_edit.text().strip()
        api_model = self.api_model_edit.text().strip()
        api_key = self.api_key_edit.text().strip()

        if kind == "openai_api" and not api_url:
            QMessageBox.warning(self, "参数不完整", "选择 OpenAI 兼容接口时请填写 API 地址。")
            return
        if kind in {"llama_cpp", "vision_server"} and (not path or not Path(path).is_file()):
            QMessageBox.warning(self, "文件不存在", "请选择有效的本地 .gguf 模型权重文件。")
            return

        patch = {
            "model.pretrain_backend": kind,
            "model.pretrain_label": label,
            "model.pretrain_path": path,
            "model.pretrain_projector": projector,
            "model.pretrain_api_url": api_url,
            "model.pretrain_model_name": api_model,
            "model.pretrain_api_key": api_key,
        }
        try:
            if self.config is not None:
                self.config.update(patch)
                backend, resolved_label = build_pretrain_backend(self.config.snapshot)
                self.service.set_pretrain_backend(backend, label=resolved_label)
            else:
                if kind == "none":
                    self.service.set_pretrain_backend(None, label=label)
                elif kind == "openai_api":
                    backend = OpenAICompatibleBackend(api_url, api_model, api_key, display_name=label)
                    self.service.set_pretrain_backend(backend, label=label)
                elif kind == "llama_cpp":
                    from ..core.local_backend import LlamaCppBackend

                    backend = LlamaCppBackend(path)
                    backend.display_name = label
                    self.service.set_pretrain_backend(backend, label=label)
                elif kind == "vision_server":
                    from ..core.vision_backend import VisionBackend

                    server = getattr(self.service.backend, "server_path", "")
                    proj = projector or str(getattr(self.service.backend, "projector_path", ""))
                    backend = VisionBackend(path, proj, server)
                    backend.display_name = label
                    self.service.set_pretrain_backend(backend, label=label)
        except Exception as exc:
            QMessageBox.warning(self, "接入训练前模型失败", str(exc))
            return
        self.accept()


class ComparePage(QWidget):
    """最终导航页：训练前模型回答 vs 训练后模型回答双栏对照台。"""

    open_training_review_requested = Signal()

    def __init__(self, service, busy, config=None):
        super().__init__()
        self.service = service
        self.busy = busy
        self.config = config
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.request_id = None
        self.results = {}
        self.drafts = {"pretrain": "", "short": "", "posttrain": ""}
        self.rendered_state = {"pretrain": None, "short": None, "posttrain": None}
        self.sources_map: dict[int, object] = {}
        self.sources = []
        self.record = {}
        self.review = {}
        self.current_question = ""
        self._dark_theme = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(10)

        # 1. Top query & action bar
        top_card = QWidget(objectName="panel")
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(14, 12, 14, 12)
        top_layout.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.input = QLineEdit(placeholderText="输入同一个问题，对比训练前、V2 简短回答、训练后…")
        self.input.returnPressed.connect(self.compare)
        self.qa_mode = QComboBox()
        self.qa_mode.addItem("知识库问答", "rag")
        self.qa_mode.addItem("深度检索问答", "deep")
        self.qa_mode.addItem("工具 Agent 问答", "agent")
        self.run = QPushButton("开始对比", objectName="primary")
        self.run.clicked.connect(self.compare)
        self.stop = QPushButton("停止", enabled=False)
        self.stop.clicked.connect(self.runner.stop)
        self.configure_pretrain_btn = QPushButton("接入训练前模型…")
        self.configure_pretrain_btn.clicked.connect(self.configure_pretrain)
        self.save = QPushButton("保存对比记录", enabled=False)
        self.save.clicked.connect(self.save_record)
        for widget in (self.input, self.qa_mode, self.run, self.stop, self.configure_pretrain_btn, self.save):
            row.addWidget(widget, 1 if widget is self.input else 0)
        top_layout.addLayout(row)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(12)
        self.pretrain_badge = QLabel(objectName="muted")
        self.posttrain_badge = QLabel(objectName="muted")
        self.fallback_direct = QCheckBox("未接入训练前模型时，暂用当前模型直答（无知识库）占位")
        self.fallback_direct.setChecked(False)
        self.open_logs_btn = QPushButton("查看离线训练曲线", objectName="quiet")
        self.open_logs_btn.clicked.connect(self.open_training_review_requested.emit)
        self.status = QLabel("同题三模型对比：训练前 / V2 简短回答 / 训练后，依次加载。", objectName="muted")
        meta_row.addWidget(self.pretrain_badge)
        meta_row.addWidget(QLabel("｜", objectName="muted"))
        meta_row.addWidget(self.posttrain_badge)
        meta_row.addStretch()
        meta_row.addWidget(self.fallback_direct)
        meta_row.addWidget(self.open_logs_btn)
        top_layout.addLayout(meta_row)
        top_layout.addWidget(self.status)
        layout.addWidget(top_card)

        # 2. Side-by-side comparison cards (Pre-training vs Post-training)
        main_split = QSplitter(Qt.Orientation.Vertical)
        compare_split = QSplitter(Qt.Orientation.Horizontal)

        for key, title, subtitle in (
            ("pretrain", "训练前", "原始基座"),
            ("short", "简短回答", "V2 · 短答案"),
            ("posttrain", "训练后", "当前模型"),
        ):
            card = QWidget(objectName="panel")
            col = QVBoxLayout(card)
            col.setContentsMargins(14, 12, 14, 12)
            col.setSpacing(8)

            hdr = QHBoxLayout()
            title_lbl = QLabel(title, objectName="sectionTitle")
            status_lbl = QLabel(subtitle, objectName="muted")
            hdr.addWidget(title_lbl)
            hdr.addStretch()
            status_lbl.setWordWrap(True)
            hdr.addWidget(status_lbl)
            if key == "pretrain":
                quick_cfg = QPushButton("配置接口", objectName="quiet")
                quick_cfg.clicked.connect(self.configure_pretrain)
                hdr.addWidget(quick_cfg)
            col.addLayout(hdr)

            browser = QTextBrowser(openExternalLinks=False, openLinks=False)
            browser.setObjectName("answer")
            browser.document().setDocumentMargin(8)
            browser.anchorClicked.connect(self._open_citation_link)
            col.addWidget(browser, 1)

            rev_line = QFrame()
            rev_layout = QGridLayout(rev_line)
            rev_layout.setContentsMargins(0, 4, 0, 0)
            rev_layout.setSpacing(8)
            self.review[key] = {}
            for review_index, (field, label_text) in enumerate((
                ("correct", "准确性"),
                ("supported", "引文支持"),
                ("format", "排版规范"),
                ("refusal", "无依据拒答"),
            )):
                rev_layout.addWidget(QLabel(label_text, objectName="muted"), review_index // 2, (review_index % 2) * 2)
                mark = QComboBox()
                mark.addItems(["待核对", "是", "否", "不适用"])
                self.review[key][field] = mark
                rev_layout.addWidget(mark, review_index // 2, (review_index % 2) * 2 + 1)

            col.addWidget(rev_line)

            compare_split.addWidget(card)
            self.results[key] = (status_lbl, browser)

        compare_split.setSizes([420, 420, 420])
        compare_split.setChildrenCollapsible(False)
        main_split.addWidget(compare_split)

        # 3. Bottom evidence & original document viewer
        ev_card = QWidget(objectName="panel")
        ev_layout = QVBoxLayout(ev_card)
        ev_layout.setContentsMargins(14, 10, 14, 10)
        ev_layout.setSpacing(6)
        ev_layout.addWidget(QLabel("提供给模型的参考原文（点击回答中的 [编号] 或下方列表可定位原文）", objectName="sectionTitle"))
        ev_split = QSplitter(Qt.Orientation.Horizontal)
        self.references = QListWidget()
        self.references.setMaximumWidth(360)
        self.references.itemClicked.connect(self.show_source)
        self.viewer = DocViewer()
        ev_split.addWidget(self.references)
        ev_split.addWidget(self.viewer)
        ev_split.setSizes([280, 720])
        ev_layout.addWidget(ev_split, 1)
        main_split.addWidget(ev_card)
        main_split.setSizes([470, 210])
        main_split.setChildrenCollapsible(False)
        layout.addWidget(main_split, 1)

        self.refresh_model_status()
        self._render_initial_placeholders()

    def set_dark_theme(self, dark: bool):
        self._dark_theme = bool(dark)
        for key in ("pretrain", "short", "posttrain"):
            state = self.rendered_state.get(key)
            if state is not None:
                text, linkable, unverified = state
                self.results[key][1].setHtml(
                    markdown_to_html(text, dark=self._dark_theme, linkable=linkable, unverified=unverified)
                )
            else:
                self._render_initial_placeholders()

    def refresh_model_status(self):
        pre = self.service.pretrain_model_info()
        post = self.service.posttrain_model_info()
        if pre["connected"]:
            self.pretrain_badge.setText(f"训练前模型：已接入（{pre['label']}）")
        else:
            self.pretrain_badge.setText("训练前模型：未接入（接口已预留）")
        if post["connected"]:
            self.posttrain_badge.setText(f"训练后模型：已就绪（{post['label']}）")
        else:
            self.posttrain_badge.setText("训练后模型：原文摘录模式")
        self.run.setEnabled(self.runner.thread is None and (self.service.backend is not None or pre["connected"]))

    def _render_initial_placeholders(self):
        pre = self.service.pretrain_model_info()
        if pre["connected"]:
            pre_md = (
                f"### 已接入训练前模型：{pre['label']}\n\n"
                "在上方输入问题并点击 **开始对比**，即可同步查看训练前与训练后模型的回答表现。"
            )
        else:
            pre_md = (
                "### 训练前模型接口已预留\n\n"
                "当前尚未接入未训练模型，此区域将完整保留用于展示 **训练前（未微调基座）模型回答**。\n\n"
                "| 接口维度 | 当前状态 | 接入方式 |\n"
                "| --- | --- | --- |\n"
                "| 界面配置入口 | 已就绪 | 点击上方「接入训练前模型…」选择本地 GGUF 或 OpenAI 兼容 API |\n"
                "| 配置文件字段 | 已就绪 | `model.pretrain_backend` / `model.pretrain_path` / `model.pretrain_api_url` |\n"
                "| 运行时热绑定 | 已就绪 | `service.set_pretrain_backend(backend, label=...)` |\n\n"
                "> 若想现在先预览双栏对照，可勾选上方「未接入训练前模型时，暂用当前模型直答（无知识库）占位」。"
            )
        post_md = (
            "### 训练后模型回答区域\n\n"
            "运行对比后，此处将以规范的 Agent 排版（结构化标题、标准表格、可点击引用 `[1]`）展示当前模型的回答。"
        )
        if self.rendered_state["pretrain"] is None:
            self.results["pretrain"][1].setHtml(markdown_to_html(pre_md, dark=self._dark_theme))
        if self.rendered_state["short"] is None:
            self.results["short"][1].setHtml(markdown_to_html("加载 V2 适配器，根据资料给出简短答案并保留引用。", dark=self._dark_theme))
        if self.rendered_state["posttrain"] is None:
            self.results["posttrain"][1].setHtml(markdown_to_html(post_md, dark=self._dark_theme))

    def configure_pretrain(self):
        if self.runner.thread is not None:
            self.status.setText("请等待当前对比任务结束后再修改模型接口")
            return
        dialog = PretrainConfigDialog(self.service, config=self.config, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh_model_status()
            if self.rendered_state["pretrain"] is None:
                self._render_initial_placeholders()
            info = self.service.pretrain_model_info()
            self.status.setText(info["detail"])

    def compare(self):
        if self.busy():
            self.status.setText("正在运行其他知识库任务，请等待结束后再对比")
            return
        query = self.input.text().strip()
        if not query or self.runner.thread is not None:
            return
        if self.service.backend is None and self.service.pretrain_backend is None:
            self.status.setText("请先加载本地模型或接入训练前模型")
            return
        self.references.clear()
        self.sources.clear()
        self.sources_map.clear()
        self.viewer.clear_source()
        self.record.clear()
        self.drafts = {"pretrain": "", "short": "", "posttrain": ""}
        self.rendered_state = {"pretrain": None, "short": None, "posttrain": None}
        self.current_question = query
        self.save.setEnabled(False)
        for controls in self.review.values():
            for control in controls.values():
                control.setCurrentIndex(0)
        for key, (label, browser) in self.results.items():
            label.setText("准备运行…")
            browser.setHtml(markdown_to_html("正在生成回答，请稍候…", dark=self._dark_theme))
        self.run.setEnabled(False)
        self.stop.setEnabled(True)
        self.status.setText("正在依次运行训练前 / V2 简短回答 / 训练后…")

        mode = self.qa_mode.currentData()
        deep = mode == "deep"
        agent = mode == "agent"
        fallback_direct = self.fallback_direct.isChecked()

        def job(request_id, cancelled):
            yield from self.service.compare_model_events(
                request_id,
                query,
                cancelled,
                use_rag=True, include_short=True,
                deep=deep,
                agent=agent,
                verify=True,
                system_prompt=COMPARISON_SYSTEM,
                fallback_direct_when_unconnected=fallback_direct,
            )

        self.request_id = self.runner.start(job)

    def on_event(self, event):
        if event["request_id"] != self.request_id or "side" not in event:
            return
        side = event["side"]
        if side not in self.results:
            return
        label, browser = self.results[side]
        kind = event["type"]

        if kind == "sources":
            provided = event.get("sources") or {}
            self._populate_sources(provided)
            return

        if kind == "delta":
            self.drafts[side] += event.get("text", "")
            visible = final_answer(self.drafts[side])
            if visible:
                browser.setHtml(markdown_to_html(visible, dark=self._dark_theme, linkable=self.sources_map))
            label.setText("正在生成…")
            return

        if kind in {"done", "error"}:
            text = event.get("text", "")
            status_code = event.get("status", "failed" if kind == "error" else "ok")
            latency = event.get("first")
            citations = event.get("citations") or {}
            provided = event.get("provided_sources") or {}
            if side == "posttrain" and (provided or citations):
                self._populate_sources(provided or citations)
            linkable = set(citations) if citations else (set(provided) if status_code == "unverified" else set())
            unverified = status_code == "unverified"
            self.rendered_state[side] = (text, linkable, unverified)
            browser.setHtml(markdown_to_html(text, dark=self._dark_theme, linkable=linkable, unverified=unverified))

            status_text = {
                "ok": "已完成",
                "excerpt": "原文摘录",
                "unverified": "已生成（未核验）",
                "no_answer": "未生成回答",
                "no_evidence": "依据不足",
                "cancelled": "已取消",
                "not_connected": "接口已预留（暂未接入）",
            }.get(status_code, "执行失败")
            if event.get("baseline_fallback"):
                status_text = f"直答占位 · {status_text}"
            label.setText(f"{status_text} · 首字 {latency:.2f} s" if latency is not None else status_text)

            self.record[side] = {
                "status": status_code,
                "answer": text,
                "first_output_s": latency,
                "model_info": event.get("model_info", {}),
                "citations": {number: asdict(source) for number, source in citations.items()},
                "provided_sources": {number: asdict(source) for number, source in provided.items()},
            }

    def _populate_sources(self, provided_sources: dict):
        self.references.clear()
        self.sources.clear()
        self.sources_map = dict(provided_sources)
        for number, source in sorted(provided_sources.items()):
            self.sources.append(source)
            page = f"第 {source.page} 页" if source.page else ""
            parts = [f"[{number}]", source.title, page, source.section]
            self.references.addItem(" · ".join(p for p in parts if p))

    def _open_citation_link(self, url):
        if url.scheme() == "cite":
            num = url.path()
            if num.isdigit() and int(num) in self.sources_map:
                self.viewer.show_source(self.sources_map[int(num)])

    def on_idle(self):
        self.status.setText("对比任务已结束")
        self.refresh_model_status()
        self.stop.setEnabled(False)
        self.save.setEnabled(bool(self.record))

    def save_record(self):
        filename, _ = QFileDialog.getSaveFileName(self, "保存训练前后对比记录", "model_comparison.json", "JSON (*.json)")
        if not filename:
            return
        result = {"request_id": self.request_id, "question": self.current_question, "results": {}}
        for key, item in self.record.items():
            result["results"][key] = {
                **item,
                "review": {field: widget.currentText() for field, widget in self.review[key].items()},
            }
        try:
            Path(filename).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self.status.setText(f"保存失败：{exc}")
        else:
            self.status.setText("训练前后对比结果与人工判定已保存")

    def show_source(self, item):
        row = self.references.row(item)
        if 0 <= row < len(self.sources):
            self.viewer.show_source(self.sources[row])
