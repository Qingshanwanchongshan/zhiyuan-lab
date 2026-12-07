"""设置与运行诊断对话框（成员 E）。

* 设置页只暴露“改了有意义”的字段，保存走 :meth:`ConfigManager.update` 的校验与原子替换，
  并按 schema 的 ``x-reload`` 提示“已保存”或“重启后生效”。
* 诊断页展示路径、依赖、模型、配置修正、日志文件与 RSS 斜率，用于现场验收和故障定位。
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QTabWidget, QVBoxLayout, QWidget,
)

from ..infra import logger as logmod
from ..infra import resource

# key, 标签, 类型, 最小值, 最大值, 小数位
FIELDS = (
    ("retrieval.top_k", "检索返回条数 top_k", "int", 1, 20, 0),
    ("retrieval.candidate_pool", "候选池大小", "int", 10, 100, 0),
    ("retrieval.rrf_k", "RRF 常数 k", "int", 10, 100, 0),
    ("retrieval.score_threshold", "融合分下限", "float", 0.0, 1.0, 3),
    ("retrieval.deep", "默认启用深度模式（精排 + MMR）", "bool", 0, 0, 0),
    ("generation.temperature", "生成温度", "float", 0.0, 1.5, 2),
    ("generation.max_tokens", "单次最大生成 token", "int", 64, 4096, 0),
    ("context.budget", "上下文 token 预算", "int", 512, 24576, 0),
    ("log.level", "日志级别", "enum", 0, 0, 0),
)
LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"]


class SettingsDialog(QDialog):
    """配置编辑窗口；保存后立即通知订阅方。"""

    saved = Signal(object)

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("设置与配置")
        self.resize(720, 660)
        self.widgets = {}
        self.model_widgets = {}
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._build_form())
        tabs.addTab(scroll, "问答与检索")
        tabs.addTab(self._build_models(), "模型")
        tabs.addTab(self._build_advanced(), "配置概览")
        layout.addWidget(tabs, 1)

        self.hint = QLabel("修改后点击“保存并应用”。")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        buttons = QDialogButtonBox()
        self.save_button = buttons.addButton("保存并应用", QDialogButtonBox.ButtonRole.AcceptRole)
        self.reset_button = buttons.addButton("恢复默认", QDialogButtonBox.ButtonRole.ResetRole)
        buttons.addButton("关闭", QDialogButtonBox.ButtonRole.RejectRole)
        self.save_button.clicked.connect(self.save)
        self.reset_button.clicked.connect(self.reset)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ------------------------------------------------------------ 构建
    def _build_form(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        for key, label, kind, minimum, maximum, decimals in FIELDS:
            value = self.config.get(key)
            if kind == "int":
                widget = QSpinBox()
                widget.setRange(int(minimum), int(maximum))
                widget.setValue(int(value if value is not None else minimum))
            elif kind == "float":
                widget = QDoubleSpinBox()
                widget.setRange(float(minimum), float(maximum))
                widget.setDecimals(decimals)
                widget.setSingleStep(10 ** -decimals)
                widget.setValue(float(value if value is not None else minimum))
            elif kind == "bool":
                widget = QCheckBox()
                widget.setChecked(bool(value))
            else:
                widget = QComboBox()
                widget.addItems(LEVELS)
                widget.setCurrentText(str(value or "INFO"))
            reloadable = self.config.restart_keys.get(key, True)
            widget.setToolTip("立即生效" if reloadable else "保存后需重启程序生效")
            suffix = "" if reloadable else "（重启生效）"
            form.addRow(f"{label}{suffix}", widget)
            self.widgets[key] = widget
        note = QLabel(
            "模型路径和推理方式可在“模型”页修改，保存后重启生效。"
        )
        note.setWordWrap(True)
        form.addRow(note)
        return page

    def _build_models(self):
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(20, 24, 20, 20)
        form.setVerticalSpacing(20)
        backend = QComboBox()
        backend.addItem("Qwen3-VL 多模态", "vision_server")
        backend.addItem("本地文本模型", "llama_cpp")
        backend.setCurrentIndex(max(0, backend.findData(self.config.get("model.backend", "llama_cpp"))))
        form.addRow("推理方式", backend)
        self.model_widgets["model.backend"] = backend
        for key, label, filter_text in (("model.path", "模型权重", "GGUF (*.gguf)"),
                                        ("model.projector", "视觉投影", "GGUF (*.gguf)"),
                                        ("model.server", "推理程序", "程序 (*.exe)")):
            field = QLineEdit(str(self.config.get(key, "")))
            field.setToolTip(field.text())
            browse = QPushButton("选择")
            browse.clicked.connect(lambda checked=False, target=field, caption=label, extensions=filter_text:
                                   self.browse_model(target, caption, extensions))
            row = QHBoxLayout()
            row.addWidget(field, 1)
            row.addWidget(browse)
            form.addRow(label, row)
            self.model_widgets[key] = field
        context = QSpinBox()
        context.setRange(512, 32768)
        context.setSingleStep(1024)
        context.setValue(int(self.config.get("model.context", 16384)))
        self.model_widgets["model.context"] = context
        form.addRow("上下文长度", context)
        threads = QSpinBox()
        threads.setRange(0, 256)
        threads.setSpecialValueText("自动")
        threads.setValue(int(self.config.get("model.threads", 0)))
        self.model_widgets["model.threads"] = threads
        form.addRow("推理线程", threads)
        note = QLabel("Qwen3-VL 需要匹配的模型权重与视觉投影文件。首次提问时加载模型，启动日志会保存在模型目录。")
        note.setWordWrap(True)
        note.setObjectName("muted")
        form.addRow(note)
        return page

    def browse_model(self, field, caption, extensions):
        path, _ = QFileDialog.getOpenFileName(self, caption, field.text(), extensions)
        if path:
            field.setText(path)
            field.setToolTip(path)

    def _build_advanced(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.overview = QPlainTextEdit()
        self.overview.setReadOnly(True)
        self.refresh_overview()
        layout.addWidget(self.overview, 1)
        row = QHBoxLayout()
        export = QPushButton("导出完整配置…")
        export.clicked.connect(self.export)
        open_dir = QPushButton("打开配置目录")
        open_dir.clicked.connect(lambda: self._open(self.config.user_path.parent))
        for button in (export, open_dir):
            row.addWidget(button)
        layout.addLayout(row)
        return page

    def refresh_overview(self):
        snapshot = self.config.snapshot
        lines = [
            f"配置来源：{snapshot.path}",
            f"文件状态：{'存在' if self.config.user_path.exists() else '不存在（全部使用内置默认）'}",
            f"修订号：{snapshot.revision}    载入时间：{snapshot.loaded_at}",
            f"校验结果：{snapshot.summary()}",
        ]
        if snapshot.issues:
            lines.append("\n校验与修正：")
            lines.extend(f"  - {issue}" for issue in snapshot.issues)
        lines.append("\n当前生效值（来源）：")
        flat = self._flatten(snapshot)
        for key in sorted(flat):
            lines.append(f"  {key} = {flat[key]!r}  [{snapshot.origin(key)}]")
        lines.append("\n需要重启才生效的字段：")
        lines.extend(f"  - {key}" for key, reloadable in self.config.restart_keys.items() if not reloadable)
        self.overview.setPlainText("\n".join(lines))

    @staticmethod
    def _flatten(snapshot):
        from ..infra.config import _flatten

        return _flatten(snapshot.as_dict())

    # ------------------------------------------------------------ 动作
    def _patch(self) -> dict:
        patch = {}
        for key, _label, kind, _minimum, _maximum, _decimals in FIELDS:
            widget = self.widgets[key]
            if kind == "int":
                patch[key] = int(widget.value())
            elif kind == "float":
                patch[key] = float(widget.value())
            elif kind == "bool":
                patch[key] = bool(widget.isChecked())
            else:
                patch[key] = widget.currentText()
        for key, widget in self.model_widgets.items():
            if isinstance(widget, QComboBox):
                patch[key] = widget.currentData()
            elif isinstance(widget, QSpinBox):
                patch[key] = widget.value()
            else:
                patch[key] = widget.text().strip()
        return patch

    def save(self):
        try:
            change = self.config.update(self._patch())
        except Exception as exc:
            QMessageBox.warning(self, "配置未保存", str(exc))
            return
        if change.needs_restart():
            self.hint.setText(
                "已保存。以下字段需要重启生效：" + "、".join(change.reload_required),
            )
        else:
            self.hint.setText("已保存并立即生效。")
        self.refresh_overview()
        self.saved.emit(change)

    def reset(self):
        if QMessageBox.question(
            self, "恢复默认配置", "将删除用户配置文件并恢复内置默认值，是否继续？",
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            change = self.config.reset()
        except Exception as exc:
            QMessageBox.warning(self, "恢复失败", str(exc))
            return
        for key, _label, kind, _minimum, _maximum, _decimals in FIELDS:
            widget = self.widgets[key]
            value = self.config.get(key)
            if kind == "int":
                widget.setValue(int(value))
            elif kind == "float":
                widget.setValue(float(value))
            elif kind == "bool":
                widget.setChecked(bool(value))
            else:
                widget.setCurrentText(str(value))
        for key, widget in self.model_widgets.items():
            value = self.config.get(key)
            if isinstance(widget, QComboBox):
                widget.setCurrentIndex(widget.findData(value))
            elif isinstance(widget, QSpinBox):
                widget.setValue(int(value))
            else:
                widget.setText(str(value or ""))
        self.hint.setText("已恢复默认配置。")
        self.refresh_overview()
        self.saved.emit(change)

    def export(self):
        from PySide6.QtWidgets import QFileDialog

        target, _ = QFileDialog.getSaveFileName(self, "导出配置", "zhiyuan-config.json", "JSON (*.json)")
        if not target:
            return
        try:
            self.config.export(target)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.hint.setText(f"已导出到 {target}")

    @staticmethod
    def _open(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class DiagnosticsDialog(QDialog):
    """运行诊断：环境、模型、配置、日志、内存斜率与指标。"""

    def __init__(self, config, metrics=None, monitor=None, service=None, parent=None):
        super().__init__(parent)
        self.config = config
        self.metrics = metrics
        self.monitor = monitor
        self.service = service
        self.setWindowTitle("运行诊断")
        self.resize(720, 620)
        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        layout.addWidget(self.text, 1)
        row = QHBoxLayout()
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        open_logs = QPushButton("打开日志目录")
        open_logs.clicked.connect(lambda: self._open(logmod.current_paths().directory
                                                      if logmod.current_paths() else resource.logs_dir()))
        open_data = QPushButton("打开数据目录")
        open_data.clicked.connect(lambda: self._open(resource.app_data_dir()))
        copy = QPushButton("复制诊断信息")
        copy.clicked.connect(self.copy)
        for button in (refresh, open_logs, open_data, copy):
            row.addWidget(button)
        layout.addLayout(row)
        self.refresh()

    def refresh(self):
        model_path = self.config.get("model.path") if self.config is not None else None
        config_path = self.config.user_path if self.config is not None else None
        portable = self.config.get("app.portable", False) if self.config is not None else False
        report = resource.describe_environment(
            model_path, config_path=config_path, portable=portable,
        ).as_dict()
        lines = [
            f"生成时间：{datetime.now().astimezone().isoformat(timespec='seconds')}",
            f"知源版本：{resource.APP_VERSION}    Python：{report['python']}",
            f"打包运行：{report['frozen']}    便携模式：{report['portable']}",
            f"资源目录：{report['bundle_dir']}",
            f"数据目录：{report['data_dir']}（可写：{report['writable']}）",
            f"配置文件：{report['config_path']}",
            f"日志目录：{report['log_dir']}",
            f"知识库：{report['workspace_path']}",
            f"缺失依赖：{', '.join(report['missing_packages']) or '无'}",
            f"可选依赖缺失：{', '.join(report['optional_missing']) or '无'}",
            "",
            f"模型状态：{'已找到' if report['model']['found'] else '未找到'}",
            f"  {report['model']['message']}",
        ]
        if report["model"]["candidates"]:
            lines.extend(f"  候选：{path}" for path in report["model"]["candidates"][:5])
        if self.config is not None:
            lines.extend(["", f"配置：{self.config.snapshot.summary()}"])
            lines.extend(f"  - {issue}" for issue in self.config.snapshot.issues)
        else:
            lines.extend(["", "配置：未注入配置管理器（使用运行时默认）"])
        if logmod.current_paths():
            lines.append("\n日志文件：")
            for item in logmod.describe()["files"]:
                size = f"{item['size'] / 1024:.1f} KB" if item["exists"] else "未生成"
                lines.append(f"  {item['name']}: {size}  ({item['path']})")
        if self.monitor is not None:
            monitor_report = self.monitor.report()
            lines.extend([
                "",
                "内存（RSS）观测：",
                f"  样本：{monitor_report.samples}  跨度：{monitor_report.span_seconds:.0f} s  "
                f"峰值：{monitor_report.peak_mb:.1f} MB",
                f"  斜率：{monitor_report.slope_mb_per_min:.2f} MB/min  R²={monitor_report.r2:.2f}",
                f"  结论：{monitor_report.reason}",
            ])
        if self.service is not None:
            stats = []
            try:
                stats.append(f"文档：{len(self.service.store.documents)} 份")
            except Exception:
                pass
            if stats:
                lines.append("\n知识库：")
                lines.extend(f"  {item}" for item in stats)
        if self.metrics is not None:
            summary = self.metrics.summary()
            if summary:
                lines.append("\n问答指标：")
                for name, value in sorted(summary.items()):
                    lines.append(f"  {name}: {value}")
        self.text.setPlainText("\n".join(lines))

    def copy(self):
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self.text.toPlainText())

    @staticmethod
    def _open(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

