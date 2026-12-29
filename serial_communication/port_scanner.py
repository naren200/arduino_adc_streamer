"""
Port Scanner
============
Passive listing of serial ports and classification against saved devices.
"""

from __future__ import annotations

import serial.tools.list_ports

from serial_communication.device_types import (
    DeviceRole,
    PortInfo,
    SavedDevice,
    ScannedPort,
    entry_identity,
    entry_matches,
)


PORT_LABEL_SEPARATOR = " - "
LEGACY_NAME_PREFIX = "MCU: "


def bare_device_name(saved_name: str) -> str:
    """Saved names written by older versions carry the "MCU: " label prefix; the name is what follows it."""
    return saved_name.removeprefix(LEGACY_NAME_PREFIX).strip()


def format_port_label(device: str, name: str) -> str:
    return f"{device}{PORT_LABEL_SEPARATOR}{name}"


def parse_port_label(label: str) -> str:
    """Device name (e.g. "COM16") from a combo label built by format_port_label."""
    return label.split(PORT_LABEL_SEPARATOR)[0]


def select_port_in_combo(combo, device: str) -> None:
    """Select the combo item for `device` (QComboBox-like: count/itemText/setCurrentIndex)."""
    prefix = f"{device}{PORT_LABEL_SEPARATOR}"
    for index in range(combo.count()):
        if combo.itemText(index).startswith(prefix):
            combo.setCurrentIndex(index)
            return


def to_port_info(port) -> PortInfo:
    return PortInfo(
        device=port.device,
        description=getattr(port, "description", "") or "",
        vid=port.vid,
        pid=port.pid,
        serial_number=port.serial_number,
    )


def list_ports() -> list[PortInfo]:
    """Snapshot of OS serial ports; never opens a port."""
    return [to_port_info(p) for p in serial.tools.list_ports.comports()]


def scan_ports(config: dict, ports: list[PortInfo]) -> list[ScannedPort]:
    return [_classify(config, port) for port in ports]


def find_absent_devices(config: dict, ports: list[PortInfo]) -> list[SavedDevice]:
    """Saved devices (with a valid identity) that match none of the live ports."""
    return [
        SavedDevice(role, entry)
        for role in DeviceRole
        for entry in config.get(role.config_key, [])
        if isinstance(entry, dict)
        and entry_identity(entry) is not None
        and not any(entry_matches(entry, port) for port in ports)
    ]


def _classify(config: dict, port: PortInfo) -> ScannedPort:
    for role in DeviceRole:
        for entry in config.get(role.config_key, []):
            if entry_matches(entry, port):
                return ScannedPort(port, entry, role)
    return ScannedPort(port, None, None)
