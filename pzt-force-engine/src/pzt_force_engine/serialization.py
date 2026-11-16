"""Canonical calculation provenance independent of consumer UI settings."""

import hashlib
import json
import numpy as np
from collections.abc import Mapping
from .config import EngineConfig

ENGINE_VERSION = "1.0.0"
REFERENCE_COMMIT = "d5c45abe4d2cd10ae46940e95607efc6bcce43ee"


def metadata_record(value):
    """Convert immutable result metadata to ordinary JSON containers."""
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Mapping):
        return {key: metadata_record(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [metadata_record(item) for item in value]
    return value


def config_hash(config):
    return hashlib.sha256(
        json.dumps(
            config.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def migrate_reference_config(record):
    """Only the identifiable pinned PCB reference schema has a v1 migration."""
    from .config import ENGINE_CONFIG_KEYS

    old_keys = ENGINE_CONFIG_KEYS - {
        "sensor_spacing_mm",
        "board_id",
        "board_backend_version",
        "algorithm_version",
        "shear_reference",
        "event_policy",
        "jerk_profile",
    }
    if set(record) != old_keys:
        raise ValueError("unresolved historical backend/configuration")
    return EngineConfig.from_dict(
        {
            **record,
            "sensor_spacing_mm": 1.75,
            "board_id": "pcb17",
            "board_backend_version": "v1",
            "algorithm_version": "1",
            "shear_reference": "zero_reference",
            "event_policy": "reference",
            "jerk_profile": "pcb_reference_feature_v1",
        }
    )
