"""Qt 工作线程及协作取消。"""

from threading import Event
from uuid import uuid4

from PySide6.QtCore import QObject, QThread, Signal, Slot


class Worker(QObject):
    event = Signal(object)
    finished = Signal()

    def __init__(self, request_id, job, cancelled):
        super().__init__()
        self.request_id = request_id
        self.job = job
        self.cancelled = cancelled

    @Slot()
    def run(self):
        try:
            for event in self.job(self.request_id, self.cancelled):
                self.event.emit(event)
        except Exception as exc:
            self.event.emit({"request_id": self.request_id, "type": "error", "text": str(exc)})
        finally:
            self.finished.emit()


class TaskRunner(QObject):
    event = Signal(object)
    idle = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.thread = None
        self.worker = None
        self.cancelled = None

    def start(self, job):
        if self.thread is not None:
            raise RuntimeError("前一个任务仍在运行")
        request_id = uuid4().hex
        self.cancelled = Event()
        self.thread = QThread(self)
        self.worker = Worker(request_id, job, self.cancelled)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.event.connect(self._forward)
        self.worker.finished.connect(self.thread.quit)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self._clear)
        self.thread.start()
        return request_id

    def stop(self):
        if self.cancelled is not None:
            self.cancelled.set()

    @Slot(object)
    def _forward(self, event):
        self.event.emit(event)

    @Slot()
    def _clear(self):
        self.thread.deleteLater()
        self.thread = self.worker = self.cancelled = None
        self.idle.emit()
