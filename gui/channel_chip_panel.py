"""Compact chip panel for choosing which channels the Time Series tab shows.

Pure view over ChannelSelectionModel: it renders the model and sends intents
back. Chips and headers hold no selection truth; their visual state is a
render cache refreshed from the model on every notification.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from PyQt6.QtCore import QPoint, QPointF, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QLayoutItem, QLineEdit, QPushButton,
    QToolButton, QVBoxLayout, QWidget, QWidgetItem,
)

from data_processing.channel_selection import (
    ChannelDescriptor, ChannelKind, ChannelSelectionModel, TriState,
)

MAX_COLLAPSED_ROWS = 3
FILTER_MIN_CHANNELS = 40
MIN_PLACEMENTS_FOR_SIDE_BUTTONS = 2
CHIP_PAD_X = 8
CHIP_MIN_WIDTH = 28
DIVIDER_HEIGHT = 18
BOX_SIZE = 13
GAP = 5
PAD_X = 6
PAD_Y_TOTAL = 8
FLOW_SPACING_X = 6
FLOW_SPACING_Y = 4
GROUP_SPACING = 4
CORNER_RADIUS = 4
EMPTY_TEXT = "No channels configured. Select sensors or channels in the Board panel."
SOLO_SUFFIX = "  ·  solo (Ctrl-click to restore)"
FORCE_TITLE = "Force"

CHECK_WIDTH = 1.8
CHIP_BG_ON = QColor("#3f4f61")
CHIP_BG_OFF = QColor("#ffffff")
CHIP_BORDER_ON = QColor("#3f4f61")
CHIP_BORDER_OFF = QColor("#aeb7c1")
CHIP_BORDER_HOVER = QColor("#8a96a3")
CHIP_TEXT_ON = QColor("#ffffff")
CHIP_TEXT_OFF = QColor("#657080")
TEXT_ON = QColor("#1f2933")
HEADER_ACTION_STYLE = (
    "QToolButton#headerAction { padding: 1px 9px; border: 1px solid transparent; border-radius: 3px; color: #1f2933; }"
    "QToolButton#headerAction:hover { background: #e3e8ee; border-color: #c4cad1; }"
    "QToolButton#headerAction:pressed { background: #d3dae2; }"
)
DIVIDER_COLOR = "#c4cad1"
HEADER_BOX_BORDER = QColor("#666666")
MUTED_LABEL_COLOR = "#888888"
CHECK_POINTS = ((0.2, 0.5), (0.43, 0.72), (0.8, 0.28))


# ---------------------------------------------------------------- flow layout
@dataclass
class _FlowEntry:
    item: QLayoutItem
    starts_row: bool


class FlowLayout(QLayout):
    """Left-to-right wrapping layout. `max_rows` caps the reported height; items
    past it are laid out below and clipped by the parent widget. Optionally justified."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._entries: list[_FlowEntry] = []
        self._max_rows: Optional[int] = None
        self._is_justified = False
        self.setContentsMargins(0, 0, 0, 0)

    def add_widget(self, widget: QWidget, starts_row: bool = False) -> None:
        self.addChildWidget(widget)
        self._entries.append(_FlowEntry(QWidgetItem(widget), starts_row))
        self.invalidate()

    def addItem(self, item: QLayoutItem) -> None:
        self._entries.append(_FlowEntry(item, False))

    def count(self) -> int:
        return len(self._entries)

    def itemAt(self, index: int) -> Optional[QLayoutItem]:
        return self._entries[index].item if 0 <= index < len(self._entries) else None

    def takeAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._entries):
            return self._entries.pop(index).item
        return None

    def set_justified(self, is_justified: bool) -> None:
        """Spread each full row (and a lone row) across the whole width."""
        if is_justified != self._is_justified:
            self._is_justified = is_justified
            self.invalidate()

    def set_max_rows(self, rows: Optional[int]) -> None:
        if rows != self._max_rows:
            self._max_rows = rows
            self.invalidate()

    def row_count(self, width: int) -> int:
        return len(self._row_bottoms(width))

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        bottoms = self._row_bottoms(width)
        shown = len(bottoms) if self._max_rows is None else min(self._max_rows, len(bottoms))
        return bottoms[shown - 1] + self.contentsMargins().bottom()

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._row_bottoms(rect.width(), rect.topLeft())

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        sizes = [e.item.minimumSize() for e in self._entries if not e.item.isEmpty()]
        margins = self.contentsMargins()
        width = max((s.width() for s in sizes), default=0) + margins.left() + margins.right()
        height = max((s.height() for s in sizes), default=0) + margins.top() + margins.bottom()
        return QSize(width, height)

    def _split_rows(self, width: int) -> list[list[tuple[_FlowEntry, QSize]]]:
        """Break the items into rows that fit `width`."""
        margins = self.contentsMargins()
        left, right_edge = margins.left(), width - margins.right()
        rows: list[list[tuple[_FlowEntry, QSize]]] = []
        current: list[tuple[_FlowEntry, QSize]] = []
        x = left
        for entry in self._entries:
            if entry.item.isEmpty():
                continue
            size = entry.item.sizeHint()
            if current and (entry.starts_row or x + size.width() > right_edge):
                rows.append(current)
                current, x = [], left
            current.append((entry, size))
            x += size.width() + FLOW_SPACING_X
        rows.append(current)
        return rows

    def _row_bottoms(self, width: int, origin: Optional[QPoint] = None) -> list[int]:
        """Lay items out in rows; return each row's bottom y. Places items when `origin` is given."""
        margins = self.contentsMargins()
        rows = self._split_rows(width)
        y, bottoms = margins.top(), []
        for index, row in enumerate(rows):
            row_height = max((size.height() for _, size in row), default=0)
            if origin is not None:
                is_spread = self._is_justified and (index < len(rows) - 1 or len(rows) == 1)
                self._place_row(row, origin, y, row_height, width, is_spread)
            bottoms.append(y + row_height)
            y += row_height + FLOW_SPACING_Y
        return bottoms

    def _place_row(self, row, origin: QPoint, y: int, row_height: int, width: int, is_spread: bool) -> None:
        """Place one row, centred vertically; a spread row shares its spare width between the gaps."""
        margins = self.contentsMargins()
        left, right_edge = margins.left(), width - margins.right()
        gap = FLOW_SPACING_X
        if is_spread and len(row) > 1:
            used = sum(size.width() for _, size in row)
            gap = max(FLOW_SPACING_X, (right_edge - left - used) // (len(row) - 1))
        x = left
        for entry, size in row:
            top = y + (row_height - size.height()) // 2
            entry.item.setGeometry(QRect(origin + QPoint(x, top), size))
            x += size.width() + gap

    def clear(self) -> None:
        while self._entries:
            widget = self._entries.pop().item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.invalidate()


# ---------------------------------------------------------------- buttons
class _MarkedButton(QToolButton):
    """Button drawn as [mark] text. Emits activated(is_solo) on click or Space/Enter;
    holds no checked state of its own."""

    activated = pyqtSignal(bool)

    def __init__(self, text: str, tooltip: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        text_width = QFontMetrics(self.font()).horizontalAdvance(self.text())
        height = max(self.fontMetrics().height() + PAD_Y_TOTAL, BOX_SIZE + 2)
        return QSize(PAD_X + BOX_SIZE + GAP + text_width + PAD_X, height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def mousePressEvent(self, event) -> None:
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        is_inside = self.rect().contains(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and is_inside:
            is_solo = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            self.activated.emit(is_solo)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.activated.emit(False)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_background(painter)
        self._paint_mark(painter, self._mark_rect())
        self._paint_text(painter)
        if self.hasFocus():
            painter.setPen(QPen(CHIP_BORDER_HOVER, 1, Qt.PenStyle.DotLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)  # the mark left a fill brush that would wipe the content
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), CORNER_RADIUS, CORNER_RADIUS)

    def _mark_rect(self) -> QRect:
        top = (self.height() - BOX_SIZE) // 2
        return QRect(PAD_X, top, BOX_SIZE, BOX_SIZE)

    def _paint_text(self, painter: QPainter) -> None:
        painter.setPen(self._text_color())
        left = PAD_X + BOX_SIZE + GAP
        area = QRect(left, 0, self.width() - left, self.height())
        painter.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())

    def _paint_background(self, painter: QPainter) -> None:
        """Default: no background."""

    def _text_color(self) -> QColor:
        return TEXT_ON

    def _paint_mark(self, painter: QPainter, rect: QRect) -> None:
        raise NotImplementedError


def _draw_check(painter: QPainter, rect: QRect, color: QColor, width: float = 1.6) -> None:
    painter.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    points = [QPointF(rect.x() + fx * rect.width(), rect.y() + fy * rect.height()) for fx, fy in CHECK_POINTS]
    painter.drawPolyline(points)


class ChannelChip(_MarkedButton):
    """One channel as a single pill: filled when shown, hollow when hidden."""

    def __init__(self, descriptor: ChannelDescriptor, parent: Optional[QWidget] = None) -> None:
        text = descriptor.placement if descriptor.kind is ChannelKind.SENSOR and descriptor.placement else descriptor.label
        super().__init__(text, descriptor.label, parent)
        self.descriptor = descriptor
        self._is_shown = False

    @property
    def is_shown(self) -> bool:
        return self._is_shown

    def set_shown(self, is_shown: bool) -> None:
        if is_shown != self._is_shown:
            self._is_shown = is_shown
            self.update()

    def sizeHint(self) -> QSize:
        text_width = QFontMetrics(self.font()).horizontalAdvance(self.text())
        return QSize(max(CHIP_MIN_WIDTH, text_width + 2 * CHIP_PAD_X), self.fontMetrics().height() + PAD_Y_TOTAL)

    def _text_color(self) -> QColor:
        return CHIP_TEXT_ON if self._is_shown else CHIP_TEXT_OFF

    def _paint_background(self, painter: QPainter) -> None:
        border = CHIP_BORDER_ON if self._is_shown else CHIP_BORDER_OFF
        if self.underMouse():
            border = CHIP_BORDER_HOVER
        painter.setPen(QPen(border, 1))
        painter.setBrush(CHIP_BG_ON if self._is_shown else CHIP_BG_OFF)
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), CORNER_RADIUS, CORNER_RADIUS)

    def _paint_mark(self, painter: QPainter, rect: QRect) -> None:
        """No mark: the fill carries the state."""

    def _paint_text(self, painter: QPainter) -> None:
        painter.setPen(self._text_color())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())


