"""Shear/Normal Force stage: the incremental, chunk-invariant form of the
Analysis tab's force path.

Per position (C/L/R/T/B): causal expanding-median centering -> RC-charge force
RATE (:func:`compute_pzt_force_rate_series` semantics, per-position
capacitance, MUX leak timing) -> shear/normal combine on the five rates (shear
detected from a trailing average of the outer rates, normal = raw rate minus
that shear) -> three independent :class:`PztForceChannelIntegrator` (center ->
normal, L -> shear L/R, T -> shear T/B; ``accumulate_raw=True``).

Every stage carries its state across ``push`` calls, so one call over a whole
file equals any chunking of it bit for bit. The stage integrates from the first
sample it receives: leading-warmup trimming is the pipeline's business.

The numeric recipe is the Analysis tab's former batch force path (removed in
P2b, frozen as reference arrays under tests/fixtures/golden); the Analysis tab now
calls this stage.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import numpy as np

from pzt_force_engine.decomposition.normal import _normal_force_total
from pzt_force_engine.conditioning.baseline import IncrementalMedian
from pzt_force_engine.config import ROLE_NORMAL, ROLE_SHEAR, EngineConfig, ForceSettings
from pzt_force_engine.integration.events import (
    PztChannelPhysicalParams,
    PztForceChannelIntegrator,
    compute_pzt_force_rate_series,
)
from pzt_force_engine.decomposition.constants import (
    SHEAR_OUTER_SENSOR_POSITIONS,
    SHEAR_POSITION_CENTER,
    SHEAR_POSITION_LEFT,
    SHEAR_POSITION_TOP,
    SHEAR_SENSOR_POSITIONS,
)

_SHEAR_LR_INTEGRATOR_POSITION = SHEAR_POSITION_LEFT
_SHEAR_TB_INTEGRATOR_POSITION = SHEAR_POSITION_TOP


@dataclass(frozen=True)
class ForceTraces:
    normal_force: np.ndarray
    shear_force_lr: np.ndarray
    shear_force_tb: np.ndarray

    @property
    def n_samples(self) -> int:
        return len(self.normal_force)


def _as_series(values) -> np.ndarray:
    return np.asarray(values, dtype=np.float64).reshape(-1)


class ExpandingMedianCentering:
    """Per-position ``volts - causal expanding median(volts)``."""

    def __init__(self, positions: tuple[str, ...] = SHEAR_SENSOR_POSITIONS) -> None:
        self._medians = {position: IncrementalMedian() for position in positions}

    def push(
        self, volts_by_position: Mapping[str, np.ndarray]
    ) -> dict[str, np.ndarray]:
        centered = {}
        for position, median in self._medians.items():
            volts = _as_series(volts_by_position[position])
            centered[position] = volts - median.push_many(volts)
        return centered


class ForceRateStage:
    """Incremental :func:`compute_pzt_force_rate_series` for all positions.

    Carries the previous centered voltage per position and the previous
    timestamp, so the first sample of the stream has rate 0.0 and every later
    sample (also the first of a chunk) sees its true predecessor.
    """

    def __init__(
        self,
        params_by_position: Mapping[str, PztChannelPhysicalParams],
        leak_dt_s: float | None,
        pre_sample_decay_s_by_position: Mapping[str, float],
    ) -> None:
        self._params = dict(params_by_position)
        self._leak_dt_s = leak_dt_s
        self._decay = dict(pre_sample_decay_s_by_position)
        self._previous_voltage: dict[str, float] | None = None
        self._previous_time: float | None = None

    def push(
        self, centered_by_position: Mapping[str, np.ndarray], times_s: np.ndarray
    ) -> dict[str, np.ndarray]:
        times = _as_series(times_s)
        rates = {
            position: self._rate(
                position, _as_series(centered_by_position[position]), times
            )
            for position in self._params
        }
        self._previous_voltage = {
            p: float(_as_series(centered_by_position[p])[-1]) for p in self._params
        }
        self._previous_time = float(times[-1])
        return rates

    def _rate(
        self, position: str, centered: np.ndarray, times: np.ndarray
    ) -> np.ndarray:
        has_previous = self._previous_voltage is not None
        if has_previous:
            centered = np.concatenate([[self._previous_voltage[position]], centered])
            times = np.concatenate([[self._previous_time], times])
        rate = compute_pzt_force_rate_series(
            centered,
            times,
            self._params[position],
            leak_dt_s=self._leak_dt_s,
            pre_sample_decay_dt_s=self._decay.get(position),
        )
        return rate[1:] if has_previous else rate


class TrailingWindowSum:
    """Incremental moving rectangular sum over up to ``window`` past samples: a partial
    window at the stream start, so the output has one value per input sample.

    The sum is a difference of GLOBAL prefix sums, so this carries the last ``window``
    prefix values and extends them with a sequential ``np.cumsum`` seeded by the carried
    prefix -- a ring-buffer running total would round differently, and the Analysis tab's
    plotted values (frozen goldens) are defined by this form.
    """

    def __init__(self, window_samples: int) -> None:
        self._window = int(window_samples)
        self._prefix_tail = np.zeros(1, dtype=np.float64)
        self._sample_count = 0

    def push(self, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(window sums, number of samples each sum covers) for the new samples."""
        values = _as_series(values)
        first = self._sample_count
        new_prefix = np.cumsum(np.concatenate([self._prefix_tail[-1:], values]))
        prefix = np.concatenate([self._prefix_tail[:-1], new_prefix])
        prefix_base = first - (self._prefix_tail.size - 1)
        end_index = np.arange(first, first + values.size)
        start_index = np.maximum(0, end_index - self._window + 1)
        window_sum = (
            prefix[end_index + 1 - prefix_base] - prefix[start_index - prefix_base]
        )
        self._prefix_tail = prefix[-self._window :]
        self._sample_count += values.size
        return window_sum, (end_index - start_index + 1).astype(np.float64)


