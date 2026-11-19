"""PCB1.7 v1 electrical increments, in N per observation (never N/s)."""

from __future__ import annotations
from dataclasses import dataclass
import numpy as np


@dataclass(frozen=True, slots=True)
class PztChannelPhysicalParams:
    """Fixed-per-channel RC-charge physical constants (see :func:`_pzt_charge_delta_force`)."""

    capacitance_f: float
    rleak_ohm: float
    d33_c_per_n: float
    off_mux_rleak_ohm: float | None = None


def _pzt_charge_delta_force(
    params: PztChannelPhysicalParams,
    previous_voltage_v,
    voltage_v,
    *,
    leak_dt_s,
    wall_dt_s,
    pre_sample_decay_dt_s=0.0,
):
    """One RC-charge increment: ``(C/d33) * correction * (v[n] - alpha*v[n-1])``.

    The sole implementation of the charge-to-force recurrence, shared by the
    stateful per-sample :meth:`PztForceChannelIntegrator.process_centered_sample`
    and the stateless vectorized :func:`compute_pzt_force_rate_series`. Every
    argument may be a Python float (one sample) or a numpy array (a whole
    series) -- the arithmetic is elementwise either way.
    """
    tau_on = params.rleak_ohm * params.capacitance_f
    decay_exponent = leak_dt_s / tau_on
    if params.off_mux_rleak_ohm is not None:
        tau_off = params.off_mux_rleak_ohm * params.capacitance_f
        decay_exponent = (
            decay_exponent + np.maximum(wall_dt_s - leak_dt_s, 0.0) / tau_off
        )
    alpha = np.exp(-decay_exponent)
    correction = np.exp(pre_sample_decay_dt_s / tau_on)
    return (
        (params.capacitance_f / params.d33_c_per_n)
        * correction
        * (voltage_v - alpha * previous_voltage_v)
    )


def compute_pzt_force_rate_series(
    voltage_v,
    time_s,
    params: PztChannelPhysicalParams,
    *,
    leak_dt_s=None,
    pre_sample_decay_dt_s=None,
) -> np.ndarray:
    """Vectorized, stateless per-channel RC-charge force RATE ("jerk").

    Unlike :func:`calculate_pzt_force_from_voltage`, this applies no noise
    thresholding, no hysteresis, no accumulation, and no natural-zero/reset
    machinery -- it is pure per-sample physics, safe to combine (e.g. via
    :class:`~pzt_force_engine.decomposition.shear.ShearDetector`) BEFORE any
    nonlinear event state runs. Callers that need the full stateful pipeline
    should use :class:`PztForceChannelIntegrator` instead. ``voltage_v`` must
    already be baseline-centered by the caller; this never re-centers.

    Returns one rate sample per input sample; the first sample has no
    previous sample and is ``0.0``, matching
    :meth:`PztForceChannelIntegrator.process_centered_sample`'s convention.
    """
    validate_pzt_force_settings(
        params.capacitance_f, params.rleak_ohm, params.d33_c_per_n
    )
    voltage = np.asarray(voltage_v, dtype=np.float64).reshape(-1)
    times = np.asarray(time_s, dtype=np.float64).reshape(-1)
    rate = np.zeros(voltage.size, dtype=np.float64)
    if voltage.size < 2:
        return rate
    if times.size != voltage.size:
        raise ValueError("PZT force timestamps must match voltage samples")

    wall_dt = np.diff(times)
    if not np.all(np.isfinite(wall_dt)) or not np.all(wall_dt > 0.0):
        raise ValueError("PZT force timestamps must be strictly increasing")

    leak_intervals = _normalize_leak_intervals(leak_dt_s, voltage.size)
    leak_dt = (
        wall_dt if leak_intervals is None else np.clip(leak_intervals, 0.0, wall_dt)
    )
    pre_sample_intervals = _normalize_leak_intervals(
        pre_sample_decay_dt_s, voltage.size
    )
    pre_sample_dt = (
        np.zeros_like(wall_dt) if pre_sample_intervals is None else pre_sample_intervals
    )
    if np.any(pre_sample_dt < 0.0):
        raise ValueError("PZT force pre_sample_decay_dt_s must not be negative")

    rate[1:] = _pzt_charge_delta_force(
        params,
        voltage[:-1],
        voltage[1:],
        leak_dt_s=leak_dt,
        wall_dt_s=wall_dt,
        pre_sample_decay_dt_s=pre_sample_dt,
    )
    return rate


def validate_pzt_force_settings(*args):
    from pzt_force_engine.integration.events import (
        validate_pzt_force_settings as validate,
    )

    return validate(*args)


def _normalize_leak_intervals(*args):
    from pzt_force_engine.integration.events import (
        _normalize_leak_intervals as normalize,
    )

    return normalize(*args)


class ElectricalStage:
    """Prepared coefficients and per-route centered predecessors, reused per batch."""

    def __init__(self, config):
        from pzt_force_engine.integration.force import ExpandingMedianCentering

        self.config = config
        self.centering = ExpandingMedianCentering()
        self.previous = self.previous_times = None
        params = [config.force.physical_params(p) for p in "CLRTB"]
        self.params = PztChannelPhysicalParams(
            np.array([p.capacitance_f for p in params]),
            config.force.rleak_ohm,
            params[0].d33_c_per_n,
            params[0].off_mux_rleak_ohm,
        )

    def process(
        self,
        volts,
        times,
        *,
        connected_s=None,
        off_s=None,
        pre_sample_s=None,
        routes=(),
        centered=False,
        **evidence,
    ):
        from pzt_force_engine.boards.base import ElectricalResult

        voltage = (
            volts
            if centered
            else np.column_stack(
                list(self.centering.push(dict(zip("CLRTB", volts.T))).values())
            )
        )
        previous = np.vstack(
            [self.previous if self.previous is not None else voltage[0], voltage[:-1]]
        )
        prev_times = np.vstack(
            [
                self.previous_times if self.previous_times is not None else times[0],
                times[:-1],
            ]
        )
        wall = times - prev_times
        configured = self.config.timing.leak_dt_s
        tc = (
            (wall if configured is None else np.minimum(configured, wall))
            if connected_s is None
            else np.minimum(connected_s, wall)
        )
        if pre_sample_s is None:
            by_label = self.config.timing.pre_sample_decay_s_by_label
            pre_sample_s = (
                np.array(
                    [by_label.get(f"{r.package}_{r.position}", 0.0) for r in routes]
                )
                if routes
                else np.zeros(5)
            )
        if (
            np.any(~np.isfinite(tc))
            or np.any(tc < 0)
            or np.any(~np.isfinite(pre_sample_s))
            or np.any(pre_sample_s < 0)
        ):
            raise ValueError("invalid PCB connected/pre-sample timing")
        delta = _pzt_charge_delta_force(
            self.params,
            previous,
            voltage,
            leak_dt_s=tc,
            wall_dt_s=wall,
            pre_sample_decay_dt_s=pre_sample_s,
        )
        if self.previous is None:
            delta[0] = 0.0
        self.previous, self.previous_times = voltage[-1].copy(), times[-1].copy()
        return ElectricalResult(delta, delta * self.params.d33_c_per_n)
