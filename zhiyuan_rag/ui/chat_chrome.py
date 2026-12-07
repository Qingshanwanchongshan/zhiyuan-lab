"""Motion and input controls for the conversation workspace."""

import ctypes
import math
import os
from pathlib import Path
import tempfile
from uuid import uuid4

from PySide6.QtCore import QEasingCurve, Property, QPointF, Qt, QPropertyAnimation, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QRadialGradient
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QWidget


def motion_enabled():
    app = QApplication.instance()
    if app is not None and app.property("zhiyuanMotion") is not None:
        return bool(app.property("zhiyuanMotion"))
    if os.name != "nt":
        return True
    enabled = ctypes.c_int()
    return not ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0) or bool(enabled.value)


class PromptInput(QPlainTextEdit):
    submitted = Signal()
    image_pasted = Signal(str)
    files_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.composing = False
        self.setAcceptDrops(True)
        self.document().setDocumentMargin(4)
        self.setTabChangesFocus(True)
        self.textChanged.connect(self.fit_height)
        self.fit_height()

    def canInsertFromMimeData(self, source):
        if source.hasImage() or source.hasUrls():
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if source.hasImage():
            img = source.imageData()
            if isinstance(img, QImage) and not img.isNull():
                path = Path(tempfile.gettempdir()) / f"zhiyuan-paste-{uuid4().hex[:10]}.png"
                if img.save(str(path), "PNG"):
                    self.image_pasted.emit(str(path))
                    return
        if source.hasUrls():
            paths = [u.toLocalFile() for u in source.urls() if u.isLocalFile()]
            if paths:
                self.files_dropped.emit(paths)
                return
        super().insertFromMimeData(source)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if paths:
                self.files_dropped.emit(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def fit_height(self):
        lines = sum(max(1, block.layout().lineCount()) for block in self.blocks())
        self.setFixedHeight(max(50, min(126, lines * self.fontMetrics().lineSpacing() + 23)))

    def blocks(self):
        block = self.document().firstBlock()
        while block.isValid():
            yield block
            block = block.next()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.fit_height()

    def inputMethodEvent(self, event):
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)

    def keyPressEvent(self, event):
        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and event.modifiers() == Qt.KeyboardModifier.NoModifier and not self.composing):
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class WelcomeCanvas(QWidget):
    def __init__(self):
        super().__init__()
        self._phase = 0.0
        self.motion = QPropertyAnimation(self, b"phase", self)
        self.motion.setStartValue(0.0)
        self.motion.setEndValue(math.tau)
        self.motion.setDuration(7200)
        self.motion.setLoopCount(-1)

    @Property(float)
    def phase(self):
        return self._phase

    @phase.setter
    def phase(self, value):
        self._phase = value
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_motion()

    def sync_motion(self):
        if self.isVisible() and motion_enabled():
            self.motion.start()
        else:
            self.motion.stop()

    def hideEvent(self, event):
        self.motion.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        width, height = self.width(), self.height()
        radius = min(310, width * .48, height * .43)
        if radius <= 0:
            return
        drift = math.sin(self.phase) * width * .10
        lifted = math.cos(self.phase) * height * .035
        for x, y, color in ((width * .43 + drift, height * .45 + lifted, QColor(177, 148, 249, 136)),
                            (width * .60 - drift, height * .49 - lifted, QColor(158, 194, 246, 115))):
            glow = QRadialGradient(QPointF(x, y), radius)
            glow.setColorAt(0, color)
            glow.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 0))
            painter.fillRect(self.rect(), glow)


class RevealPanel(QWidget):
    def __init__(self, **options):
        super().__init__(**options)
        self.expansion = QPropertyAnimation(self, b"maximumHeight", self)
        self.expansion.setDuration(250)
        self.expansion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.expansion.finished.connect(self.finish_reveal)
        self.expanded = False
        self.hide()

    def reveal(self, visible):
        self.expanded = visible
        self.expansion.stop()
        if not motion_enabled():
            self.finish_reveal()
            return
        start = 0 if self.isHidden() else self.height()
        self.setMaximumHeight(start)
        if visible:
            self.show()
        self.expansion.setStartValue(start)
        self.expansion.setEndValue(self.sizeHint().height() if visible else 0)
        self.expansion.start()

    def finish_reveal(self):
        self.setVisible(self.expanded)
        self.setMaximumHeight(16777215)
