import json
import os

import pytest

from serial_communication.device_registry import DeviceRegistry
from serial_communication.device_types import DeviceRole, PortInfo

BASE = {
    "auto_connect": False,
    "custom": {"x": 1},
    "adc_devices": [
        {"name": "A", "vid": "0x16c0", "pid": "0x0483", "serial_number": "111",
         "baudrate": 460800, "extra": "keep"},
    ],
    "force_devices": [],
}


def make_port(vid=0x16C0, pid=0x0483, serial="222", device="COM3"):
    return PortInfo(device=device, description="d", vid=vid, pid=pid, serial_number=serial)


def write(tmp_path, data):
    path = tmp_path / "adc_devices.json"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def test_upsert_appends_new_entry(tmp_path):
    path = write(tmp_path, BASE)
    DeviceRegistry(path).upsert(DeviceRole.FORCE, make_port(0x2886, 0x62, "ZZ"), "Force")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert cfg["force_devices"] == [
        {"name": "Force", "vid": "0x2886", "pid": "0x0062", "serial_number": "ZZ", "baudrate": 115200}
    ]
    assert len(cfg["adc_devices"]) == 1


def test_dedupe_by_int_vid_pid_updates_name_and_keeps_extras(tmp_path):
    path = write(tmp_path, BASE)
    DeviceRegistry(path).upsert(DeviceRole.ADC, make_port(serial="111"), "Renamed")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert len(cfg["adc_devices"]) == 1
    entry = cfg["adc_devices"][0]
    assert entry["name"] == "Renamed"
    assert entry["vid"] == "0x16c0"
    assert entry["extra"] == "keep"
    assert entry["baudrate"] == 460800
    assert list(entry) == ["name", "vid", "pid", "serial_number", "baudrate", "extra"]


def test_role_move_removes_from_other_list(tmp_path):
    path = write(tmp_path, BASE)
    DeviceRegistry(path).upsert(DeviceRole.FORCE, make_port(serial="111"), "A")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert cfg["adc_devices"] == []
    assert len(cfg["force_devices"]) == 1
    assert cfg["force_devices"][0]["extra"] == "keep"


def test_null_serial_entry(tmp_path):
    path = write(tmp_path, BASE)
    registry = DeviceRegistry(path)
    registry.upsert(DeviceRole.ADC, make_port(serial=None), "NoSerial")
    registry.upsert(DeviceRole.ADC, make_port(serial=None), "NoSerial2")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert len(cfg["adc_devices"]) == 2
    assert cfg["adc_devices"][1]["serial_number"] is None
    assert cfg["adc_devices"][1]["name"] == "NoSerial2"


def test_preserves_auto_connect_and_unknown_keys(tmp_path):
    path = write(tmp_path, BASE)
    DeviceRegistry(path).upsert(DeviceRole.ADC, make_port(), "New")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert cfg["auto_connect"] is False
    assert cfg["custom"] == {"x": 1}


def test_missing_role_lists_treated_as_empty(tmp_path):
    path = write(tmp_path, {"auto_connect": True})
    DeviceRegistry(path).upsert(DeviceRole.ADC, make_port(), "N")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert len(cfg["adc_devices"]) == 1
    assert cfg["force_devices"] == []


def test_corrupt_file_raises_and_is_unchanged(tmp_path):
    path = tmp_path / "adc_devices.json"
    path.write_text("{not json", encoding="utf-8")
    registry = DeviceRegistry(path)
    with pytest.raises(ValueError):
        registry.load()
    with pytest.raises(ValueError):
        registry.upsert(DeviceRole.ADC, make_port(), "N")
    assert path.read_text(encoding="utf-8") == "{not json"
    assert os.listdir(tmp_path) == ["adc_devices.json"]


def test_missing_file_raises(tmp_path):
    with pytest.raises(ValueError):
        DeviceRegistry(tmp_path / "nope.json").load()


def test_port_without_vid_pid_raises(tmp_path):
    path = write(tmp_path, BASE)
    with pytest.raises(ValueError):
        DeviceRegistry(path).upsert(DeviceRole.ADC, make_port(vid=None), "N")


def test_written_format_matches_file_style(tmp_path):
    path = write(tmp_path, BASE)
    DeviceRegistry(path).upsert(DeviceRole.ADC, make_port(), "New")
    text = path.read_text(encoding="utf-8")
    cfg = json.loads(text)
    assert text == json.dumps(cfg, indent=2) + "\n"
    assert os.listdir(tmp_path) == ["adc_devices.json"]


def test_remove_deletes_only_the_matching_entry(tmp_path):
    data = json.loads(json.dumps(BASE))
    data["adc_devices"].append({"name": "B", "vid": "0x16C0", "pid": "0x0483", "serial_number": "222", "baudrate": 115200})
    path = write(tmp_path, data)
    DeviceRegistry(path).remove((0x16C0, 0x0483, "222"))
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert [e["name"] for e in cfg["adc_devices"]] == ["A"]
    assert cfg["custom"] == {"x": 1} and cfg["auto_connect"] is False


def test_remove_unknown_identity_leaves_file_untouched(tmp_path):
    path = write(tmp_path, BASE)
    before = path.read_text(encoding="utf-8")
    DeviceRegistry(path).remove((1, 2, "nope"))
    assert path.read_text(encoding="utf-8") == before


def test_remove_refuses_a_corrupt_file(tmp_path):
    path = tmp_path / "adc_devices.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(ValueError):
        DeviceRegistry(path).remove((1, 2, None))
    assert path.read_text(encoding="utf-8") == "{ not json"
