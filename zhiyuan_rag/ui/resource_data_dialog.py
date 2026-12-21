"""Configuration, resource and workspace maintenance panel."""
import json
import sqlite3
from pathlib import Path
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QPushButton,
                              QPlainTextEdit, QLabel, QFileDialog)

class ResourceDataDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.setWindowTitle("配置、资源与数据")
        self.resize(850, 560)
        layout = QVBoxLayout(self)
        note = QLabel("配置与数据库会保存在本地。工作区备份含可访问的原始附件；模型权重和账号库不包含在工作区备份内。")
        note.setWordWrap(True); layout.addWidget(note)
        self.report = QPlainTextEdit(readOnly=True); layout.addWidget(self.report)
        self.status = QLabel(); self.status.setWordWrap(True); layout.addWidget(self.status)
        row = QHBoxLayout(); layout.addLayout(row)
        for label, fn in [("检查资源与数据库", self.check), ("导出配置", self.export_config),
                          ("导入配置", self.import_config), ("打开参数设置", window.open_settings),
                          ("备份与恢复", self.backups)]:
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, callback=fn: self.safe(callback))
            row.addWidget(button)
        self.safe(self.check)

    def safe(self, callback):
        try: callback()
        except Exception as exc: self.status.setText("操作失败：" + str(exc))

    def check(self):
        config = self.window.config
        lines = ["配置文件：" + str(config.user_path)] if config else ["未提供配置管理器"]
        if config:
            for key in ("model.path", "model.projector", "model.server", "model.vision_lora"):
                value = config.get(key)
                if value:
                    p = Path(value)
                    ok = p.is_file() and p.stat().st_size > 0
                    lines.append(f"{'正常' if ok else '缺失或空文件'} · {key} · {p}")
            lines.extend("配置提示：" + str(issue) for issue in config.snapshot.issues)
        workspace = self.window.service.workspace
        if workspace:
            p = Path(workspace.path).resolve()
            lines.append("当前工作区：" + str(p))
            with sqlite3.connect(p.as_uri() + "?mode=ro", uri=True) as db:
                lines.append("数据库 quick_check：" + str(db.execute("PRAGMA quick_check").fetchone()[0]))
                for table in ("library", "revisions", "sessions", "turns", "snapshots"):
                    lines.append(f"{table}：{db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]} 条")
        self.report.setPlainText("\n".join(lines))
        self.status.setText("检查完成；文件存在性检查不代表权重内容已完整验证。")

    def export_config(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出配置", "知源配置.json", "JSON (*.json)")
        if path:
            self.window.config.export(path)
            self.status.setText("配置已导出。分享前请检查其中的路径和接口凭据。")

    def import_config(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入配置", "", "JSON (*.json)")
        if not path: return
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict): raise ValueError("配置顶层必须为 JSON 对象")
        config = self.window.config
        config.export(config.user_path.with_name(config.user_path.name + ".before-import.json"))
        change = config.update(data)
        self.check()
        self.status.setText("已合并导入，原配置已备份。" + ("模型等设置重启后生效。" if change.needs_restart() else "已应用。"))

    def backups(self):
        page = self.window.document_tools
        if page is None: raise ValueError("当前工作区未启用资料管理")
        self.window.pages.setCurrentWidget(page)
        # Find the existing backup tab without assuming its index.
        from PySide6.QtWidgets import QTabWidget
        for tabs in page.findChildren(QTabWidget):
            for i in range(tabs.count()):
                if "备份" in tabs.tabText(i): tabs.setCurrentIndex(i)
        self.accept()
