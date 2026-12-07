"""Persistent background import queue."""

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from ..services.import_queue import ImportQueue
from .chat_page import DOCUMENT_FILTER
from .workers import TaskRunner


class ImportQueuePage(QWidget):
    documents_changed = Signal()

    def __init__(self, service, busy):
        super().__init__()
        self.service = service
        self.queue = ImportQueue(service)
        self.busy = busy
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.finished)
        layout = QVBoxLayout(self)
        self.status = QLabel("任务保存在本地，可在重启后继续处理。暂停会等待当前文件结束。")
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.add_button = QPushButton("添加文件")
        self.add_button.clicked.connect(self.add_files)
        self.start_button = QPushButton("开始队列")
        self.start_button.clicked.connect(self.start)
        self.pause_button = QPushButton("暂停")
        self.pause_button.clicked.connect(self.runner.stop)
        self.retry_button = QPushButton("重试失败与中断任务")
        self.retry_button.clicked.connect(self.retry)
        for button in (self.add_button, self.start_button, self.pause_button, self.retry_button):
            row.addWidget(button)
        layout.addLayout(row)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["文件", "状态", "尝试次数", "结果"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.refresh()

    def reload_workspace(self):
        self.queue = ImportQueue(self.service)
        self.refresh()

    def refresh(self):
        jobs = self.queue.jobs()
        self.table.setRowCount(len(jobs))
        states = {"queued": "排队中", "running": "处理中", "complete": "已完成", "failed": "失败", "interrupted": "已中断"}
        for index, job in enumerate(jobs):
            values = (Path(job["path"]).name, states.get(job["state"], job["state"]), str(job["attempts"]), job["detail"])
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(job["path"] if column == 0 else value)
                self.table.setItem(index, column, item)
        active = self.runner.thread is not None
        self.start_button.setEnabled(not active)
        self.retry_button.setEnabled(not active)
        self.pause_button.setEnabled(active)

    def add_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "添加导入任务", "", DOCUMENT_FILTER)
        if files:
            try:
                self.queue.add(files)
                self.refresh()
            except Exception as exc:
                self.status.setText(str(exc))

    def retry(self):
        self.queue.retry()
        self.refresh()

    def start(self):
        if self.busy(self):
            self.status.setText("请等待其他知识库任务结束")
            return
        self.runner.start(self.queue.run)
        self.refresh()

    def on_event(self, event):
        self.status.setText(event.get("text", ""))
        self.refresh()

    def finished(self):
        self.refresh()
        self.documents_changed.emit()
