"""
Shear force detection for calibrated five-sensor piezo packages.

This module implements the shear extraction stage of the Shear & Pressure Map
pipeline. It accepts calibrated scalar signals keyed by sensor position
(``C``, ``L``, ``R``, ``T``, ``B``), identifies opposite-sign outer pairs, and
returns both the extracted shear vector and residual signals with the lateral
component removed.

Dependencies:
    Python math utilities and shear_constants.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from collections.abc import Mapping

from pzt_force_engine.decomposition.constants import (
    SHEAR_SENSOR_POSITIONS,
    SHEAR_ZERO_VALUE,
)


@dataclass(frozen=True, slots=True)
class ShearResult:
    """Result of shear extraction for one five-sensor sample.

    Args:
        calibrated: Input calibrated force-like signal by sensor position.
        strain_vector: Estimated shear strain component by sensor position.
        residual: Input signal after subtracting the estimated shear component.
        b_lr: Horizontal shear component. Positive points rightward.
        b_tb: Vertical shear component. Positive points upward.
        shear_magnitude: Magnitude of the lateral shear vector.
        shear_angle_deg: Direction in degrees, where 0 is right and 90 is up.
        has_shear: Whether any opposite-sign outer pair was detected.
        lr_pair: Whether the L/R pair contributed shear.
        tb_pair: Whether the T/B pair contributed shear.

    Usage example:
        result = ShearDetector().detect({"C": 5, "L": -3, "R": 4, "T": 0, "B": 0})
        assert result.b_lr == 3.0
    """

    calibrated: dict[str, float]
    strain_vector: dict[str, float]
    residual: dict[str, float]
    b_lr: float
    b_tb: float
    shear_magnitude: float
    shear_angle_deg: float
    has_shear: bool
    lr_pair: bool
    tb_pair: bool


class ShearDetector:
    """Detect and remove shear components from calibrated sensor signals.

    The detector models lateral shear as the equal-and-opposite part of each
    outer sensor pair. The center channel does not contribute to shear removal.
    Opposite-sign pairs are reduced by the smaller absolute magnitude so the
    pair residual becomes same-sign or zero.

    Usage example:
        detector = ShearDetector()
        result = detector.detect({"C": 5.0, "L": -3.0, "R": 4.0, "T": 0.0, "B": 0.0})
    """

    def __init__(self, shear_reference="zero_reference"):
        if shear_reference not in ("zero_reference", "center_reference"):
            raise ValueError("unsupported shear reference")
        self.shear_reference = shear_reference

    def detect(self, calibrated_signals: Mapping[str, float]) -> ShearResult:
        calibrated = self._normalize_signals(calibrated_signals)
        lr, tb, residual, removed = decompose(calibrated, mode=self.shear_reference)
        b_lr, b_tb = float(lr), float(tb)
        c = calibrated["C"] if self.shear_reference == "center_reference" else 0.0
        lr_pair = (calibrated["L"] - c) * (calibrated["R"] - c) < 0
        tb_pair = (calibrated["T"] - c) * (calibrated["B"] - c) < 0
        return ShearResult(
            calibrated,
            {p: float(v) for p, v in removed.items()},
            {p: float(v) for p, v in residual.items()},
            b_lr,
            b_tb,
            math.hypot(b_lr, b_tb),
            math.degrees(math.atan2(b_tb, b_lr)) if b_lr or b_tb else 0.0,
            bool(lr_pair or tb_pair),
            bool(lr_pair),
            bool(tb_pair),
        )

    def _normalize_signals(
        self, calibrated_signals: Mapping[str, float]
    ) -> dict[str, float]:
        return {
            position: float(calibrated_signals.get(position, SHEAR_ZERO_VALUE))
            for position in SHEAR_SENSOR_POSITIONS
        }

    def _has_opposite_sign_pair(self, first_value: float, second_value: float) -> bool:
        return (
            first_value != SHEAR_ZERO_VALUE
            and second_value != SHEAR_ZERO_VALUE
            and math.copysign(1.0, first_value) != math.copysign(1.0, second_value)
        )

    def _horizontal_component(self, left: float, right: float) -> float:
        return math.copysign(min(abs(left), abs(right)), right)

    def _vertical_component(self, top: float, bottom: float) -> float:
        return math.copysign(min(abs(top), abs(bottom)), top)


import numpy as np


def decompose(values, detection=None, *, mode="zero_reference", tolerance=0.0):
    """Array/scalar decomposition in the input's domain; C,L,R,T,B order.

    Removal signs and magnitudes use the same detection vector. The frozen
    removal is subtracted from the unsmoothed values, including sign crossings.
    """
    raw = {p: np.asarray(values[p], dtype=np.float64) for p in SHEAR_SENSOR_POSITIONS}
    detect = (
        raw
        if detection is None
        else {
            p: np.asarray(detection[p], dtype=np.float64)
            for p in SHEAR_SENSOR_POSITIONS
        }
    )
    if mode not in ("zero_reference", "center_reference"):
        raise ValueError("unsupported shear reference")
    center = detect["C"] if mode == "center_reference" else 0.0
    lr_first, lr_second = detect["L"] - center, detect["R"] - center
    tb_first, tb_second = detect["T"] - center, detect["B"] - center

    def component(a, b, sign_source):
        eligible = ((a > tolerance) & (b < -tolerance)) | (
            (a < -tolerance) & (b > tolerance)
        )
        return np.where(
            eligible, np.copysign(np.minimum(np.abs(a), np.abs(b)), sign_source), 0.0
        )

    lr = component(lr_first, lr_second, lr_second)
    tb = component(tb_first, tb_second, tb_first)
    removed = {"C": np.zeros_like(raw["C"]), "L": -lr, "R": lr, "T": tb, "B": -tb}
    if mode == "center_reference":
        for p in ("L", "R"):
            removed[p] = np.sign(detect[p]) * np.abs(lr)
        for p in ("T", "B"):
            removed[p] = np.sign(detect[p]) * np.abs(tb)
    residual = {p: raw[p] - removed[p] for p in SHEAR_SENSOR_POSITIONS}
    return lr, tb, residual, removed
