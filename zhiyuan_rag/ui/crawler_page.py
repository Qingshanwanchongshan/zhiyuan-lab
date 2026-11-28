"""单批网页采集、清洗预览和显式入库。"""

from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QListWidget, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from ..pipeline.crawler import Crawler
from ..pipeline.data_cleaner import clean_records, to_jsonl
from .workers import TaskRunner


class CrawlerPage(QWidget):
    imported = Signal(str)

    def __init__(self, service, busy):
        super().__init__()
        self.service = service
        self.busy = busy
        self.request_id = None
        self.records = []
        self.runner = TaskRunner(self)
        self.runner.event.connect(self.on_event)
        self.runner.idle.connect(self.ready)
        self.urls = QPlainTextEdit(placeholderText="每行输入一个公开页面的 URL")
        self.results = QListWidget()
        self.status = QLabel("输入来源后开始采集")
        self.fetch = QPushButton("开始采集")
        self.fetch.clicked.connect(self.collect)
        self.stop = QPushButton("停止", enabled=False)
        self.stop.clicked.connect(self.stop_task)
        self.commit = QPushButton("保存并入库", enabled=False)
        self.commit.clicked.connect(self.save)
        buttons = QHBoxLayout()
        for button in (self.fetch, self.stop, self.commit):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.urls, 1)
        layout.addLayout(buttons)
        layout.addWidget(self.status)
        layout.addWidget(self.results, 2)

    def start(self, job):
        self.fetch.setEnabled(False)
        self.commit.setEnabled(False)
        self.stop.setEnabled(True)
        self.request_id = self.runner.start(job)

    def ready(self):
        self.fetch.setEnabled(True)
        self.commit.setEnabled(bool(self.records))
        self.stop.setEnabled(False)

    def stop_task(self):
        self.runner.stop()
        self.status.setText("停止中，等待当前请求结束")

    def collect(self):
        urls = list(dict.fromkeys(self.urls.toPlainText().split()))
        if not urls:
            return
        self.results.clear()
        self.records.clear()
        self.status.setText(f"排队 {len(urls)} 个来源")

        def job(request_id, cancelled):
            crawler = Crawler()
            found = []
            for index, url in enumerate(urls, 1):
                if cancelled.is_set():
                    break
                records = crawler.crawl_sync([url])
                found.extend(record.to_dict() for record in records)
                yield {"request_id": request_id, "type": "progress",
                       "text": f"{index}/{len(urls)} · {'已抓取' if records else '未取得正文'} · {url}"}
            records = clean_records(found)
            yield {"request_id": request_id, "type": "collected", "records": records,
                   "text": f"{'已停止' if cancelled.is_set() else '已完成'} · 抓取 {len(found)} 条 · 清洗去重后 {len(records)} 条"}

        self.start(job)

    def save(self):
        if self.busy():
            self.status.setText("请等待其他知识库任务结束")
            return
        folder = QFileDialog.getExistingDirectory(self, "选择语料保存目录")
        if not folder:
            return
        records = self.records.copy()
        self.status.setText("正在保存来源和建立索引")

        def job(request_id, cancelled):
            root = Path(folder)
            for record in records:
                if cancelled.is_set():
                    break
                key = sha256(record["url"].encode()).hexdigest()[:20]
                path = root / f"web-{key}.txt"
                metadata = root / f"web-{key}.jsonl"
                path.write_text(record["text"], encoding="utf-8")
                to_jsonl([record], metadata)
                result = self.service.add_document(
                    path, title=record["title"] or record["url"], origin=record["url"],
                )
                yield {"request_id": request_id, "type": "imported", "doc_id": result.doc_id}
            yield {"request_id": request_id, "type": "saved",
                   "text": "入库已停止" if cancelled.is_set() else "已保存来源并入库"}

        self.start(job)

    def on_event(self, event):
        if event["request_id"] != self.request_id:
            return
        kind = event["type"]
        if kind == "imported":
            self.imported.emit(event["doc_id"])
            return
        self.status.setText(event.get("text", ""))
        if kind == "progress":
            self.results.addItem(event["text"])
        elif kind == "collected":
            self.records = event["records"]
