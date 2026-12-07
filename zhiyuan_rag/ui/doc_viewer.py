"""展示解析出的原文，并以同一份页文本定位引用。"""

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QColor, QTextCursor, QPixmap, QPainter, QPen
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QPushButton, QSizePolicy, QTextEdit, QVBoxLayout, QWidget


def qt_position(text, offset):
    return len(text[:offset].encode("utf-16-le")) // 2


class DocViewer(QWidget):
    def __init__(self):
        super().__init__()
        self.title = QLabel(objectName="muted")
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setObjectName("sourceText")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.title)
        self.open_web = QPushButton("在浏览器打开原网页")
        self.open_web.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.web_url)))
        layout.addWidget(self.open_web)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumHeight(160)
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.preview_pixmap = None
        layout.addWidget(self.image)
        layout.addWidget(self.text)
        self.clear_source()

    def clear_source(self):
        self.title.clear()
        self.web_url = ""
        self.open_web.hide()
        self.image.clear()
        self.preview_pixmap = None
        self.image.hide()
        self.text.clear()
        self.text.setExtraSelections([])
        self.text.setPlaceholderText("点击引用查看原文，或从知识库打开一份文档。")

    def show_source(self, source):
        self.web_url = source.web_url
        self.open_web.setToolTip(self.web_url)
        self.open_web.setVisible(bool(self.web_url))
        self.image.clear()
        self.preview_pixmap = None
        self.image.hide()
        if source.image_path:
            pixmap = QPixmap(source.image_path)
            if not pixmap.isNull():
                if source.bbox:
                    left, top, right, bottom = source.bbox
                    painter = QPainter(pixmap)
                    painter.setPen(QPen(QColor("#e07a14"), max(3, pixmap.width() // 200)))
                    painter.drawRect(int(left * pixmap.width() / 1000), int(top * pixmap.height() / 1000),
                                     int((right - left) * pixmap.width() / 1000),
                                     int((bottom - top) * pixmap.height() / 1000))
                    painter.end()
                self.preview_pixmap = pixmap
                self.resize_preview()
                self.image.show()
        page = self.web_url or (f"第 {source.page} 页" if source.page else "文档正文")
        self.text.setPlainText(source.text)
        self.text.setPlaceholderText("该文档没有可预览的文本。")
        self.text.setExtraSelections([])
        if not source.chunk_id:
            self.title.setText(f"{source.title} · {page}")
        elif not 0 <= source.start < source.end <= len(source.text) or not self._highlight(source):
            self.title.setText(f"{source.title} · {page} · 已定位原文")
        else:
            self.title.setText(f"{source.title} · {page} · 已高亮引用")

    def resize_preview(self):
        if self.preview_pixmap is not None:
            self.image.setPixmap(self.preview_pixmap.scaled(max(120, self.width() - 12), 320,
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resize_preview()

    def _highlight(self, source):
        if self.text.toPlainText() != source.text:
            return False
        cursor = self.text.textCursor()
        cursor.setPosition(qt_position(source.text, source.start))
        anchor = QTextCursor(cursor)
        cursor.setPosition(qt_position(source.text, source.end), QTextCursor.MoveMode.KeepAnchor)
        selection = QTextEdit.ExtraSelection()
        selection.cursor = cursor
        selection.format.setBackground(QColor("#f7d986"))
        selection.format.setForeground(QColor("#202020"))
        self.text.setExtraSelections([selection])
        self.text.setTextCursor(anchor)
        self.text.centerCursor()
        return True
