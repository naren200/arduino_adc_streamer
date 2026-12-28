import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from gui.port_finder_dialog import (
    COL_DELETE, COL_NAME, COL_ROLE, COL_STATUS, COL_VID_PID, COLUMN_HEADERS,
    NAME_PENDING_TEXT, STATUS_NOT_CONNECTED, PortFinderDialog,
)
from serial_communication.device_types import (
    DeviceRole, PortInfo, SavedDevice, ScannedPort, ScanResult, entry_identity,
)

NEW_PORT = PortInfo("COM3", "Teensy", 0x16C0, 0x0483, "SN1")
SAVED_PORT = PortInfo("COM4", "Force board", 0x2341, 0x0043, None)
SAVED_ENTRY = {"name": "Force A", "vid": "0x2341", "pid": "0x0043"}
ABSENT_ENTRY = {"name": "MCU: Old board", "vid": "0x16C0", "pid": "0x0483", "serial_number": "OLD"}
ABSENT = SavedDevice(DeviceRole.ADC, ABSENT_ENTRY)
ADC_INDEX, FORCE_INDEX = 1, 2


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class Harness:
    def __init__(self, qapp, save_error=None, delete_error=None):
        self.saved = []
        self.deleted = []
        self.save_error = save_error
        self.delete_error = delete_error
        self.scans = 0
        self.emitted = 0
        self.dialog = PortFinderDialog(None, scan=self._scan, save=self._save, delete=self._delete)
        self.dialog.devices_saved.connect(self._on_saved)

    def _scan(self):
        self.scans += 1
        live = [ScannedPort(NEW_PORT, None, None), ScannedPort(SAVED_PORT, SAVED_ENTRY, DeviceRole.FORCE)]
        return ScanResult(live, [ABSENT])

    def _save(self, role, port, name):
        if self.save_error:
            raise self.save_error
        self.saved.append((role, port, name))

    def _delete(self, identity):
        if self.delete_error:
            raise self.delete_error
        self.deleted.append(identity)

    def _on_saved(self):
        self.emitted += 1

    def set_role(self, row, role_index):
        self.dialog.table.cellWidget(row, COL_ROLE).setCurrentIndex(role_index)


def test_table_contents_and_saved_preselection(qapp):
    table = Harness(qapp).dialog.table
    assert table.columnCount() == len(COLUMN_HEADERS)
    assert table.rowCount() == 3
    assert table.item(0, COL_VID_PID).text() == "16C0:0483"
    assert table.item(0, COL_STATUS).text() == "new"
    assert table.cellWidget(0, COL_ROLE).currentData() is None
    assert table.item(0, COL_NAME).text() == NAME_PENDING_TEXT
    assert not table.item(0, COL_NAME).flags() & Qt.ItemFlag.ItemIsEditable
    assert table.item(1, COL_STATUS).text().startswith("saved")
    assert "no serial" in table.item(1, COL_STATUS).text()
    assert table.cellWidget(1, COL_ROLE).currentData() is DeviceRole.FORCE
    assert table.item(1, COL_NAME).text() == "Force A"


def test_new_row_has_no_delete_button_saved_rows_do(qapp):
    table = Harness(qapp).dialog.table
    assert table.cellWidget(0, COL_DELETE) is None
    assert table.cellWidget(1, COL_DELETE) is not None
    assert table.cellWidget(2, COL_DELETE) is not None


def test_saved_device_not_plugged_in_is_listed_greyed_with_fixed_role(qapp):
    table = Harness(qapp).dialog.table
    assert table.item(2, COL_STATUS).text() == STATUS_NOT_CONNECTED
    assert table.item(2, COL_NAME).text() == "MCU: Old board"
    role_combo = table.cellWidget(2, COL_ROLE)
    assert role_combo.currentData() is DeviceRole.ADC and not role_combo.isEnabled()


def test_delete_button_removes_saved_entry_and_rescans(qapp):
    h = Harness(qapp)
    h.dialog.table.cellWidget(1, COL_DELETE).click()
    assert h.deleted == [entry_identity(SAVED_ENTRY)]
    assert h.scans == 2


def test_delete_button_on_unplugged_device_uses_its_identity(qapp):
    h = Harness(qapp)
    h.dialog.table.cellWidget(2, COL_DELETE).click()
    assert h.deleted == [(0x16C0, 0x0483, "OLD")]


def test_delete_error_is_shown_and_table_not_rescanned(qapp):
    h = Harness(qapp, delete_error=ValueError("locked"))
    h.dialog.table.cellWidget(1, COL_DELETE).click()
    assert h.dialog.message_label.text() == "locked"
    assert h.scans == 1


def test_new_device_saved_with_placeholder_name(qapp):
    h = Harness(qapp)
    h.set_role(0, ADC_INDEX)
    h.dialog.save_selected()
    assert h.saved == [(DeviceRole.ADC, NEW_PORT, f"ADC {NEW_PORT.serial_number}")]
    assert h.emitted == 1


def test_unchanged_saved_rows_are_not_rewritten(qapp):
    h = Harness(qapp)
    h.dialog.save_selected()
    assert h.saved == []


def test_changed_role_keeps_saved_name(qapp):
    h = Harness(qapp)
    h.set_role(1, ADC_INDEX)
    h.dialog.save_selected()
    assert h.saved == [(DeviceRole.ADC, SAVED_PORT, "Force A")]


def test_several_ports_may_share_a_role(qapp):
    h = Harness(qapp)
    h.set_role(0, ADC_INDEX)
    h.set_role(1, ADC_INDEX)
    h.dialog.save_selected()
    assert [role for role, _, _ in h.saved] == [DeviceRole.ADC, DeviceRole.ADC]
    assert h.emitted == 1


def test_save_error_is_shown(qapp):
    h = Harness(qapp, save_error=ValueError("boom"))
    h.set_role(0, ADC_INDEX)
    h.dialog.save_selected()
    assert h.dialog.message_label.text() == "boom"
    assert h.emitted == 0


def test_rescan_rebuilds_table(qapp):
    h = Harness(qapp)
    h.set_role(0, ADC_INDEX)
    h.dialog.rescan()
    assert h.scans == 2
    assert h.dialog.table.cellWidget(0, COL_ROLE).currentData() is None
    assert h.dialog.table.item(0, COL_NAME).text() == NAME_PENDING_TEXT