class TrailingMeanStage:
    """Causal trailing average over up to ``window`` past samples (partial window at the start)."""

    def __init__(self, window_samples: int) -> None:
        self._sums = TrailingWindowSum(window_samples)

    def push(self, values: np.ndarray) -> np.ndarray:
        window_sum, counts = self._sums.push(values)
        return window_sum / counts


def combine_force_rates(
    raw_rate_by_position, smoothed_rate_by_position, *, mode="zero_reference"
):
    from pzt_force_engine.decomposition.shear import decompose

    detection = {**raw_rate_by_position, **smoothed_rate_by_position}
    lr, tb, residual, _ = decompose(raw_rate_by_position, detection, mode=mode)
    return lr, tb, _normal_force_total(residual)


def new_role_integrator(
    settings: ForceSettings, sensor_position: str
) -> PztForceChannelIntegrator:
    """One independent accumulate-raw integrator; role (and capacitance) follow the position."""
    role = ROLE_NORMAL if sensor_position == SHEAR_POSITION_CENTER else ROLE_SHEAR
    thresholds = settings.role_thresholds(role)
    params = settings.physical_params(sensor_position)
    return PztForceChannelIntegrator(
        capacitance_f=params.capacitance_f,
        rleak_ohm=params.rleak_ohm,
        d33_c_per_n=params.d33_c_per_n,
        noise_threshold_v=thresholds.noise_threshold_n,
        off_mux_rleak_ohm=params.off_mux_rleak_ohm,
        accumulate_raw=True,
        force_zero_band_fraction=settings.force_zero_band_fraction,
        force_zero_band_min_n=thresholds.zero_band_min_n,
        force_zero_min_event_peak_n=thresholds.zero_min_event_peak_n,
        quiet_hold_release_fraction=settings.quiet_hold_release_fraction,
        quiet_hold_clear_s=settings.quiet_hold_clear_s,
        stuck_force_failsafe_enabled=settings.stuck_force_failsafe_enabled,
        stuck_force_quiet_hold_s=settings.stuck_force_quiet_hold_s,
        stuck_force_decay_tau_s=settings.stuck_force_decay_tau_s,
    )


