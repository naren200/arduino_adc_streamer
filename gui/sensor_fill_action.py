"""
Sensor Fill Action
==================
A trailing button inside a sensor-ID line edit that fills it with every wired sensor
and, once filled, restores what the user had typed before.
"""

from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QFont, QGuiApplication, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QLineEdit

from config.sensor_selection import SensorFillBlocked

EMOJI_FONT_FAMILY = "Segoe UI Emoji"
ICON_SIZE_PX = 16
ICON_FONT_SCALE = 0.75
FILL_EMOJI = "\U0001F4E5"
REVERT_EMOJI = "↩"
FILL_TOOLTIP = "Fill all PZT sensors wired in the active Sensor Layout (5 channels each)"
REVERT_TOOLTIP = "Restore what you typed before"


class FillRevertState:
    """Remembers the text that a fill replaced. None means nothing is filled."""

    def __init__(self) -> None:
        self._stashed_text: Optional[str] = None

    @property
    def can_revert(self) -> bool:
        return self._stashed_text is not None

    def fill(self, current_text: str, filled_text: str) -> str:
        # A second fill keeps the original stash so revert always returns the pre-fill text.
        if self._stashed_text is None:
            self._stashed_text = current_text
        return filled_text

    def revert(self) -> str:
        if self._stashed_text is None:
            raise RuntimeError("Nothing to revert")
        text, self._stashed_text = self._stashed_text, None
        return text

    def reset(self) -> None:
        self._stashed_text = None


def emoji_icon(character: str, size: int = ICON_SIZE_PX) -> QIcon:
    ratio = QGuiApplication.primaryScreen().devicePixelRatio() if QGuiApplication.primaryScreen() else 1.0
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(ratio)
    painter = QPainter(pixmap)
    painter.setFont(QFont(EMOJI_FONT_FAMILY, max(1, int(size * ICON_FONT_SCALE))))
    painter.drawText(0, 0, size, size, Qt.AlignmentFlag.AlignCenter, character)
    painter.end()
    return QIcon(pixmap)


class SensorFillAction:
    """Binds a FillRevertState to one trailing QAction of a QLineEdit."""

    def __init__(
        self,
        field: QLineEdit,
        *,
        source: Callable[[], str],
        notify: Callable[[str], None],
    ) -> None:
        self._field = field
        self._source = source
        self._notify = notify
        self._state = FillRevertState()
        self._fill_icon = emoji_icon(FILL_EMOJI)
        self._revert_icon = emoji_icon(REVERT_EMOJI)
        self.action = QAction(field)
        field.addAction(self.action, QLineEdit.ActionPosition.TrailingPosition)
        self.action.triggered.connect(self._on_triggered)
        self._refresh()

    def reset(self) -> None:
        self._state.reset()
        self._refresh()

    def _on_triggered(self) -> None:
        if self._state.can_revert:
            self._field.setText(self._state.revert())
        else:
            self._fill()
        self._refresh()

    def _fill(self) -> None:
        try:
            filled = self._source()
        except SensorFillBlocked as error:
            self._notify(str(error))
            return
        self._field.setText(self._state.fill(self._field.text(), filled))

    def _refresh(self) -> None:
        can_revert = self._state.can_revert
        self.action.setIcon(self._revert_icon if can_revert else self._fill_icon)
        self.action.setToolTip(REVERT_TOOLTIP if can_revert else FILL_TOOLTIP)
