"""Compiled ordered scan of the reference accumulate-raw event policy.

State rows: force, peak, quiet-since (NaN=none), previous time,
initialized, event-active, rearm. Thresholds are N per observation.
"""

import numpy as np
from numba import njit


@njit(cache=True, nogil=True)
def scan(
    values,
    times,
    state,
    thresholds,
    band_fraction,
    quiet_fraction,
    quiet_hold,
    stuck_enabled,
    stuck_hold,
    stuck_tau,
):
    out = np.empty_like(values)
    for i in range(values.shape[0]):
        for j in range(values.shape[1]):
            value, timestamp = values[i, j], times[i]
            force, peak, quiet, previous, initialized, event, rearm = state[j]
            active = abs(value) > abs(thresholds[j, 0])
            if initialized == 0:
                state[j] = np.array(
                    [
                        0.0,
                        0.0,
                        np.nan if active else timestamp,
                        timestamp,
                        1.0,
                        1.0 if active else 0.0,
                        0.0,
                    ]
                )
                out[i, j] = 0.0
                continue
            dt = timestamp - previous
            if rearm != 0:
                if not active:
                    rearm = 0.0
                    if np.isnan(quiet):
                        quiet = timestamp
                state[j] = np.array([force, peak, quiet, timestamp, 1.0, event, rearm])
                out[i, j] = force
                continue
            if active:
                if event == 0:
                    event, peak = 1.0, 0.0
                quiet = np.nan
            elif event == 0 and np.isnan(quiet):
                quiet = timestamp
            hysteresis = event != 0 and (
                np.isnan(quiet) or timestamp - quiet < quiet_hold
            )
            force += value if active or hysteresis else 0.0
            ended, natural = False, False
            if event != 0:
                peak = max(peak, abs(force))
                if not active and np.isnan(quiet):
                    quiet = timestamp
                if peak >= thresholds[j, 2]:
                    if abs(force) <= max(band_fraction * peak, thresholds[j, 1]):
                        ended, natural = True, True
                if (
                    not ended
                    and not np.isnan(quiet)
                    and timestamp - quiet >= quiet_hold
                ):
                    if peak < thresholds[j, 2] or abs(force) <= quiet_fraction * peak:
                        ended = True
                if ended:
                    force, event, peak = 0.0, 0.0, 0.0
                    if natural:
                        rearm = 1.0
            if (
                stuck_enabled
                and not np.isnan(quiet)
                and timestamp - quiet >= stuck_hold
                and force != 0
            ):
                force = force * np.exp(-dt / stuck_tau) if stuck_tau > 0 else 0.0
                if abs(force) <= thresholds[j, 1]:
                    force = 0.0
            out[i, j] = force
            state[j] = np.array([force, peak, quiet, timestamp, 1.0, event, rearm])
    return out


class ComponentAccumulator:
    def __init__(self, settings, policy="reference"):
        self.settings, self.policy = settings, policy
        self.state = np.zeros((3, 7))
        self.state[:, 2] = np.nan
        self.thresholds = np.array(
            [
                [r.noise_threshold_n, r.zero_band_min_n, r.zero_min_event_peak_n]
                for r in (settings.normal, settings.shear, settings.shear)
            ]
        )

    def push(self, values, times):
        if self.policy == "raw":
            from .raw import ordered_sum

            out = ordered_sum(values, self.state[:, 0])
            if len(out):
                self.state[:, 0] = out[-1]
            return out
        s = self.settings
        return scan(
            np.ascontiguousarray(values),
            times,
            self.state,
            self.thresholds,
            s.force_zero_band_fraction,
            s.quiet_hold_release_fraction,
            s.quiet_hold_clear_s,
            s.stuck_force_failsafe_enabled,
            max(s.stuck_force_quiet_hold_s, s.quiet_hold_clear_s),
            s.stuck_force_decay_tau_s,
        )

    def zero(self):
        # Preserve timeline; the next increment must not disappear as a first sample.
        initialized = self.state[:, 4].copy()
        previous = self.state[:, 3].copy()
        self.state[:] = 0.0
        self.state[:, 2] = np.nan
        self.state[:, 4], self.state[:, 3] = initialized, previous
