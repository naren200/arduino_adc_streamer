"""
Device Configuration
====================
Loads adc_devices.json and matches configured devices against live COM ports.
"""

from __future__ import annotations

import os
from diagnostics import diagnostic

from serial_communication.device_registry import DeviceRegistry
from serial_communication.device_types import DeviceRole, ScannedPort, ScanResult, entry_matches, parse_vid_pid
from serial_communication.port_scanner import find_absent_devices, list_ports, scan_ports

DEVICE_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "..", "adc_devices.json")


def load_device_config() -> dict:
    """Load adc_devices.json; returns empty config on any error."""
    try:
        return DeviceRegistry(DEVICE_CONFIG_PATH).load()
    except ValueError:
        diagnostic(None, 'warning', f'Could not load device discovery configuration: {DEVICE_CONFIG_PATH}; using defaults')
        return {"auto_connect": True, "adc_devices": [], "force_devices": []}


def scan_configured_devices() -> ScanResult:
    """Live ports classified against the saved devices, plus saved devices not plugged in."""
    config = load_device_config()
    ports = list_ports()
    return ScanResult(scan_ports(config, ports), find_absent_devices(config, ports))


def scan_configured_ports() -> list[ScannedPort]:
    return scan_configured_devices().live


def find_device_port(
    device_list: list[dict], *, exclude_port: str | None = None
) -> tuple[str | None, dict | None]:
    """Scan *device_list* entries against live COM ports.

    Matches on VID + PID. If a device entry has a non-null ``serial_number``
    it must match exactly. ``exclude_port`` skips a port already claimed by
    another live connection (e.g. the Force port, when auto-connecting ADC),
    so a VID/PID mismatch elsewhere never leaves ADC and Force sharing one
    physical port. Returns ``(port_device, matched_entry)`` for the first
    hit, or ``(None, None)`` if nothing found.
    """
    ports = list_ports()
    for dev in device_list:
        if parse_vid_pid(dev) is None:
            diagnostic(None, 'warning', 'Ignoring invalid VID/PID in device discovery configuration')
            continue
        for p in ports:
            if exclude_port is not None and p.device == exclude_port:
                continue
            if entry_matches(dev, p):
                return p.device, dev
    return None, None


def connected_port_name(serial_port) -> str | None:
    """Device name (e.g. "COM16") of a live serial.Serial-like port, or None if not open."""
    if serial_port is not None and getattr(serial_port, "is_open", False):
        return getattr(serial_port, "port", None) or getattr(serial_port, "name", None)
    return None


def find_role_port(role: DeviceRole, *, exclude_port: str | None = None) -> tuple[str | None, dict | None]:
    """Return the first matching device port for `role` from config."""
    return find_device_port(load_device_config().get(role.config_key, []), exclude_port=exclude_port)
