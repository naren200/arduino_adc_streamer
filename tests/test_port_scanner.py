from types import SimpleNamespace

from serial_communication import device_config, port_scanner
from serial_communication.device_types import DeviceRole, PortInfo

ADC = {"name": "A", "vid": "0x16C0", "pid": "0x0483", "serial_number": "111", "baudrate": 115200}
ANY = {"name": "Any", "vid": "0x2886", "pid": "0x0062", "serial_number": None, "baudrate": 115200}
CONFIG = {"adc_devices": [ADC], "force_devices": [ANY]}


def port(device, vid, pid, serial):
    return PortInfo(device=device, description="d", vid=vid, pid=pid, serial_number=serial)


def test_saved_and_new_classification():
    result = port_scanner.scan_ports(
        CONFIG, [port("COM1", 0x16C0, 0x0483, "111"), port("COM2", 0x1234, 0x5678, "x")]
    )
    assert result[0].saved_entry is ADC and result[0].saved_role is DeviceRole.ADC
    assert result[1].saved_entry is None and result[1].saved_role is None


def test_serial_mismatch_is_new():
    result = port_scanner.scan_ports(CONFIG, [port("COM1", 0x16C0, 0x0483, "999")])
    assert result[0].saved_entry is None


def test_null_serial_entry_matches_any_serial():
    result = port_scanner.scan_ports(
        CONFIG, [port("COM1", 0x2886, 0x0062, "AAA"), port("COM2", 0x2886, 0x0062, None)]
    )
    assert all(r.saved_role is DeviceRole.FORCE for r in result)


def test_invalid_entry_ignored_and_missing_lists():
    cfg = {"adc_devices": [{"vid": "zz", "pid": "1"}]}
    result = port_scanner.scan_ports(cfg, [port("COM1", 1, 1, None)])
    assert result[0].saved_entry is None


def fake_comport(device, vid, pid, serial):
    return SimpleNamespace(device=device, description="x", vid=vid, pid=pid, serial_number=serial)


def patch_comports(monkeypatch, ports):
    monkeypatch.setattr(port_scanner.serial.tools.list_ports, "comports", lambda: ports)


def test_list_ports_converts(monkeypatch):
    patch_comports(monkeypatch, [fake_comport("COM9", 1, 2, "s")])
    assert port_scanner.list_ports() == [PortInfo("COM9", "x", 1, 2, "s")]


def test_find_device_port_match_and_exclude(monkeypatch):
    patch_comports(monkeypatch, [
        fake_comport("COM1", 0x16C0, 0x0483, "111"),
        fake_comport("COM2", 0x16C0, 0x0483, "111"),
    ])
    assert device_config.find_device_port([ADC]) == ("COM1", ADC)
    assert device_config.find_device_port([ADC], exclude_port="COM1") == ("COM2", ADC)
    assert device_config.find_device_port([ADC], exclude_port="COM2") == ("COM1", ADC)


def test_find_device_port_no_match_and_serial_mismatch(monkeypatch):
    patch_comports(monkeypatch, [fake_comport("COM1", 0x16C0, 0x0483, "other")])
    assert device_config.find_device_port([ADC]) == (None, None)


def test_find_device_port_skips_invalid_entry(monkeypatch):
    patch_comports(monkeypatch, [fake_comport("COM1", 0x2886, 0x0062, "s")])
    bad = {"name": "bad", "vid": "nothex", "pid": "0x1"}
    assert device_config.find_device_port([bad, ANY]) == ("COM1", ANY)


def test_absent_devices_are_saved_entries_with_no_live_port():
    live = [port("COM1", 0x16C0, 0x0483, "111")]
    cfg = {"adc_devices": [ADC, {"name": "B", "vid": "0x16C0", "pid": "0x0483", "serial_number": "222"}],
           "force_devices": [ANY, {"name": "bad", "vid": "zz", "pid": "1"}]}
    absent = port_scanner.find_absent_devices(cfg, live)
    assert [(a.role, a.entry["name"]) for a in absent] == [(DeviceRole.ADC, "B"), (DeviceRole.FORCE, "Any")]
