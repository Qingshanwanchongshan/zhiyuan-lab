"""Common visual language for the two comparison views."""

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QPainter, QColor, QPen, QPixmap
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from ..optimizer.quant_bench import SIDES

COLORS = {"original": "#58748e", "comparison": "#327354"}


def label(text="", style="compareHint", *, flexible=False):
    view = QLabel(objectName=style)
    view.setTextFormat(Qt.TextFormat.PlainText)
    view.setText(text)
    if flexible:
        view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        view.setMinimumWidth(28)
    return view


def button(text, action, style=""):
    control = QPushButton(text, objectName=style)
    control.setAutoDefault(False)
    control.setCursor(Qt.CursorShape.PointingHandCursor)
    control.clicked.connect(action)
    return control


def panel(padding=18):
    frame = QFrame(objectName="panel")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(padding, padding, padding, padding)
    layout.setSpacing(12)
    return frame, layout


def side_header(side, description="", trailing=None):
    row = QHBoxLayout()
    row.setSpacing(10)
    tag = label("A" if side == "original" else "B", "compareTag")
    tag.setProperty("side", side)
    tag.setFixedSize(29, 29)
    tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
    row.addWidget(tag)
    row.addWidget(label(SIDES[side], "compareTitle"))
    if description:
        row.addWidget(label(description))
    row.addStretch()
    if trailing is not None:
        row.addWidget(trailing)
    return row


class Choice(QComboBox):
    def __init__(self, title):
        super().__init__(objectName="compareChoice")
        self.setAccessibleName(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#64816d"), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x, y = self.width() - 14, self.height() // 2
        painter.drawLine(x - 3, y - 1, x, y + 2)
        painter.drawLine(x, y + 2, x + 3, y - 1)
        painter.end()


def model_icon(side, ready):
    icon = QPixmap(220, 180)
    icon.fill(Qt.GlobalColor.transparent)
    p = QPainter(icon)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(2, 2)
    ink = QColor(COLORS[side])
    pale = QColor("#e4edf6" if side == "original" else "#e0efe4")
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pale)
    p.drawEllipse(QRectF(8, 6, 92, 79))
    p.save()
    p.translate(47, 43)
    p.rotate(-13)
    p.setBrush(ink)
    p.drawRoundedRect(QRectF(-24, -29, 48, 58), 6, 6)
    p.restore()
    p.setBrush(Qt.GlobalColor.white)
    p.setPen(QPen(ink, 1.4))
    p.drawRoundedRect(QRectF(33, 11, 49, 60), 6, 6)
    p.setPen(QPen(ink, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(43, 23, 63, 23)
    p.drawLine(43, 30, 71, 30)
    p.setBrush(ink)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(26, 39, 43, 19), 4, 4)
    font = p.font()
    font.setPixelSize(10)
    font.setBold(True)
    p.setFont(font)
    p.setPen(Qt.GlobalColor.white)
    p.drawText(QRectF(26, 39, 43, 19), Qt.AlignmentFlag.AlignCenter, "GGUF")
    p.setPen(QPen(QColor("#ffffff"), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawEllipse(QPointF(79, 66), 13, 13)
    if ready:
        p.drawLine(74, 66, 78, 70)
        p.drawLine(78, 70, 85, 62)
    else:
        p.drawLine(74, 66, 84, 66)
        p.drawLine(79, 61, 79, 71)
    p.end()
    icon.setDevicePixelRatio(2)
    return icon


class ModelPicker(QPushButton):
    dropped = Signal(str)

    def __init__(self, side):
        super().__init__(objectName="modelPicker")
        self.side = side
        self.setProperty("side", side)
        self.setAccessibleName(f"选择{SIDES[side]}模型")
        self.setMinimumHeight(194)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        layout.setSpacing(7)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.addStretch()
        self.icon_label = label()
        self.title = label("", "pickerTitle", flexible=True)
        self.detail = label()
        for part in (self.icon_label, self.title, self.detail):
            part.setAlignment(Qt.AlignmentFlag.AlignCenter)
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(part)
        layout.addStretch()
        self.icons = [model_icon(side, ready) for ready in (False, True)]
        self.set_file("")

    def set_file(self, path):
        self.filename = Path(path).name if path else ""
        self.icon_label.setPixmap(self.icons[bool(self.filename)])
        self._title()
        self.setToolTip(path)
        self.detail.setText("点击更换模型" if path else "也可以将 GGUF 文件拖到这里")

    def _title(self):
        text = self.filename or f"点击选择{SIDES[self.side]}模型"
        self.title.setText(self.title.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle,
                                                               max(40, self.width() - 36)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._title()

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and urls[0].toLocalFile().lower().endswith(".gguf"):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.dropped.emit(event.mimeData().urls()[0].toLocalFile())
        event.acceptProposedAction()
