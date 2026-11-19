"""Vectorized visits with carried route predecessors. No event suppression here."""

import numpy as np
from .forward import predict
from .corrections import charge_increment


class ElectricalStage:
    def __init__(self, calibration):
        self.calibration = calibration
        self.previous = {}
        self.previous_time = {}

    def process(self, volts, times, tc, toff, routes):
        dq = np.full_like(volts, np.nan)
        residual = np.full_like(volts, np.nan)
        ready = np.zeros_like(volts, dtype=bool)
        for j, route in enumerate(routes):
            key = (route.package, route.position)
            previous = np.concatenate([[self.previous.get(key, np.nan)], volts[:-1, j]])
            previous_time = np.concatenate(
                [[self.previous_time.get(key, np.nan)], times[:-1, j]]
            )
            linked = (
                np.isfinite(previous)
                & np.isfinite(previous_time)
                & (times[:, j] > previous_time)
            )
            e = volts[:, j] - predict(
                route.model, previous, tc[:, j], route.leakage, toff[:, j]
            )
            e -= route.bias_v
            q = charge_increment(
                route.model.c_total,
                e,
                route.polarity,
                rate_c_per_s=route.charge_rate_c_per_s,
                dt_s=times[:, j] - previous_time,
            )
            residual[:, j] = np.where(linked, e, np.nan)
            dq[:, j] = np.where(linked, q, np.nan)
            ready[:, j] = linked
            if len(volts):
                self.previous[key] = volts[-1, j]
                self.previous_time[key] = times[-1, j]
        return dq, residual, ready
