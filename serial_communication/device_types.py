"""
Device Types
============
Shared contract for the port finder: roles, port snapshots and the single
VID/PID/serial matching rule used by config lookup, scanning and saving.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class DeviceRole(Enum):
    ADC = "adc_devices"
    FORCE = "force_devices"

    @property
    def config_key(self) -> str:
        return self.value

    @property
    def label(self) -> str:
        return ROLE_LABELS[self]


ROLE_LABELS = {DeviceRole.ADC: "ADC", DeviceRole.FORCE: "Force"}


DEFAULT_DEVICE_BAUDRATE = 115200


@dataclass(frozen=True, slots=True)
class PortInfo:
    """Passive snapshot of one OS serial port. `device` (e.g. "COM16") is never persisted."""
    device: str
    description: str
    vid: int | None
    pid: int | None
    serial_number: str | None


@dataclass(frozen=True, slots=True)
class ScannedPort:
    """A live port plus the saved config entry/role it matches, if any."""
    port: PortInfo
    saved_entry: dict | None
    saved_role: DeviceRole | None


DeviceIdentity = tuple[int | None, int | None, str | None]


@dataclass(frozen=True, slots=True)
class SavedDevice:
    """A config entry together with the role list it is saved under."""
    role: DeviceRole
    entry: dict


@dataclass(frozen=True, slots=True)
class ScanResult:
    """Live ports (with their saved match, if any) plus saved devices that are not plugged in."""
    live: list[ScannedPort]
    absent: list[SavedDevice]


def default_device_name(role: DeviceRole, port: PortInfo) -> str:
    """Placeholder name for a device whose board has not reported its own name yet."""
    return f"{role.label} {port.serial_number}" if port.serial_number else role.label


def parse_vid_pid(entry: dict) -> tuple[int, int] | None:
    """(vid, pid) from a config entry's hex strings, or None if missing/invalid."""
    try:
        return int(entry["vid"], 16), int(entry["pid"], 16)
    except (ValueError, TypeError, KeyError):
        return None


def port_identity(port: PortInfo) -> DeviceIdentity:
    return (port.vid, port.pid, port.serial_number)


def entry_identity(entry: dict) -> DeviceIdentity | None:
    """Identity of a saved entry (VID, PID, serial), or None if its VID/PID is invalid."""
    ids = parse_vid_pid(entry)
    return None if ids is None else (*ids, entry.get("serial_number"))


def entry_matches(entry: dict, port: PortInfo) -> bool:
    """True if `port` is the device `entry` describes (VID+PID, and serial if the entry has one)."""
    ids = parse_vid_pid(entry)
    if ids is None or (port.vid, port.pid) != ids:
        return False
    wanted_serial = entry.get("serial_number")
    return wanted_serial is None or port.serial_number == wanted_serial


# Contract implemented by other modules (signatures only):
#   serial_communication/device_registry.py
#       class DeviceRegistry:
#           def __init__(self, path: str | os.PathLike) -> None
#           def load(self) -> dict                      # full config dict; raises ValueError if file is corrupt
#           def upsert(self, role: DeviceRole, port: PortInfo, name: str) -> None
#   serial_communication/port_scanner.py
#       def list_ports() -> list[PortInfo]              # passive, reads comports() only
#       def scan_ports(config: dict, ports: list[PortInfo]) -> list[ScannedPort]   # pure
#   gui/port_finder_dialog.py
#       class PortFinderDialog(QDialog):
#           devices_saved = pyqtSignal()
#           def __init__(self, parent, *, scan: Callable[[], list[ScannedPort]],
#                        save: Callable[[DeviceRole, PortInfo, str], None]) -> None
