"""Explore document structure and frequent terms without leaving the canvas."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil, floor

import numpy as np

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import (
    QComboBox, QGraphicsObject, QGraphicsScene, QGraphicsView, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QStackedWidget,
    QVBoxLayout, QWidget,
)

from ..core.bm25 import default_tokenizer
from .chat_chrome import motion_enabled

KINDS = ("文档", "章节", "关键词")
COLORS = ("#6043b5", "#7859bb", "#277869")
BOUNDS = ((226, 72), (206, 60), (149, 38))
MAX_SECTIONS = 10
MAX_TERMS = 4
TERM_SPACING = 55
STOP_TERMS = {"一个", "可以", "这个", "我们", "进行"}


@dataclass(frozen=True)
class Node:
    label: str
    scope: tuple
    kind: int
    count: int = 0

    @property
    def description(self):
        return f"图中计入 {self.count} 次" if self.kind == 2 else KINDS[self.kind]

    @property
    def short_label(self):
        return self.label.rsplit(" / ", 1)[-1] if self.kind == 1 else self.label


class NodeCard(QGraphicsObject):
    def __init__(self, key, node, font):
        super().__init__()
        self.key, self.node = key, node
        self.font = QFont(font)
        self.state = "normal"
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{node.label}\n{node.description}")
        self.setZValue(1)

    def box(self):
        width, height = BOUNDS[self.node.kind]
        return QRectF(-width / 2, -height / 2, width, height)

    def boundingRect(self):
        return self.box().adjusted(-6, -6, 6, 8)

    def shape(self):
        path = QPainterPath()
        path.addRoundedRect(self.box(), 10, 10)
        return path

    def set_state(self, state):
        self.state = state
        self.setOpacity(.22 if state == "dim" else 1)
        self.update()

    def hoverEnterEvent(self, event):
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self.update()
        super().hoverLeaveEvent(event)

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        node = self.node
        box = self.box()
        accent = QColor(COLORS[node.kind])
        active = self.state == "selected" or self.isUnderMouse()
        root = node.kind == 0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(49, 30, 80, 18))
        painter.drawRoundedRect(box.translated(0, 3), 11, 11)
        painter.setBrush(accent if root else QColor("#ffffff"))
        painter.setPen(QPen(accent if active else QColor("#e2d9ef"), 2 if active else 1))
        painter.drawRoundedRect(box, 11 if node.kind < 2 else 9, 11 if node.kind < 2 else 9)
        if active:
            ring = QColor(accent)
            ring.setAlpha(65)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(ring, 3))
            painter.drawRoundedRect(box.adjusted(-3, -3, 3, 3), 13, 13)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e5d9ff") if root else accent)
        painter.drawEllipse(QPointF(box.left() + 15, 0), 3.5, 3.5)

        title_font = QFont(self.font)
        title_font.setPixelSize(15 if node.kind < 2 else 13)
        title_font.setBold(node.kind < 2)
        painter.setFont(title_font)
        painter.setPen(QColor("#ffffff") if root else QColor("#302647"))
        text = box.adjusted(27, 0, -36 if node.kind == 2 else -10, 0)
        if node.kind < 2:
            text.setBottom(-2)
        label = painter.fontMetrics().elidedText(node.short_label, Qt.TextElideMode.ElideRight, int(text.width()))
        painter.drawText(text, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
        meta_font = QFont(self.font)
        meta_font.setPixelSize(11)
        painter.setFont(meta_font)
        painter.setPen(QColor("#eee7ff") if root else accent)
        if node.kind == 2:
            painter.drawText(box.adjusted(0, 0, -10, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             str(node.count))
        else:
            painter.drawText(QRectF(text.left(), 0, text.width(), box.height() / 2 - 4),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, KINDS[node.kind])


class GraphView(QGraphicsView):
    selected = Signal(object)
    focused = Signal(object)
    scale_changed = Signal(float)

    def __init__(self, scene):
        super().__init__(scene)
        self.setObjectName("graphCanvas")
        self.setAccessibleName("文档关系图谱，可通过搜索选择节点")
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.pan_origin = None
        self.camera = QVariantAnimation(self)
        self.camera.setDuration(260)
        self.camera.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.camera.valueChanged.connect(self.move_camera)

    def drawBackground(self, painter, rect):
        painter.fillRect(rect, QColor("#fcfaff"))
        if self.transform().m11() < .43:
            return
        spacing = 24
        columns = range(floor(rect.left() / spacing), ceil(rect.right() / spacing))
        rows = range(floor(rect.top() / spacing), ceil(rect.bottom() / spacing))
        painter.setPen(QPen(QColor("#ddd3ee"), 1))
        painter.drawPoints([QPointF(x * spacing, y * spacing) for y in rows for x in columns])

    def mousePressEvent(self, event):
        self.camera.stop()
        self.pan_origin = event.position().toPoint() if event.button() == Qt.MouseButton.LeftButton else None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        point = event.position().toPoint()
        if self.pan_origin is not None and (point - self.pan_origin).manhattanLength() < 5:
            item = self.itemAt(point)
            self.selected.emit(item.key if isinstance(item, NodeCard) else None)
        self.pan_origin = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and isinstance(item, NodeCard):
            self.focused.emit(item.key)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        steps = event.angleDelta().y()
        if steps:
            self.zoom(1.13 ** (steps / 120))
            event.accept()
        else:
            super().wheelEvent(event)

    def zoom(self, factor):
        self.camera.stop()
        current = self.transform().m11()
        scale = min(3.5, max(.18, current * factor))
        self.scale(scale / current, scale / current)
        self.scale_changed.emit(scale)

    def fit_graph(self, rect):
        self.camera.stop()
        if rect.isEmpty() or self.viewport().width() < 20:
            return
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        if self.transform().m11() > 1.25:
            self.setTransform(QTransform.fromScale(1.25, 1.25))
            self.centerOn(rect.center())
        self.scale_changed.emit(self.transform().m11())

    def focus_node(self, point):
        self.camera.stop()
        scale = self.transform().m11()
        self.camera_start = (self.mapToScene(self.viewport().rect().center()), scale)
        self.camera_end = (point, max(scale, 1.0))
        if motion_enabled() and self.isVisible():
            self.camera.setStartValue(0.0)
            self.camera.setEndValue(1.0)
            self.camera.start()
        else:
            self.move_camera(1.0)

    def move_camera(self, progress):
        start, scale = self.camera_start
        end, target = self.camera_end
        zoom = scale + (target - scale) * progress
        self.setTransform(QTransform.fromScale(zoom, zoom))
        self.centerOn(start + (end - start) * progress)
        self.scale_changed.emit(zoom)


class GraphPage(QWidget):
    scope_selected = Signal(object)
    import_requested = Signal()

    def __init__(self, service):
        super().__init__()
        self.service = service
        self.tokenize = default_tokenizer()
        self.nodes, self.cards, self.edges = {}, {}, {}
        self.neighbors = defaultdict(list)
        self.selected = None
        self.drawn_document = None
        self.drawn_blocks = None
        self.section_limit = MAX_SECTIONS
        self.graph_bounds = QRectF()
        self.fit_pending = False
        self.matches = []

        toolbar = QWidget(objectName="graphToolbar")
        controls = QHBoxLayout(toolbar)
        controls.setContentsMargins(12, 9, 12, 9)
        controls.addWidget(QLabel("文档", objectName="sectionTitle"))
        self.documents = QComboBox()
        self.documents.setAccessibleName("图谱文档")
        self.documents.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.documents.setMinimumContentsLength(10)
        self.documents.setMaximumWidth(290)
        self.documents.currentIndexChanged.connect(self.draw)
        controls.addWidget(self.documents, 1)
        self.search = QLineEdit(placeholderText="搜索画布上的章节或关键词")
        self.search.setAccessibleName("搜索图谱")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.search_graph)
        self.search.returnPressed.connect(self.focus_match)
        controls.addWidget(self.search, 2)
        self.layout_mode = QComboBox()
        self.layout_mode.setAccessibleName("图谱布局")
        self.layout_mode.addItems(("结构视图", "关系视图"))
        self.layout_mode.setToolTip("结构视图按章节排列；关系视图合并不同章节中的相同关键词。")
        self.layout_mode.currentIndexChanged.connect(lambda _: self.draw(force=True))
        controls.addWidget(self.layout_mode)
        self.terms = QPushButton("关键词", checkable=True)
        self.terms.setChecked(True)
        self.terms.toggled.connect(lambda _: self.draw(force=True))
        controls.addWidget(self.terms)
        self.details = QPushButton("详情", checkable=True)
        self.details.setChecked(True)
        controls.addWidget(self.details)

        self.scene = QGraphicsScene(self)
        self.view = GraphView(self.scene)
        self.view.selected.connect(self.select_node)
        self.view.focused.connect(self.focus)
        self.view.scale_changed.connect(lambda value: self.zoom_label.setText(f"{value:.0%}"))

        self.empty = self.make_empty()
        self.canvas = QStackedWidget(objectName="graphFrame")
        self.canvas.addWidget(self.empty)
        self.canvas.addWidget(self.view)
        self.inspector = self.make_inspector()
        self.details.toggled.connect(self.inspector.setVisible)
        content = QHBoxLayout()
        content.setSpacing(10)
        content.addWidget(self.canvas, 1)
        content.addWidget(self.inspector)

        footer = QHBoxLayout()
        self.caption = QLabel(objectName="muted")
        self.caption.setWordWrap(True)
        footer.addWidget(self.caption, 1)
        self.more_sections = self.button("更多章节", self.show_more_sections, footer)
        self.zoom_out = self.button("−", lambda: self.view.zoom(1 / 1.18), footer, "缩小图谱")
        self.zoom_label = QLabel("100%", objectName="graphZoom")
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setMinimumWidth(53)
        footer.addWidget(self.zoom_label)
        self.zoom_in = self.button("+", lambda: self.view.zoom(1.18), footer, "放大图谱")
        self.fit = self.button("适应画布", self.fit_graph, footer)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(toolbar)
        layout.addLayout(content, 1)
        layout.addLayout(footer)

    @staticmethod
    def button(label, action, layout, accessible=""):
        button = QPushButton(label)
        if accessible:
            button.setAccessibleName(accessible)
            button.setToolTip(accessible)
        button.clicked.connect(action)
        layout.addWidget(button)
        return button

    def make_empty(self):
        empty = QWidget(objectName="graphEmpty")
        layout = QVBoxLayout(empty)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.addStretch()
        title = QLabel("从文档开始探索", objectName="graphEmptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        note = QLabel("导入资料后，可沿章节和关键词定位原文。", objectName="muted")
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addSpacing(12)
        button = QPushButton("导入资料", objectName="primary")
        button.clicked.connect(self.import_requested.emit)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()
        return empty

    def make_inspector(self):
        container = QWidget(objectName="graphInspector")
        container.setFixedWidth(218)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(14, 15, 14, 14)
        layout.setSpacing(8)
        self.detail_type = QLabel("节点详情", objectName="graphDetailType")
        self.detail_title = QLabel("选择一个节点", objectName="graphDetailTitle")
        self.detail_title.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_title.setWordWrap(True)
        self.detail_body = QLabel(objectName="muted")
        self.detail_body.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_body.setWordWrap(True)
        layout.addWidget(self.detail_type)
        layout.addWidget(self.detail_title)
        layout.addWidget(self.detail_body)
        self.related_label = QLabel("相连节点", objectName="sectionTitle")
        self.related = QListWidget(objectName="graphRelated")
        self.related.setAccessibleName("相连节点和搜索结果")
        self.related.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.related.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.related.itemActivated.connect(self.open_related)
        self.related.itemClicked.connect(self.open_related)
        layout.addWidget(self.related_label)
        layout.addWidget(self.related, 1)
        actions = QHBoxLayout()
        self.focus_button = self.button("聚焦", lambda: self.focus(self.selected), actions)
        self.ask = self.button("用此范围问答", self.ask_with_scope, actions)
        self.ask.setObjectName("primary")
        layout.addLayout(actions)
        legend = QHBoxLayout()
        for color, name in zip(COLORS, KINDS):
            label = QLabel(f"● {name}")
            label.setStyleSheet(f"color: {color}; font-size: 11px")
            legend.addWidget(label)
        layout.addLayout(legend)
        return container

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

    def draw(self, _index=None, *, force=False):
        doc_id = self.documents.currentData()
        blocks = tuple(self.service.store.blocks.get(doc_id, ()))
        if not force and (doc_id, blocks) == (self.drawn_document, self.drawn_blocks):
            return
        if doc_id != self.drawn_document:
            self.section_limit = MAX_SECTIONS
        self.drawn_document, self.drawn_blocks = doc_id, blocks
        self.selected = None
        self.view.camera.stop()
        self.scene.clear()
        self.nodes.clear()
        self.cards.clear()
        self.edges.clear()
        self.neighbors.clear()
        self.matches.clear()
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.canvas.setCurrentIndex(int(bool(doc_id)))
        self.inspector.setVisible(bool(doc_id) and self.details.isChecked())
        self.details.setEnabled(bool(doc_id))
        for control in (self.search, self.layout_mode, self.terms, self.zoom_in, self.zoom_out, self.fit):
            control.setEnabled(bool(doc_id))
        if not doc_id:
            self.caption.clear()
            self.more_sections.hide()
            self.update_inspector()
            return

        sections = defaultdict(Counter)
        for block in blocks:
            sections[block.heading_path].update(
                term for term in self.tokenize(block.text)
                if len(term) >= 2 and term.isalnum() and term not in STOP_TERMS
            )
        self.build_scene(doc_id, sections)
        self.update_inspector()
        self.fit_pending = True
        QTimer.singleShot(0, self.fit_if_pending)

    def build_scene(self, doc_id, sections):
        visible = list(sections.items())[:self.section_limit]
        self.more_sections.setVisible(len(visible) < len(sections))
        if self.layout_mode.currentIndex() == 1:
            self.build_network(doc_id, visible)
        else:
            self.build_structure(doc_id, visible)
        self.graph_bounds = self.scene.itemsBoundingRect().adjusted(-28, -24, 28, 24)
        self.scene.setSceneRect(self.graph_bounds.adjusted(-650, -650, 650, 650))
        counted = sum(node.kind == 2 for node in self.nodes.values())
        coverage = (f"{len(visible)} / {len(sections)} 个章节" if len(visible) < len(sections)
                    else f"{len(visible)} 个章节")
        summary = f"{coverage} · {counted} 个高频词"
        if self.layout_mode.currentIndex() == 1:
            shared = sum(self.nodes[key].kind == 2 and len(adjacent) > 1 for key, adjacent in self.neighbors.items())
            summary += f" · {shared} 个跨章节词"
        self.caption.setText(f"{summary} · 滚轮缩放，拖动空白平移")

    def frequent_terms(self, counts):
        if not self.terms.isChecked():
            return []
        return [(term, count) for term, count in counts.most_common(MAX_TERMS) if count >= 2]

    def build_structure(self, doc_id, visible):
        branches = []
        for heading, counts in visible:
            terms = self.frequent_terms(counts)
            branches.append((heading, terms, max(80, TERM_SPACING * len(terms) + 12)))
        height = sum(row[2] for row in branches)
        self.add_node(Node(self.documents.currentText(), (doc_id, None, ""), 0), 124, height / 2)
        y = 0
        for heading, terms, band in branches:
            middle = y + band / 2
            parent = self.add_node(Node(" / ".join(heading) or "正文", (doc_id, heading, ""), 1), 415, middle)
            self.connect_nodes(0, parent)
            for index, (term, count) in enumerate(terms):
                dy = (index - (len(terms) - 1) / 2) * TERM_SPACING
                key = self.add_node(Node(term, (doc_id, heading, term), 2, count), 690, middle + dy)
                self.connect_nodes(parent, key)
            y += band

    def build_network(self, doc_id, visible):
        self.add_node(Node(self.documents.currentText(), (doc_id, None, ""), 0), 0, 0)
        terms_by_chapter = defaultdict(list)
        for heading, counts in visible:
            chapter = self.add_node(Node(" / ".join(heading) or "正文", (doc_id, heading, ""), 1), 0, 0)
            self.connect_nodes(0, chapter)
            for term, count in self.frequent_terms(counts):
                terms_by_chapter[term].append((chapter, heading, count))
        for term, occurrences in terms_by_chapter.items():
            heading = occurrences[0][1] if len(occurrences) == 1 else None
            count = sum(row[2] for row in occurrences)
            key = self.add_node(Node(term, (doc_id, heading, term), 2, count), 0, 0)
            for chapter, _, _ in occurrences:
                self.connect_nodes(chapter, key)
        self.arrange_network()

    def arrange_network(self):
        size = len(self.cards)
        if size < 2:
            return
        angles = np.arange(size) * (2 * np.pi / size)
        radius = 60 * np.sqrt(size) if size <= 160 else 43 * size
        positions = np.column_stack((np.cos(angles), np.sin(angles))) * radius
        positions[0] = 0
        if size <= 160:
            self.relax_network(positions)
        for key, point in enumerate(positions):
            self.cards[key].setPos(*point)
        for edge in self.edges:
            self.update_edge(edge)

    def relax_network(self, positions):
        first, second = np.array(list(self.edges)).T
        # Weight vertical spacing by the card aspect ratio.
        spacing = 196
        for step in range(56):
            delta = positions[:, None, :] - positions[None, :, :]
            delta[:, :, 1] *= 2
            distance = np.maximum(np.linalg.norm(delta, axis=2), 1)
            repulsion = (spacing / distance) ** 2
            displacement = (delta * repulsion[:, :, None]).sum(axis=1)
            springs = delta[first, second]
            spring_strength = np.linalg.norm(springs, axis=1) / spacing
            force = springs * spring_strength[:, None]
            np.add.at(displacement, first, -force)
            np.add.at(displacement, second, force)
            displacement[:, 1] *= .5
            displacement -= positions * .20
            magnitude = np.maximum(np.linalg.norm(displacement, axis=1), 1)
            temperature = 38 * (1 - step / 56)
            positions += displacement / magnitude[:, None] * np.minimum(magnitude, temperature)[:, None]

    def show_more_sections(self):
        self.section_limit += MAX_SECTIONS
        self.draw(force=True)

    def add_node(self, node, x, y):
        key = len(self.nodes)
        self.nodes[key] = node
        card = NodeCard(key, node, self.font())
        self.scene.addItem(card)
        card.setPos(x, y)
        self.cards[key] = card
        return key

    def connect_nodes(self, first, second):
        self.neighbors[first].append(second)
        self.neighbors[second].append(first)
        pair = (first, second)
        self.edges[pair] = self.scene.addPath(QPainterPath(), QPen(QColor("#c8b8df"), 1.3))
        self.update_edge(pair)

    def update_edge(self, pair, active=False, dim=False):
        first, second = pair
        start_card, end_card = self.cards[first], self.cards[second]
        start, end = start_card.pos(), end_card.pos()
        tree = self.layout_mode.currentIndex() == 0
        if tree:
            start += QPointF(start_card.box().right(), 0)
            end += QPointF(end_card.box().left(), 0)
        path = QPainterPath(start)
        if tree:
            half = (end.x() - start.x()) * .53
            path.cubicTo(start + QPointF(half, 0), end - QPointF(half, 0), end)
        else:
            path.lineTo(end)
        edge = self.edges[pair]
        edge.setPath(path)
        edge.setPen(QPen(QColor(COLORS[self.nodes[second].kind]) if active else QColor("#c8b8df"), 2 if active else 1.3))
        edge.setOpacity(.2 if dim else 1)

    def select_node(self, key):
        self.selected = key if key in self.nodes else None
        self.update_highlights()
        self.update_inspector()

    def update_highlights(self):
        visible = set(self.matches) if self.search.text().strip() else set(self.nodes)
        if self.selected is not None:
            neighborhood = {self.selected, *self.neighbors[self.selected]}
            if not self.search.text().strip():
                visible = neighborhood
            else:
                visible.update(neighborhood)
        for key, card in self.cards.items():
            card.set_state("selected" if key == self.selected else "normal" if key in visible else "dim")
        for pair in self.edges:
            first, second = pair
            self.update_edge(pair, self.selected in pair, first not in visible or second not in visible)

    def search_graph(self, text):
        term = text.strip().casefold()
        self.matches = [key for key, node in self.nodes.items() if term in node.label.casefold()] if term else []
        self.selected = None
        self.update_highlights()
        self.update_inspector()

    def focus_match(self):
        if self.matches:
            self.focus(self.matches[0])

    def focus(self, key):
        if key in self.cards:
            self.select_node(key)
            self.details.setChecked(True)
            self.view.focus_node(self.cards[key].pos())

    def fit_graph(self):
        self.view.fit_graph(self.graph_bounds)

    def fit_if_pending(self):
        if self.isVisible() and self.fit_pending:
            self.fit_pending = False
            self.fit_graph()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.fit_if_pending)

    def update_inspector(self):
        self.related.clear()
        node = self.nodes.get(self.selected)
        self.ask.setEnabled(node is not None)
        self.focus_button.setEnabled(node is not None)
        if node:
            self.detail_type.setText(KINDS[node.kind])
            self.detail_title.setText(node.label)
            linked = self.neighbors[self.selected]
            if node.kind == 2:
                self.detail_body.setText(f"连接 {len(linked)} 个章节 · 图中计入 {node.count} 次")
            else:
                self.detail_body.setText(f"{len(linked)} 个相连节点")
            self.related_label.setText("相连节点")
            keys = linked
        else:
            search = self.search.text().strip()
            self.detail_type.setText("图谱浏览")
            self.detail_title.setText(f"{len(self.matches)} 个匹配节点" if search else "选择一个节点")
            self.detail_body.setText("按 Enter 聚焦首个结果。" if self.matches else
                                     "试试章节名称中的其他字词。" if search else
                                     "点击节点查看关系，或用选中的范围继续问答。")
            self.related_label.setText("搜索结果" if search else "章节")
            keys = self.matches if search else self.neighbors.get(0, [])
        for key in keys:
            related = self.nodes[key]
            item = QListWidgetItem(f"{KINDS[related.kind]}  ·  {related.short_label}")
            item.setToolTip(related.label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.related.addItem(item)

    def open_related(self, item):
        self.focus(item.data(Qt.ItemDataRole.UserRole))

    def ask_with_scope(self):
        if self.selected in self.nodes:
            self.scope_selected.emit(self.nodes[self.selected].scope)
