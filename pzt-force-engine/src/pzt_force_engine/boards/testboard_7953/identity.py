"""Physical array identity and the file boundary shared with CapTest."""
from __future__ import annotations

import re

BOARD_TYPES = ("TestBoard_7953", "PCB_TestBoard_7953")
MAX_LABEL_LENGTH = 32
LABEL_PATTERN = re.compile(r"[A-Za-z0-9 ._/-]{1,%d}\Z" % MAX_LABEL_LENGTH)
CURRENT_FORMATS = (
    "captest-raw-3", "captest-results-2", "captest-baseline-2", "captest-sensor-params-2",
    "captest-force-inputs-2", "captest-offstate-2", "captest-offstate-comparison-3",
    "captest-7953-v2-session-2", "captest-7953-v2-record-2", "captest-7953-v2-params-2",
    "captest-force-calibration-2", "captest-force-trial-2", "captest-press-polarity-3",
    "captest-force-display-2", "captest-7953-v2-cd-survey-1",
)


class ObsoleteFileError(ValueError):
    """An earlier result must be measured again, never migrated."""


def labels(value):
    if not isinstance(value, dict) or set(value) != {"1", "2"}:
        raise ValueError("Array labels must name connectors 1 and 2")
    result = {}
    for connector, label in value.items():
        if label is None:
            result[connector] = None
        elif isinstance(label, str) and LABEL_PATTERN.fullmatch(label.strip()):
            result[connector] = label.strip()
        else:
            raise ValueError("Array label: enter 1–32 letters, digits, spaces or . _ - /, or select not connected")
    connected = [v for v in result.values() if v is not None]
    if len(set(connected)) != len(connected):
        raise ValueError("The two connectors cannot carry the same array label")
    return result


def connector_for_adc(adc):
    if int(adc) not in (1, 2, 3, 4):
        raise ValueError("ADC must be 1–4")
    return 1 if int(adc) <= 2 else 2


def entry_identity(array_labels, connector):
    connector = int(connector)
    return {"connector": connector, "array_label": labels(array_labels)[str(connector)]}


def route_identity(array_labels, ref):
    return entry_identity(array_labels, connector_for_adc(ref[0]))


def require_connected(array_labels, connector):
    identity = entry_identity(array_labels, connector)
    if identity["array_label"] is None:
        raise ValueError("Connector %d is not connected" % connector)
    return identity


def check_format(data, expected, source="file", *, error=ValueError):
    """Reject old versions before interpreting their fields or applying their hashes."""
    fmt = data.get("format", "") if isinstance(data, dict) else ""
    if not isinstance(fmt, str):
        raise error("%s has an invalid format" % source)
    family, _, version = expected.rpartition("-")
    prefix, _, old_version = fmt.rpartition("-")
    if prefix == family and old_version.isdigit() and version.isdigit() and int(old_version) < int(version):
        message = ("Obsolete: %s was written by an earlier version (no array labels / earlier model). "
                   "Repeat the measurement." % source)
        raise error(message)
    if fmt != expected:
        raise error("%s is not a %s file" % (source, expected))


def check_entry(entry, array_labels, connector):
    expected = entry_identity(array_labels, connector)
    if any(entry.get(k) != v for k, v in expected.items()) or "array_label" not in entry:
        raise ValueError("Entry does not match its connector and array label")


def reject_obsolete_tree(value, source="file", *, error=ValueError):
    """Nested corrections and sidecars must obey the same boundary as standalone files."""
    if isinstance(value, list):
        for item in value:
            reject_obsolete_tree(item, source, error=error)
    elif isinstance(value, dict):
        fmt = value.get("format", "")
        if fmt == "captest-unloaded-drift-1":
            raise error("Obsolete: %s was written by an earlier version. Repeat the measurement." % source)
        if fmt == 'captest-force-display-2' and any(k not in value for k in ('method','gate_threshold','display_start')):
            raise error('Obsolete: %s uses the earlier force start model. Repeat the measurement.' % source)
        for expected in CURRENT_FORMATS:
            if isinstance(fmt, str) and fmt.rpartition("-")[0] == expected.rpartition("-")[0]:
                check_format(value, expected, source, error=error)
        if fmt in ('captest-7953-v2-params-2','captest-7953-v2-session-2','captest-7953-v2-record-2'):
            from .v2.sensor_params import ANALYSIS_REVISION
            if value.get('analysis_revision') != ANALYSIS_REVISION:
                raise error('Obsolete: %s uses an earlier V2 baseline analysis. Repeat the measurement.' % source)
        for item in value.values():
            reject_obsolete_tree(item, source, error=error)