def integrate_causal_series(
    integrator: PztForceChannelIntegrator,
    values: np.ndarray,
    times_s: np.ndarray,
) -> np.ndarray:
    """Run an already-centered scalar series through one integrator, sample by sample."""
    values, times = _as_series(values), _as_series(times_s)
    out = np.zeros(values.size, dtype=np.float64)
    for index in range(values.size):
        out[index] = integrator.process_centered_sample(
            float(values[index]), float(times[index])
        ).accumulated_force_n
    return out


def _decay_by_position(
    config: EngineConfig, column_map: Mapping[str, str]
) -> dict[str, float]:
    """Pre-sample decay (seconds) per position, from the policy's per-label map.

    Labels are matched against the engine's column names; a non-empty map that
    matches none of them is a naming mismatch, not a no-op.
    """
    by_label = config.timing.pre_sample_decay_s_by_label
    decay = {
        position: by_label[column]
        for position, column in column_map.items()
        if column in by_label
    }
    if by_label and not decay:
        raise ValueError(
            f"pre-sample decay labels {sorted(by_label)} match none of the engine columns {sorted(column_map.values())}"
        )
    return decay


class ForceStage:
    """``push(volts_by_position, timestamps_s)`` -> :class:`ForceTraces` for the new samples only."""

    def __init__(self, column_map: Mapping[str, str], config: EngineConfig) -> None:
        self._config = config
        self._decay = _decay_by_position(config, column_map)
        self.reset()

    def reset(self) -> None:
        """Clear every carried state (medians, previous sample, averages, integrators)."""
        force = self._config.force
        self._centering = ExpandingMedianCentering()
        self._rates = ForceRateStage(
            {
                position: force.physical_params(position)
                for position in SHEAR_SENSOR_POSITIONS
            },
            self._config.timing.leak_dt_s,
            self._decay,
        )
        window = self._config.smoothing_window_samples
        positions = (
            SHEAR_SENSOR_POSITIONS
            if self._config.shear_reference == "center_reference"
            else SHEAR_OUTER_SENSOR_POSITIONS
        )
        self._smoothing = {
            position: TrailingMeanStage(window) for position in positions
        }
        from .compiled_events import ComponentAccumulator
        from .raw import RawAccumulator

        self._components = ComponentAccumulator(force, self._config.event_policy)
        self._raw = RawAccumulator(5)
        self._normal = new_role_integrator(force, SHEAR_POSITION_CENTER)
        self._shear_lr = new_role_integrator(force, _SHEAR_LR_INTEGRATOR_POSITION)
        self._shear_tb = new_role_integrator(force, _SHEAR_TB_INTEGRATOR_POSITION)

    def push(
        self, volts_by_position: Mapping[str, np.ndarray], timestamps_s: np.ndarray
    ) -> ForceTraces:
        times = _as_series(timestamps_s)
        if times.size == 0:
            return ForceTraces(times, times, times)
        rates = self._rates.push(self._centering.push(volts_by_position), times)
        smoothed = {
            position: stage.push(rates[position])
            for position, stage in self._smoothing.items()
        }
        return self.push_rates(rates, times, smoothed=smoothed)

    def zero(self):
        self._components.zero()
        self._raw.zero()

    def push_rates(self, rates, times, *, smoothed=None):
        from pzt_force_engine.decomposition.shear import decompose

        if smoothed is None:
            smoothed = {p: s.push(rates[p]) for p, s in self._smoothing.items()}
        detection = {**rates, **smoothed}
        lr, tb, residual, removed = decompose(
            rates, detection, mode=self._config.shear_reference
        )
        normal = _normal_force_total(residual)
        self.delta_force = np.column_stack([rates[p] for p in SHEAR_SENSOR_POSITIONS])
        self.raw_force = self._raw.push(self.delta_force)
        self.residual = np.column_stack([residual[p] for p in SHEAR_SENSOR_POSITIONS])
        self.removed = np.column_stack([removed[p] for p in SHEAR_SENSOR_POSITIONS])
        result = self._components.push(np.column_stack([normal, lr, tb]), times)
        return ForceTraces(result[:, 0], result[:, 1], result[:, 2])
