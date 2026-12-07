"""管理本地知识库的快照与操作记录。"""

from datetime import datetime, timedelta, timezone

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .workers import TaskRunner


def _date(value):
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")


class AdminPage(QWidget):
    restored = Signal()

    def __init__(self, service, busy):
        super().__init__()
        self.service = service
        self.store = service.workspace
        self.busy = busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.on_idle)
        self.request = None
        layout = QVBoxLayout(self)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.name = QLineEdit(placeholderText="快照名称")
        self.save_button = QPushButton("创建快照")
        self.save_button.clicked.connect(self.create)
        self.restore_button = QPushButton("回滚所选快照")
        self.restore_button.clicked.connect(self.restore)
        self.snapshot = QComboBox()
        row = QHBoxLayout()
        for widget in (self.snapshot, self.restore_button, self.name, self.save_button):
            row.addWidget(widget)
        layout.addLayout(row)
        self.action = QComboBox()
        self.action.addItems(["所有操作", "导入", "替换文档", "移除文档", "问答", "创建快照", "回滚快照"])
        self.result = QComboBox()
        self.result.addItems(["所有结果", "完成", "ok", "no_evidence", "cancelled", "failed"])
        self.period = QComboBox()
        self.period.addItems(["全部时间", "最近 24 小时", "最近 7 天"])
        row = QHBoxLayout()
        layout.addWidget(QLabel("本地操作记录"))
        for widget in (self.action, self.result, self.period):
            widget.currentIndexChanged.connect(self.refresh_audit)
            row.addWidget(widget)
        layout.addLayout(row)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["时间", "操作", "结果", "详情"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)
        self.refresh()

    def reload_workspace(self):
        self.store = self.service.workspace
        self.refresh()

    def refresh(self):
        current = self.snapshot.currentData()
        self.snapshot.clear()
        for row in self.store.snapshots():
            self.snapshot.addItem(
                f"{row['name']} · {row['documents']} 份文档 · {_date(row['created'])}", row["id"],
            )
        index = self.snapshot.findData(current)
        if index >= 0:
            self.snapshot.setCurrentIndex(index)
        self.restore_button.setEnabled(self.runner.thread is None and bool(self.snapshot.count()))
        self.refresh_audit()

    def refresh_audit(self):
        delta = (None, 1, 7)[self.period.currentIndex()]
        since = (datetime.now(timezone.utc) - timedelta(days=delta)).isoformat() if delta else ""
        rows = self.store.audit(
            self.action.currentText() if self.action.currentIndex() else "",
            self.result.currentText() if self.result.currentIndex() else "", since,
        )
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, value in enumerate((_date(row["created"]), row["action"], row["status"], row["detail"])):
                self.table.setItem(index, column, QTableWidgetItem(value))

    def create(self):
        if not self.busy():
            name = self.name.text().strip() or datetime.now().strftime("快照 %Y-%m-%d %H:%M")
            try:
                self.store.create_snapshot(name)
            except Exception as exc:
                self.status.setText(f"创建失败：{exc}")
                return
            self.name.clear()
            self.status.setText(f"已创建「{name}」")
            self.refresh()

    def restore(self):
        if self.busy() or self.runner.thread is not None or self.snapshot.currentData() is None:
            return
        snapshot_id = self.snapshot.currentData()
        if QMessageBox.question(
            self, "回滚知识库",
            f"当前知识库有 {len(self.service.store.documents)} 份文档。回滚至「{self.snapshot.currentText()}」？"
            "\n系统会在回滚前自动保存当前知识库。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.save_button.setEnabled(False)
        self.restore_button.setEnabled(False)
        self.status.setText("正在恢复文档并重建索引")

        def job(request_id, cancelled):
            if not cancelled.is_set():
                self.service.restore_snapshot(snapshot_id)
                yield {"request_id": request_id, "type": "restored"}

        self.request = self.runner.start(job)

    def on_event(self, event):
        if event["request_id"] != self.request:
            return
        if event["type"] == "restored":
            self.status.setText("快照已恢复")
            self.restored.emit()
        elif event["type"] == "error":
            self.status.setText(f'回滚失败：{event["text"]}')

    def on_idle(self):
        self.save_button.setEnabled(True)
        self.refresh()
