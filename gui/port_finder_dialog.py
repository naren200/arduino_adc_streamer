"""
Port Finder Dialog
==================
Lists the serial ports found by a scan and lets the user assign each one to a
device role (ADC / Force). Names come from the board itself after connecting.
Scanning, saving and deleting are injected.
"""

from __future__ import annotations

from functools import partial
from typing import Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from serial_communication.device_types import (
    DeviceIdentity, DeviceRole, PortInfo, SavedDevice, ScannedPort, ScanResult,
    default_device_name, entry_identity,
)

COLUMN_HEADERS = ["Port", "Description", "VID:PID", "Serial", "Status", "Assign as", "Name", ""]
COL_PORT, COL_DESCRIPTION, COL_VID_PID, COL_SERIAL, COL_STATUS, COL_ROLE, COL_NAME, COL_DELETE = range(8)
DELETE_BUTTON_TEXT = "Delete"
ROLE_CHOICES = [("None", None)] + [(role.label, role) for role in DeviceRole]
NO_VALUE_TEXT = "-"
NAME_PENDING_TEXT = "(read from board on connect)"
STATUS_SAVED = "saved"
STATUS_NEW = "new"
STATUS_NOT_CONNECTED = "saved, not connected"
ABSENT_ROW_COLOR = "#7f8c8d"
NO_SERIAL_WARNING = " (no serial no.)"
DIALOG_MIN_WIDTH = 900
DIALOG_MIN_HEIGHT = 350


class PortFinderDialog(QDialog):
    devices_saved = pyqtSignal()

    def __init__(self, parent, *, scan: Callable[[], ScanResult],
                 save: Callable[[DeviceRole, PortInfo, str], None],
                 delete: Callable[[DeviceIdentity], None]) -> None:
        super().__init__(parent)
        self._scan = scan
        self._save = save
        self._delete = delete
        self._scanned: list[ScannedPort] = []
        self.setWindowTitle("Find ports")
        self.setMinimumSize(DIALOG_MIN_WIDTH, DIALOG_MIN_HEIGHT)
        self._build_ui()
        self.rescan()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, len(COLUMN_HEADERS))
        self.table.setHorizontalHeaderLabels(COLUMN_HEADERS)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        self.message_label = QLabel("")
        self.message_label.setStyleSheet("color: #c0392b;")
        layout.addWidget(self.message_label)
        layout.addLayout(self._build_buttons())

    def _build_buttons(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.rescan_button = QPushButton("Rescan")
        self.save_button = QPushButton("Save selected")
        self.close_button = QPushButton("Close")
        self.rescan_button.clicked.connect(self.rescan)
        self.save_button.clicked.connect(self.save_selected)
        self.close_button.clicked.connect(self.close)
        row.addWidget(self.rescan_button)
        row.addStretch()
        row.addWidget(self.save_button)
        row.addWidget(self.close_button)
        return row

    def rescan(self) -> None:
        result = self._scan()
        self._scanned = list(result.live)
        self.table.setRowCount(len(self._scanned) + len(result.absent))
        for row, scanned in enumerate(self._scanned):
            self._fill_row(row, scanned)
        for offset, saved in enumerate(result.absent):
            self._fill_absent_row(len(self._scanned) + offset, saved)

    def _fill_row(self, row: int, scanned: ScannedPort) -> None:
        port = scanned.port
        vid_pid = NO_VALUE_TEXT if port.vid is None or port.pid is None else f"{port.vid:04X}:{port.pid:04X}"
        status = STATUS_SAVED if scanned.saved_entry else STATUS_NEW
        if port.serial_number is None:
            status += NO_SERIAL_WARNING
        texts = {COL_PORT: port.device, COL_DESCRIPTION: port.description, COL_VID_PID: vid_pid,
                 COL_SERIAL: port.serial_number or NO_VALUE_TEXT, COL_STATUS: status}
        for column, text in texts.items():
            self.table.setItem(row, column, QTableWidgetItem(text))
        self.table.setCellWidget(row, COL_ROLE, self._make_role_combo(scanned.saved_role))
        saved_name = scanned.saved_entry.get("name", "") if scanned.saved_entry else NAME_PENDING_TEXT
        self.table.setItem(row, COL_NAME, self._read_only_item(saved_name))
        if scanned.saved_entry:
            self._add_delete_button(row, scanned.saved_entry)

    def _fill_absent_row(self, row: int, saved: SavedDevice) -> None:
        entry = saved.entry
        ids = entry_identity(entry)
        texts = {COL_PORT: NO_VALUE_TEXT, COL_DESCRIPTION: NO_VALUE_TEXT,
                 COL_VID_PID: f"{ids[0]:04X}:{ids[1]:04X}",
                 COL_SERIAL: entry.get("serial_number") or NO_VALUE_TEXT,
                 COL_STATUS: STATUS_NOT_CONNECTED, COL_NAME: entry.get("name", "")}
        for column, text in texts.items():
            item = self._read_only_item(text)
            item.setForeground(QColor(ABSENT_ROW_COLOR))
            self.table.setItem(row, column, item)
        role_combo = self._make_role_combo(saved.role)
        role_combo.setEnabled(False)
        self.table.setCellWidget(row, COL_ROLE, role_combo)
        self._add_delete_button(row, entry)

    @staticmethod
    def _read_only_item(text: str) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        return item

    def _add_delete_button(self, row: int, entry: dict) -> None:
        button = QPushButton(DELETE_BUTTON_TEXT)
        button.clicked.connect(partial(self.delete_entry, entry))
        self.table.setCellWidget(row, COL_DELETE, button)

    def delete_entry(self, entry: dict, _checked: bool = False) -> None:
        try:
            self._delete(entry_identity(entry))
        except Exception as error:
            self.message_label.setText(str(error))
            return
        self.message_label.setText("")
        self.rescan()

    @staticmethod
    def _make_role_combo(preselected: DeviceRole | None) -> QComboBox:
        combo = QComboBox()
        for label, role in ROLE_CHOICES:
            combo.addItem(label, role)
        combo.setCurrentIndex(combo.findData(preselected))
        return combo

    def _selected_rows(self) -> list[tuple[DeviceRole, PortInfo, str]]:
        selected = []
        for row, scanned in enumerate(self._scanned):
            role = self.table.cellWidget(row, COL_ROLE).currentData()
            if role is not None and role is not scanned.saved_role:
                selected.append((role, scanned.port, self._device_name(role, scanned)))
        return selected

    @staticmethod
    def _device_name(role: DeviceRole, scanned: ScannedPort) -> str:
        """Keep an already saved name; a new device gets a placeholder until the board names itself."""
        if scanned.saved_entry and scanned.saved_entry.get("name"):
            return scanned.saved_entry["name"]
        return default_device_name(role, scanned.port)

    def save_selected(self) -> None:
        error = self._save_all(self._selected_rows())
        self.message_label.setText(error or "")
        if error is None:
            self.devices_saved.emit()
            self.rescan()

    def _save_all(self, selected: list[tuple[DeviceRole, PortInfo, str]]) -> str | None:
        for role, port, name in selected:
            try:
                self._save(role, port, name)
            except Exception as error:
                return str(error)
        return None
