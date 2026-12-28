"""Electrical backends are resolved once, before acquisition starts."""

from typing import Protocol
from dataclasses import dataclass
import numpy as np


def counts_to_voltage(values, voltage_span_v, adc_denominator):
    """Apply the selected backend convention in the reference operation order."""
    return np.asarray(values, dtype=np.float64) / adc_denominator * voltage_span_v


@dataclass(frozen=True)
class ElectricalResult:
    delta_force_n: object
    delta_charge_c: object
    residual_voltage_v: object = None
    quality_reasons: tuple = ()
    valid: object = None


class BackendError(ValueError):
    pass


class ElectricalBackend(Protocol):
    board_id: str
    version: str
    adc_denominator: int
    absolute_voltage: bool

    def create_stage(self, config, calibration=None): ...
