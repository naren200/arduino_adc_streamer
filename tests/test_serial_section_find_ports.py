"""Serial Connection section: Find ports is only offered while nothing is connected."""

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from serial_communication.adc_connection_state import ADCConnectionState
from serial_communication.force_connection_state import ForceConnectionState


_app = QApplication.instance() or QApplication([])


@pytest.fixture
def gui(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    from adc_gui import ADCStreamerGUI

    with patch("adc_gui.load_device_config", return_value={"auto_connect": False}):
        window = ADCStreamerGUI()
    yield window
    window.adc_conn_state = ADCConnectionState.DISCONNECTED
    window.force_conn_state = ForceConnectionState.DISCONNECTED
    window.force_serial_port = None
    window.close()


def test_find_ports_visible_only_when_both_devices_disconnected(gui):
    gui.show()
    cases = [
        (ADCConnectionState.DISCONNECTED, ForceConnectionState.DISCONNECTED, True),
        (ADCConnectionState.CONNECTED, ForceConnectionState.DISCONNECTED, False),
        (ADCConnectionState.DISCONNECTED, ForceConnectionState.CONNECTING, False),
        (ADCConnectionState.CONNECTED, ForceConnectionState.CONNECTED, False),
    ]
    for adc_state, force_state, expected_visible in cases:
        gui.adc_conn_state = adc_state
        gui.force_conn_state = force_state
        gui.refresh_serial_controls()
        assert gui.find_ports_btn.isVisible() is expected_visible
        assert gui.refresh_ports_btn.isVisible() is expected_visible


def test_connect_refuses_port_already_held_by_force(gui):
    class OpenPort:
        is_open = True
        port = "COM3"

    gui.force_serial_port = OpenPort()
    gui.port_combo.clear()
    gui.port_combo.addItem("COM3 - USB Serial Device")
    try:
        with patch.object(gui, "_start_adc_connect") as start:
            gui.connect_serial()
        start.assert_not_called()
    finally:
        gui.force_serial_port = None  # closeEvent would try to disconnect the fake port


class RecordingRegistry:
    upserts = []

    def __init__(self, path):
        pass

    def upsert(self, role, port, name):
        RecordingRegistry.upserts.append((role, port, name))


def _record_with_saved_adc(gui, saved_name, mcu_name, asked_name="Bench board"):
    from serial_communication.adc_connection_workflow import ADCConnectOutcome
    from serial_communication.device_types import DeviceRole, PortInfo, ScannedPort

    port = PortInfo("COM3", "USB Serial Device", 0x16C0, 0x0483, "20321350")
    scanned = [ScannedPort(port, {"name": saved_name}, DeviceRole.ADC)]
    RecordingRegistry.upserts = []
    with patch("serial_communication.adc_serial.scan_configured_ports", return_value=scanned), \
         patch("serial_communication.adc_serial.DeviceRegistry", RecordingRegistry), \
         patch.object(gui, "update_port_list"), \
         patch.object(gui, "_ask_unknown_board_name", return_value=asked_name) as ask:
        gui._record_board_name(ADCConnectOutcome(port_name="COM3", mcu_name=mcu_name))
    return ask


def test_board_reported_name_replaces_placeholder_without_asking(gui):
    ask = _record_with_saved_adc(gui, "ADC 20321350", "TestBoard_7953")
    ask.assert_not_called()
    assert [name for _, _, name in RecordingRegistry.upserts] == ["TestBoard_7953"]


def test_unchanged_board_name_is_not_rewritten(gui):
    _record_with_saved_adc(gui, "TestBoard_7953", "TestBoard_7953")
    assert RecordingRegistry.upserts == []


def test_legacy_prefixed_name_is_rewritten_without_prefix(gui):
    _record_with_saved_adc(gui, "MCU: TestBoard_7953", "TestBoard_7953")
    assert [name for _, _, name in RecordingRegistry.upserts] == ["TestBoard_7953"]


def test_unknown_board_asks_user_for_a_name(gui):
    ask = _record_with_saved_adc(gui, "ADC 20321350", None)
    ask.assert_called_once()
    assert [name for _, _, name in RecordingRegistry.upserts] == ["Bench board"]


def _combo_devices(combo):
    return [combo.itemText(i).split(" - ")[0] for i in range(combo.count())]


def test_port_held_by_one_device_is_not_offered_to_the_other(gui):
    from serial_communication.device_types import PortInfo

    class OpenPort:
        is_open = True
        port = "COM3"

    ports = [PortInfo(device, "USB Serial Device", 1, 2, None) for device in ("COM3", "COM4")]
    try:
        with patch("serial_communication.adc_serial.list_ports", return_value=ports):
            gui.update_port_list()
            assert _combo_devices(gui.port_combo) == _combo_devices(gui.force_port_combo) == ["COM3", "COM4"]

            gui.serial_port = OpenPort()  # ADC connected on COM3
            gui.update_port_list()
            assert _combo_devices(gui.force_port_combo) == ["COM4"]
            assert _combo_devices(gui.port_combo) == ["COM3", "COM4"]
            assert gui.port_combo.currentText().startswith("COM3")
    finally:
        gui.serial_port = None  # closeEvent would try to disconnect the fake port


def test_auto_connect_button_connects_only_idle_devices(gui):
    with patch.object(gui, "_auto_connect_adc") as adc, patch.object(gui, "_auto_connect_force") as force:
        gui.adc_conn_state = ADCConnectionState.CONNECTED
        gui.auto_connect_devices()
        adc.assert_not_called()
        gui._auto_connect_force_if_idle()
        force.assert_called_once()

        gui.adc_conn_state = ADCConnectionState.DISCONNECTED
        gui.auto_connect_devices()
        adc.assert_called_once()


def test_auto_connect_button_disabled_only_when_both_connected(gui):
    for adc_state, force_state, expected_enabled in (
        (ADCConnectionState.DISCONNECTED, ForceConnectionState.DISCONNECTED, True),
        (ADCConnectionState.CONNECTED, ForceConnectionState.DISCONNECTED, True),
        (ADCConnectionState.CONNECTED, ForceConnectionState.CONNECTED, False),
    ):
        gui.adc_conn_state = adc_state
        gui.force_conn_state = force_state
        gui.refresh_serial_controls()
        assert gui.auto_connect_btn.isEnabled() is expected_enabled


def test_idle_combos_list_every_port_and_force_defaults_to_a_different_one(gui):
    from serial_communication.device_types import PortInfo

    ports = [PortInfo(device, "USB Serial Device", 1, 2, None) for device in ("COM3", "COM4", "COM5")]
    gui.port_combo.clear()  # first fill, as at startup: no earlier selection to keep
    gui.force_port_combo.clear()
    with patch("serial_communication.adc_serial.list_ports", return_value=ports):
        gui.update_port_list()
    assert _combo_devices(gui.port_combo) == _combo_devices(gui.force_port_combo) == ["COM3", "COM4", "COM5"]
    assert gui.port_combo.currentText().startswith("COM3")
    assert gui.force_port_combo.currentText().startswith("COM4")
    assert gui.port_combo.itemText(0) == "COM3 - USB Serial Device"


def test_unknown_board_cancelled_prompt_keeps_existing_name(gui):
    _record_with_saved_adc(gui, "ADC 20321350", None, asked_name=None)
    assert RecordingRegistry.upserts == []


def test_saved_port_shows_its_name_without_legacy_prefix(gui):
    from serial_communication.device_types import PortInfo

    ports = [PortInfo("COM3", "USB Serial Device", 0x16C0, 0x0483, "20321350"), PortInfo("COM4", "Other", 1, 2, None)]
    config = {"adc_devices": [{"name": "MCU: TestBoard_7953", "vid": "0x16C0", "pid": "0x0483", "serial_number": "20321350"}]}
    with patch("serial_communication.adc_serial.list_ports", return_value=ports), \
         patch("serial_communication.adc_serial.load_device_config", return_value=config):
        gui.update_port_list()
    assert [gui.port_combo.itemText(i) for i in range(2)] == ["COM3 - TestBoard_7953", "COM4 - Other"]
