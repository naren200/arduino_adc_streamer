import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtWidgets, QtCore

from captest import gui
from captest.array_labels_panel import ConnectedArrays
from captest.settings import Settings

REAL_CONFIRM = ConnectedArrays.confirm


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))
    w = gui.MainWindow(settings=Settings(array_labels={"1": "TEST-1", "2": "TEST-2"}), use_saved=True)
    w.sim_virtual_clock = True
    w.sim_check.setChecked(True)
    yield w
    w.disconnect_device()
    w.close()
    app.processEvents()


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_confirmation_is_required_on_every_connection(window, monkeypatch):
    monkeypatch.setattr(ConnectedArrays, "confirm", lambda self: False)
    window.connect_device()
    assert not window.connected_arrays.confirmed
    assert not window.run_auto()
    window.connected_arrays.apply({"1": "TEST-1", "2": "TEST-2"})
    assert window.connected_arrays.confirmed
    window.disconnect_device()
    window.connect_device()
    assert not window.connected_arrays.confirmed
    assert not window.force_display.start()


def test_change_clears_selections_persists_and_locked_runs_refuse(window, monkeypatch):
    window.connect_device()
    assert "TEST-1" in window.force_panel.array_combo.currentText()
    assert window.force_panel.group_id()
    window.connected_arrays.apply({"1": "PZA-07", "2": None})
    assert window.force_panel.group_id() is None
    assert window.force_display.group_id() is None
    assert "PZA-07" in window.force_panel.array_combo.currentText()
    assert not window.connected_arrays.ready([(3, 0)])
    monkeypatch.setattr(window.connected_arrays, "is_busy", lambda: True)
    with pytest.raises(ValueError, match="Finish"):
        window.connected_arrays.apply({"1": "NEW", "2": None})
    assert window.settings.array_labels == {"1": "PZA-07", "2": None}
    from captest import settings
    assert settings.load_board_settings("TestBoard_7953").array_labels == window.settings.array_labels


def test_actual_confirmation_accepts_printed_date_label(window):
    window.connect_device()
    def enter_label():
        dialog=QtWidgets.QApplication.activeModalWidget()
        edits=dialog.findChildren(QtWidgets.QLineEdit)
        checks=dialog.findChildren(QtWidgets.QCheckBox)
        checks[0].setChecked(False);checks[1].setChecked(True)
        edits[0].setText('v12d 7/28/26')
        buttons=dialog.findChild(QtWidgets.QDialogButtonBox)
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).click()
        if dialog.isVisible():dialog.reject()  # validation failures must fail, not hang
    QtCore.QTimer.singleShot(0,enter_label)
    assert REAL_CONFIRM(window.connected_arrays)
    assert window.settings.array_labels == {'1':'v12d 7/28/26','2':None}
    from captest import settings
    assert settings.load_board_settings('TestBoard_7953').array_labels==window.settings.array_labels
