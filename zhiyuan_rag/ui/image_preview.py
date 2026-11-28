"""可放大查看的原图预览。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget


class ImagePreview(QWidget):
    def __init__(self, max_preview_height=320):
        super().__init__()
        self.max_preview_height = max_preview_height
        self.pixmap = QPixmap()
        self.thumbnail = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.thumbnail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.button = QPushButton("查看原图")
        self.button.clicked.connect(self.open_image)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.thumbnail)
        layout.addWidget(self.button, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.hide()

    def show_image(self, png):
        picture = QPixmap()
        if png:
            picture.loadFromData(png)
        self.pixmap = picture
        self.thumbnail.clear()
        self.setVisible(not picture.isNull())
        self._scale()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._scale()

    def _scale(self):
        if not self.pixmap.isNull():
            self.thumbnail.setPixmap(self.pixmap.scaled(
                max(64, self.width() - 8), self.max_preview_height, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def open_image(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("原图")
        scroller = QScrollArea()
        label = QLabel()
        label.setPixmap(self.pixmap)
        label.adjustSize()
        scroller.setWidget(label)
        QVBoxLayout(dialog).addWidget(scroller)
        dialog.resize(840, 620)
        dialog.exec()
