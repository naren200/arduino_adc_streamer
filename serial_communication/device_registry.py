"""
Device Registry
===============
Reads and updates adc_devices.json without ever replacing a corrupt file.
"""

from __future__ import annotations

import json
import os
import tempfile

from serial_communication.device_types import (
    DEFAULT_DEVICE_BAUDRATE,
    DeviceIdentity,
    DeviceRole,
    PortInfo,
    entry_identity,
    port_identity,
)


class DeviceRegistry:
    def __init__(self, path: str | os.PathLike) -> None:
        self._path = os.fspath(path)

    def load(self) -> dict:
        """Full config dict. Raises ValueError if the file is missing or corrupt."""
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                config = json.load(f)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot read device config {self._path}: {exc}") from exc
        if not isinstance(config, dict):
            raise ValueError(f"Device config {self._path} is not a JSON object")
        for role in DeviceRole:
            entries = config.get(role.config_key, [])
            if not isinstance(entries, list):
                raise ValueError(f"'{role.config_key}' in {self._path} is not a list")
        return config

    def upsert(self, role: DeviceRole, port: PortInfo, name: str) -> None:
        if port.vid is None or port.pid is None:
            raise ValueError("Port has no VID/PID and cannot be saved")
        config = self.load()
        for r in DeviceRole:
            config.setdefault(r.config_key, [])
        existing = self._pop_existing(config, port_identity(port))
        if existing is None:
            existing = {
                "name": name,
                "vid": f"0x{port.vid:04X}",
                "pid": f"0x{port.pid:04X}",
                "serial_number": port.serial_number,
                "baudrate": DEFAULT_DEVICE_BAUDRATE,
            }
        else:
            existing["name"] = name
        config[role.config_key].append(existing)
        self._write(config)

    def remove(self, identity: DeviceIdentity) -> None:
        """Delete the saved device with this identity; a no-op if it is not saved."""
        config = self.load()
        if self._pop_existing(config, identity) is not None:
            self._write(config)

    @staticmethod
    def _pop_existing(config: dict, identity: DeviceIdentity) -> dict | None:
        for role in DeviceRole:
            entries = config.get(role.config_key, [])
            for index, entry in enumerate(entries):
                if isinstance(entry, dict) and entry_identity(entry) == identity:
                    return entries.pop(index)
        return None

    def _write(self, config: dict) -> None:
        directory = os.path.dirname(os.path.abspath(self._path))
        fd, temp_path = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(config, f, indent=2)
                f.write("\n")
            os.replace(temp_path, self._path)
        except BaseException:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise
