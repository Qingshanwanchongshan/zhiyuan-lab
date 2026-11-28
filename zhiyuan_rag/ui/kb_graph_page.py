"""当前文档的章节与高频词图。"""

from collections import Counter, defaultdict
from math import cos, pi, sin

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor, QBrush, QPen
from PySide6.QtWidgets import QComboBox, QGraphicsScene, QGraphicsView, QLabel, QVBoxLayout, QWidget

from ..core.bm25 import default_tokenizer


class GraphView(QGraphicsView):
    selected = Signal(object)

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item is not None and item.data(0) is not None:
            self.selected.emit(item.data(0))
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        scale = self.transform().m11() * factor
        if 0.25 <= scale <= 4:
            self.scale(factor, factor)
        event.accept()


class GraphPage(QWidget):
    scope_selected = Signal(object)

    def __init__(self, service):
        super().__init__()
        self.service = service
        self.tokenize = default_tokenizer()
        self.documents = QComboBox()
        self.documents.currentIndexChanged.connect(self.draw)
        self.scene = QGraphicsScene(self)
        self.view = GraphView(self.scene)
        self.view.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.view.selected.connect(self.scope_selected.emit)
        self.caption = QLabel("选择已导入的文档，点节点筛选问答")
        layout = QVBoxLayout(self)
        layout.addWidget(self.documents)
        layout.addWidget(self.caption)
        layout.addWidget(self.view, 1)

    def refresh(self):
        current = self.documents.currentData()
        self.documents.blockSignals(True)
        self.documents.clear()
        for key, record in self.service.store.documents.items():
            self.documents.addItem(record.title, key)
        index = self.documents.findData(current)
        if index >= 0:
            self.documents.setCurrentIndex(index)
        self.documents.blockSignals(False)
        self.draw()

    def node(self, x, y, label, scope, color, tooltip):
        point = self.scene.addEllipse(x - 6, y - 6, 12, 12, QPen(), QBrush(QColor(color)))
        point.setData(0, scope)
        text = self.scene.addSimpleText(label)
        text.setPos(x + 8, y - 11)
        text.setData(0, scope)
        for item in (point, text):
            item.setZValue(1)
            item.setToolTip(tooltip)

    def draw(self):
        self.scene.clear()
        doc_id = self.documents.currentData()
        if not doc_id:
            return
        sections = defaultdict(Counter)
        for block in self.service.store.blocks[doc_id]:
            sections[block.heading_path].update(
                term for term in self.tokenize(block.text) if len(term) >= 2 and term.isalnum()
                and term not in {"一个", "可以", "这个", "我们", "进行"}
            )
        visible = list(sections.items())[:10]
        self.caption.setText(f"显示 {len(visible)} / {len(sections)} 个章节 · 每章最多 4 个高频词")
        self.node(0, 0, self.documents.currentText()[:20], (doc_id, None, ""), "#28786e", "文档")
        for index, (heading, words) in enumerate(visible):
            angle = 2 * pi * index / len(visible)
            x, y = 245 * cos(angle), 190 * sin(angle)
            self.scene.addLine(0, 0, x, y)
            label = " / ".join(heading) or "正文"
            self.node(x, y, label[:20], (doc_id, heading, ""), "#536b9c", label)
            for offset, (term, count) in enumerate(words.most_common(4)):
                if count < 2:
                    break
                a = angle + (offset - 1.5) * 0.45
                tx, ty = x + 105 * cos(a), y + 105 * sin(a)
                self.scene.addLine(x, y, tx, ty)
                self.node(tx, ty, term[:18], (doc_id, heading, term), "#a87334", f"章节词频 {count}")
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-25, -25, 25, 25))
