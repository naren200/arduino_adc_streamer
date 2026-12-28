"""PZT Sensors field: the in-field fill/revert button, pressed for real in the full window."""

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QToolButton

_app = QApplication.instance() or QApplication([])

ALL_ADC124_SENSORS = "1,3,5,6,7"
ALL_ADC124_IDS = ["PZT1", "PZT3", "PZT5", "PZT6", "PZT7"]


@pytest.fixture
def make_window(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    from adc_gui import ADCStreamerGUI

    monkeypatch.setattr(
        ADCStreamerGUI, "_pressure_map_workspace_qsettings",
        lambda self: QSettings(str(tmp_path / "pressure.ini"), QSettings.Format.IniFormat),
    )
    windows = []

    def build(mcu_name):
        with patch("adc_gui.load_device_config", return_value={"auto_connect": False}):
            window = ADCStreamerGUI()
        window.current_mcu = mcu_name
        window.update_gui_for_mcu()
        windows.append(window)
        return window

    yield build
    for window in windows:
        window.is_capturing = False
        window.close()
    _app.processEvents()


def fill_button(window) -> QToolButton:
    buttons = window.pzt_sequence_input.findChildren(QToolButton)
    assert len(buttons) == 1
    return buttons[0]


def test_fill_then_revert_restores_text_and_selected_sensors(make_window):
    window = make_window("TestBoard_ADC124")
    window.pzt_sequence_input.setText("3,6")
    assert window.config["selected_array_sensors"] == ["PZT3", "PZT6"]

    fill_button(window).click()
    assert window.pzt_sequence_input.text() == ALL_ADC124_SENSORS
    assert window.config["selected_array_sensors"] == ALL_ADC124_IDS

    fill_button(window).click()
    assert window.pzt_sequence_input.text() == "3,6"
    assert window.config["selected_array_sensors"] == ["PZT3", "PZT6"]


def test_filled_text_stays_editable_and_revert_still_restores_original(make_window):
    window = make_window("TestBoard_ADC124")
    window.pzt_sequence_input.setText("3,6")
    fill_button(window).click()

    window.pzt_sequence_input.setText("1,3")
    assert window.config["selected_array_sensors"] == ["PZT1", "PZT3"]
    fill_button(window).click()
    assert window.pzt_sequence_input.text() == "3,6"


def test_disabled_field_ignores_the_button(make_window):
    window = make_window("TestBoard_ADC124")
    window.pzt_sequence_input.setText("3,6")
    window.pzt_sequence_input.setEnabled(False)
    fill_button(window).click()
    assert window.pzt_sequence_input.text() == "3,6"


def test_layout_without_pzt_sensors_shows_message_and_changes_nothing(make_window):
    from config.sensor_selection import NO_PZT_SENSORS_MESSAGE

    window = make_window("Array_PZT_PZR1")
    layout = window.get_active_sensor_configuration()
    assert not any(key.startswith("PZT") for key in layout.get("mux_mapping", {}))
    with patch.object(window, "log_status") as log_status:
        fill_button(window).click()
    assert window.pzt_sequence_input.text() == ""
    log_status.assert_called_once_with(NO_PZT_SENSORS_MESSAGE.format(layout=layout["name"]))


def test_channels_sequence_override_shows_message_and_changes_nothing(make_window):
    from config.sensor_selection import CHANNELS_OVERRIDE_MESSAGE

    window = make_window("Array_PZT_PZR1")
    window.channels_input.setText("0,1")
    with patch.object(window, "log_status") as log_status:
        fill_button(window).click()
    assert window.pzt_sequence_input.text() == ""
    log_status.assert_called_once_with(CHANNELS_OVERRIDE_MESSAGE)