class TriStateHeader(_MarkedButton):
    """Bold group / array label with an all / some / none checkbox."""

    def __init__(self, text: str, tooltip: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, tooltip, parent)
        font = self.font()
        font.setBold(True)
        self.setFont(font)
        self._state = TriState.NONE

    @property
    def state(self) -> TriState:
        return self._state

    def set_state(self, state: TriState) -> None:
        if state is not self._state:
            self._state = state
            self.update()

    def _paint_mark(self, painter: QPainter, rect: QRect) -> None:
        painter.setPen(QPen(HEADER_BOX_BORDER, 1.5))
        painter.setBrush(QColor("white"))
        painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), 2, 2)
        if self._state is TriState.ALL:
            _draw_check(painter, rect, TEXT_ON, CHECK_WIDTH)
        elif self._state is TriState.SOME:
            mid = rect.center().y()
            painter.drawLine(rect.x() + 3, mid, rect.right() - 3, mid)


# ---------------------------------------------------------------- panel
class ChannelChipPanel(QWidget):
    """Compact multi-row chip selector bound to a ChannelSelectionModel."""

    def __init__(
        self,
        model: ChannelSelectionModel,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._model = model
        self._is_alive = True
        self._is_syncing = False
        self._has_pending_sync = False
        self._is_expanded = False
        self._visible_snapshot: Optional[tuple] = None
        self._chips: dict = {}
        self._group_boxes: list[tuple[QWidget, list[ChannelChip]]] = []
        self._headers: list[tuple[TriStateHeader, tuple]] = []
        self._side_buttons: dict[str, QToolButton] = {}
        self._build_skeleton()
        self.destroyed.connect(self._mark_dead)
        model.subscribe(self._on_model_changed)
        self._sync()

    # -- read access (tests, hosts) --------------------------------------
    @property
    def chips(self) -> dict:
        return dict(self._chips)

    @property
    def headers(self) -> list[TriStateHeader]:
        return [header for header, _keys in self._headers]

    @property
    def side_buttons(self) -> dict[str, QToolButton]:
        return dict(self._side_buttons)

    @property
    def count_label(self) -> QLabel:
        return self._count_label

    @property
    def filter_edit(self) -> QLineEdit:
        return self._filter_edit

    @property
    def show_more_button(self) -> QPushButton:
        return self._more_button

    @property
    def empty_label(self) -> QLabel:
        return self._empty_label

    @property
    def is_collapsed(self) -> bool:
        return self._body_flow._max_rows is not None

    # -- skeleton --------------------------------------------------------
    def _build_skeleton(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 2, 6, 0)
        outer.setSpacing(FLOW_SPACING_Y)
        self._header = self._build_header()
        self._body = QWidget()
        self._body_flow = FlowLayout(self._body)
        self._more_button = QPushButton()
        self._more_button.setFlat(True)
        self._more_button.clicked.connect(self._toggle_expanded)
        self._empty_label = QLabel(EMPTY_TEXT)
        self._empty_label.setStyleSheet(f"color: {MUTED_LABEL_COLOR};")
        for widget in (self._header, self._body, self._more_button, self._empty_label):
            outer.addWidget(widget)
        outer.addStretch(1)

    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setStyleSheet(HEADER_ACTION_STYLE)
        flow = FlowLayout(header)
        title = QLabel("Channels")
        title.setStyleSheet("font-weight: bold;")
        flow.add_widget(title)
        for text, intent in (("All", self._model.select_all), ("None", self._model.select_none), ("Invert", self._model.invert)):
            flow.add_widget(self._action_button(text, intent))
        self._sides_box = QWidget()
        QHBoxLayout(self._sides_box).setContentsMargins(0, 0, 0, 0)
        flow.add_widget(self._sides_box)
        self._count_label = QLabel()
        flow.add_widget(self._count_label)
        self._filter_edit = QLineEdit()
        self._filter_edit.setPlaceholderText("Filter")
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.textChanged.connect(self._apply_filter)
        flow.add_widget(self._filter_edit)
        return header

    @staticmethod
    def _action_button(text: str, intent: Callable[[], None], tooltip: str = "") -> QToolButton:
        button = QToolButton()
        button.setObjectName("headerAction")
        button.setText(text)
        button.setAutoRaise(True)
        button.setToolTip(tooltip)
        button.clicked.connect(lambda _checked=False: intent())
        return button

    @staticmethod
    def _make_divider() -> QFrame:
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFrameShadow(QFrame.Shadow.Plain)
        divider.setStyleSheet(f"color: {DIVIDER_COLOR};")
        divider.setFixedHeight(DIVIDER_HEIGHT)
        return divider

    # -- model notifications --------------------------------------------
    def _mark_dead(self, *_args) -> None:
        self._is_alive = False

    def _on_model_changed(self) -> None:
        if not self._is_alive:
            return
        if self._is_syncing:
            self._has_pending_sync = True
            return
        self._sync()

    def _sync(self) -> None:
        self._is_syncing = True
        try:
            self._has_pending_sync = True
            while self._has_pending_sync:
                self._has_pending_sync = False
                self._render_from_model()
        finally:
            self._is_syncing = False

    def _render_from_model(self) -> None:
        visible = self._model.visible_descriptors()
        if visible != self._visible_snapshot:
            self._visible_snapshot = visible
            self._rebuild(visible)
        self._refresh_selection_visuals(visible)

    # -- rebuild (descriptor / scope changes only) ------------------------
    def _rebuild(self, visible: tuple) -> None:
        self._body_flow.clear()
        self._chips.clear()
        self._group_boxes.clear()
        self._headers.clear()
        has_channels = bool(visible)
        self._header.setVisible(has_channels)
        self._empty_label.setVisible(not has_channels)
        self._body.setVisible(has_channels)
        self._rebuild_side_buttons(visible)
        self._filter_edit.setVisible(len(visible) > FILTER_MIN_CHANNELS)
        self._build_body(visible)
        self._apply_filter()

    def _rebuild_side_buttons(self, visible: tuple) -> None:
        layout = self._sides_box.layout()
        while layout.count():
            widget = layout.takeAt(0).widget()
            widget.setParent(None)
            widget.deleteLater()
        self._side_buttons.clear()
        placements = list(dict.fromkeys(d.placement for d in visible if d.placement))
        self._sides_box.setVisible(len(placements) >= MIN_PLACEMENTS_FOR_SIDE_BUTTONS)
        if len(placements) < MIN_PLACEMENTS_FOR_SIDE_BUTTONS:
            return
        layout.addWidget(self._make_divider())
        for placement in placements:
            button = self._action_button(placement, lambda p=placement: self._model.toggle_side(p), f"Toggle {placement} on every sensor")
            self._side_buttons[placement] = button
            layout.addWidget(button)

    def _build_body(self, visible: tuple) -> None:
        sections = [d for d in visible if d.kind is not ChannelKind.FORCE]
        for array_id in dict.fromkeys(d.array_id for d in sections):
            self._build_array_block(array_id, [d for d in sections if d.array_id == array_id])
        forces = [d for d in visible if d.kind is ChannelKind.FORCE]
        if forces:
            self._add_force_group(forces)

    def _build_array_block(self, array_id: Optional[int], descriptors: list) -> None:
        if array_id is not None and self._model.is_multi_array:
            self._add_array_header(array_id, descriptors)
        for group_id in dict.fromkeys(d.group_id for d in descriptors):
            members = [d for d in descriptors if d.group_id == group_id]
            if group_id is None:
                for descriptor in members:
                    self._body_flow.add_widget(self._make_chip(descriptor, self._body))
            else:
                self._add_group(group_id, array_id, members)

    def _add_array_header(self, array_id: int, descriptors: list) -> None:
        prefix = "M" if any(d.kind is ChannelKind.MUX_LANE for d in descriptors) else "A"
        keys = tuple(d.key for d in descriptors)
        header = TriStateHeader(f"{prefix}{array_id}", f"Toggle everything in {prefix}{array_id} (Ctrl-click: solo)", self._body)
        header.activated.connect(lambda is_solo: self._on_array_header(is_solo, array_id, keys))
        self._headers.append((header, keys))
        self._body_flow.add_widget(header, starts_row=True)

    def _add_group(self, group_id: str, array_id: Optional[int], members: list) -> None:
        keys = tuple(d.key for d in members)
        header = TriStateHeader(group_id, f"Toggle {group_id} (Ctrl-click: solo)")
        header.activated.connect(lambda is_solo: self._on_group_header(is_solo, group_id, array_id, keys))
        self._add_group_box(header, keys, members)

    def _add_force_group(self, forces: list) -> None:
        keys = tuple(d.key for d in forces)
        header = TriStateHeader(FORCE_TITLE, "Toggle force overlays (Ctrl-click: solo)")
        header.activated.connect(lambda is_solo: self._on_keys_header(is_solo, keys))
        self._add_group_box(header, keys, forces)

    def _add_group_box(self, header: TriStateHeader, keys: tuple, members: list) -> None:
        box = QWidget()
        layout = QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GROUP_SPACING)
        layout.addWidget(header)
        chips = [self._make_chip(d, box) for d in members]
        for chip in chips:
            layout.addWidget(chip)
        self._headers.append((header, keys))
        self._group_boxes.append((box, chips))
        self._body_flow.add_widget(box)

    def _make_chip(self, descriptor: ChannelDescriptor, parent: QWidget) -> ChannelChip:
        chip = ChannelChip(descriptor, parent)
        chip.activated.connect(lambda is_solo: self._on_chip(is_solo, descriptor.key))
        self._chips[descriptor.key] = chip
        return chip

    # -- intents ----------------------------------------------------------
    def _on_chip(self, is_solo: bool, key) -> None:
        if is_solo:
            self._model.solo([key])
        else:
            self._model.set_selected(key, not self._model.is_selected(key))

    def _on_group_header(self, is_solo: bool, group_id: str, array_id: Optional[int], keys: tuple) -> None:
        if is_solo:
            self._model.solo(keys)
        else:
            self._model.toggle_group(group_id, array_id)

    def _on_array_header(self, is_solo: bool, array_id: int, keys: tuple) -> None:
        if is_solo:
            self._model.solo(keys)
        else:
            self._model.toggle_array(array_id)

    def _on_keys_header(self, is_solo: bool, keys: tuple) -> None:
        if is_solo:
            self._model.solo(keys)
        else:
            self._model.toggle_keys(keys)

    # -- in-place refresh --------------------------------------------------
    def _refresh_selection_visuals(self, visible: tuple) -> None:
        for key, chip in self._chips.items():
            chip.set_shown(self._model.is_selected(key))
        for header, keys in self._headers:
            header.set_state(self._model.tri_state(keys))
        shown = len(self._model.selected_keys())
        suffix = SOLO_SUFFIX if self._model.is_solo else ""
        self._count_label.setText(f"{shown} / {len(visible)} shown{suffix}")

    # -- filter and collapse -----------------------------------------------
    def _apply_filter(self, _text: str = "") -> None:
        needle = self._filter_edit.text().strip().lower() if self._filter_edit.isVisibleTo(self) else ""
        for chip in self._chips.values():
            chip.setVisible(needle in chip.descriptor.label.lower())
        for box, chips in self._group_boxes:
            box.setVisible(any(not chip.isHidden() for chip in chips))
        self._update_overflow()

    def _toggle_expanded(self) -> None:
        self._is_expanded = not self._is_expanded
        self._update_overflow()

    def _body_width(self) -> int:
        margins = self.layout().contentsMargins()
        return max(self.width() - margins.left() - margins.right(), 1)

    def _update_overflow(self) -> None:
        needs_toggle = self._body_flow.row_count(self._body_width()) > MAX_COLLAPSED_ROWS
        self._more_button.setVisible(needs_toggle)
        self._more_button.setText("Show less" if self._is_expanded else "Show more")
        is_collapsed = needs_toggle and not self._is_expanded
        self._body_flow.set_max_rows(MAX_COLLAPSED_ROWS if is_collapsed else None)
        self._body.updateGeometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_overflow()
