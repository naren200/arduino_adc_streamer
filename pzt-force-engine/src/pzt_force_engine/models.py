"""Owned array envelopes. Columns are physical routes, rows are observations."""

from dataclasses import dataclass
from types import MappingProxyType
import numpy as np


def owned(values, dtype=np.float64):
    result = np.array(values, dtype=dtype, copy=True, order="C")
    result.setflags(write=False)
    return result


def freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    if isinstance(value, np.ndarray):
        return owned(value, value.dtype)
    return value


@dataclass(frozen=True)
class RouteIdentity:
    board_instance: str
    array: int
    package: str
    position: str
    adc: int
    input: int


@dataclass(frozen=True)
class ObservationBatch:
    values: np.ndarray
    timestamps_s: np.ndarray
    routes: tuple
    units: str = "counts"
    valid: np.ndarray | None = None
    connected_s: np.ndarray | None = None
    off_s: np.ndarray | None = None
    pre_sample_s: np.ndarray | None = None
    discontinuity: np.ndarray | None = None
    sequence_start: int | None = None
    session_id: str = "default"
    median_window_samples: int | None = None
    centered: bool = False
    timing_source: str = "explicit"
    acquisition_signature: str | None = None

    def __post_init__(self):
        values = owned(self.values)
        if values.ndim != 2 or values.shape[1] != len(self.routes):
            raise ValueError("values must have shape [observations, routes]")
        if self.units not in ("counts", "volts"):
            raise ValueError("sample units must be counts or volts")
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "routes", tuple(self.routes))
        for name in ("timestamps_s", "valid", "connected_s", "off_s", "pre_sample_s"):
            value = getattr(self, name)
            if value is None:
                continue
            dtype = bool if name == "valid" else np.float64
            arr = np.asarray(value, dtype=dtype)
            if arr.shape == (len(values),):
                arr = np.broadcast_to(arr[:, None], values.shape)
            try:
                arr = np.broadcast_to(arr, values.shape)
            except ValueError:
                raise ValueError(f"{name} must align with samples") from None
            object.__setattr__(self, name, owned(arr, dtype))
        if self.discontinuity is not None:
            if np.shape(self.discontinuity) != (len(values),):
                raise ValueError("discontinuity must have one flag per observation")
            object.__setattr__(self, "discontinuity", owned(self.discontinuity, bool))


@dataclass(frozen=True)
class ShearVector:
    """Accumulated component vector for presentation, distinct from dF residuals."""

    b_lr: float
    b_tb: float
    shear_magnitude: float
    shear_angle_deg: float
    has_shear: bool


@dataclass(frozen=True)
class EngineResult:
    timestamps_s: np.ndarray
    routes: tuple
    delta_force_n: np.ndarray | None
    delta_charge_c: np.ndarray | None
    residual_voltage_v: np.ndarray | None
    raw_channel_force_n: np.ndarray | None
    raw_package_force_n: np.ndarray | None
    normal_force_n: np.ndarray | None
    shear_lr_n: np.ndarray | None
    shear_tb_n: np.ndarray | None
    normal_residual_n: np.ndarray | None
    removed_n: np.ndarray | None
    jerk: object
    valid: np.ndarray
    generation: int
    events: tuple
    quality_reasons: tuple
    provenance: object
    normal_centroid_mm: np.ndarray | None = None

    def shear_vector(self, row=-1, package=0):
        if self.shear_lr_n is None:
            return None
        lr, tb = (
            float(self.shear_lr_n[row, package]),
            float(self.shear_tb_n[row, package]),
        )
        magnitude = float(np.hypot(lr, tb))
        return ShearVector(
            lr,
            tb,
            magnitude,
            float(np.degrees(np.arctan2(tb, lr))) if magnitude else 0.0,
            bool(np.isfinite(magnitude) and magnitude > 0),
        )

    def __post_init__(self):
        for name, value in vars(self).items():
            if isinstance(value, np.ndarray):
                object.__setattr__(self, name, owned(value, value.dtype))
        object.__setattr__(self, "provenance", freeze(dict(self.provenance)))
        object.__setattr__(
            self, "jerk", MappingProxyType({k: owned(v) for k, v in self.jerk.items()})
        )
