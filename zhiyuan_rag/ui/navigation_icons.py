"""Small monochrome navigation icons drawn at the current display scale."""

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap


def navigation_icon(name):
    pixmap = QPixmap(40, 40)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(2, 2)
    pen = QPen(QColor("#58705b"), 1.4)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    if name == "chat":
        painter.drawRoundedRect(QRectF(3, 3, 14, 11), 3, 3)
        painter.drawLine(5, 14, 5, 17)
        painter.drawLine(5, 17, 9, 14)
        painter.drawLine(6, 7, 14, 7)
        painter.drawLine(6, 10, 11, 10)
    elif name == "team":
        painter.drawEllipse(QRectF(4, 3, 6, 6))
        painter.drawArc(QRectF(1.5, 11, 11, 10), 0, 180 * 16)
        painter.drawArc(QRectF(10, 3.5, 6, 6), -85 * 16, 162 * 16)
        painter.drawArc(QRectF(9, 11.5, 9, 9), 0, 82 * 16)
    elif name == "paper":
        painter.drawRoundedRect(QRectF(4, 2, 12, 16), 2, 2)
        painter.drawLine(7, 7, 13, 7)
        painter.drawLine(7, 10, 13, 10)
        painter.drawLine(7, 13, 10, 13)
    elif name == "folder":
        painter.drawLine(3, 6, 3, 16)
        painter.drawLine(3, 16, 17, 16)
        painter.drawLine(17, 16, 17, 6)
        painter.drawLine(17, 6, 10, 6)
        painter.drawLine(10, 6, 8, 4)
        painter.drawLine(8, 4, 3, 4)
        painter.drawLine(3, 4, 3, 6)
        painter.drawLine(3, 8, 17, 8)
    elif name == "download":
        painter.drawLine(10, 3, 10, 12)
        painter.drawLine(6, 8, 10, 12)
        painter.drawLine(10, 12, 14, 8)
        painter.drawLine(3, 12, 3, 17)
        painter.drawLine(3, 17, 17, 17)
        painter.drawLine(17, 17, 17, 12)
    elif name == "graph":
        painter.drawLine(5, 6, 14, 5)
        painter.drawLine(5, 6, 10, 15)
        painter.drawLine(14, 5, 10, 15)
        for x, y in ((5, 6), (14, 5), (10, 15)):
            painter.setBrush(QColor("#e9eee7"))
            painter.drawEllipse(QRectF(x - 2, y - 2, 4, 4))
    elif name == "web":
        painter.drawEllipse(QRectF(3, 3, 14, 14))
        painter.drawEllipse(QRectF(7, 3, 6, 14))
        painter.drawLine(3, 10, 17, 10)
    elif name == "library":
        for x in (3, 8, 13):
            painter.drawRoundedRect(QRectF(x, 4, 3, 12), 1, 1)
        painter.drawLine(2, 17, 18, 17)
    elif name == "compare":
        painter.drawRoundedRect(QRectF(2, 4, 6, 12), 1, 1)
        painter.drawRoundedRect(QRectF(12, 4, 6, 12), 1, 1)
        painter.drawLine(8, 8, 12, 8)
        painter.drawLine(8, 12, 12, 12)
    elif name == "image":
        painter.drawRoundedRect(QRectF(3, 3, 14, 14), 2, 2)
        painter.drawEllipse(QRectF(6, 6, 3, 3))
        painter.drawLine(4, 15, 9, 10)
        painter.drawLine(9, 10, 12, 13)
        painter.drawLine(12, 13, 15, 10)
        painter.drawLine(15, 10, 17, 12)
    elif name == "chart":
        painter.drawLine(3, 3, 3, 17)
        painter.drawLine(3, 17, 18, 17)
        for x, y in ((6, 11), (10, 7), (14, 4)):
            painter.drawRoundedRect(QRectF(x, y, 2, 16 - y), 0.5, 0.5)
    else:
        painter.drawLine(3, 4, 3, 17)
        painter.drawLine(3, 17, 18, 17)
        painter.drawLine(5, 13, 9, 8)
        painter.drawLine(9, 8, 12, 10)
        painter.drawLine(12, 10, 17, 4)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)
