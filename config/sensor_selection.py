"""
Sensor Selection
================
Single owner of the sensor-ID text format used by the PZT/PZR acquisition inputs:
parsing "1,3,5" into ["PZT1", ...] and building the "all sensors" text of a layout.
"""

from __future__ import annotations

import re

CHANNELS_OVERRIDE_MESSAGE = "Channels Sequence overrides PZT Sensors - clear it to use sensors"
NO_PZT_SENSORS_MESSAGE = "Active layout {layout} has no PZT sensors - pick one in the Sensor tab"


class SensorFillBlocked(Exception):
    """Raised when 'fill all sensors' cannot run; the message is shown to the user."""


def _sensor_id(prefix: str, number: int) -> str:
    return f"{prefix}{number}"


def parse_sensor_numbers(text: str, prefix: str) -> list[str]:
    """Parse '1,3,5' into ['PZT1','PZT3','PZT5'] or ['PZR...'].

    Raises ValueError on invalid format.
    """
    raw = (text or "").strip()
    if not raw:
        return []

    sensors: list[str] = []
    seen = set()
    for token in raw.split(','):
        stripped = token.strip()
        if not stripped:
            continue
        try:
            number = int(stripped)
        except ValueError as exc:
            raise ValueError(f"Invalid {prefix} sensor list value '{stripped}'") from exc
        if number <= 0:
            raise ValueError(f"{prefix} sensor numbers must be > 0")

        sensor_id = _sensor_id(prefix, number)
        if sensor_id not in seen:
            seen.add(sensor_id)
            sensors.append(sensor_id)
    return sensors


def all_sensor_text(layout: dict, prefix: str) -> str:
    """Return '1,3,5,6,7' for every `<prefix><n>` key of layout['mux_mapping'], or ''."""
    pattern = re.compile(re.escape(prefix) + r"(\d+)")
    numbers = sorted(
        int(match.group(1))
        for key in layout.get("mux_mapping", {})
        if (match := pattern.fullmatch(key))
    )
    return ",".join(str(number) for number in numbers)
