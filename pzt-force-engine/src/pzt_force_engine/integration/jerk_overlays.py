"""Causal expanding-baseline then window-sum Jerk proxy, in V samples."""

import numpy as np
from pzt_force_engine.conditioning.baseline import IncrementalMedian
from .force import TrailingWindowSum


class WindowSumJerk:
    def __init__(self, width, window):
        self.medians = [IncrementalMedian() for _ in range(width)]
        self.sums = [TrailingWindowSum(window) for _ in range(width)]

    def process(self, volts):
        return np.column_stack(
            [
                self.sums[j].push(volts[:, j] - self.medians[j].push_many(volts[:, j]))[
                    0
                ]
                for j in range(volts.shape[1])
            ]
        )


def integrate_voltage_series_causal_median(
    voltage_by_key, *, integration_window_samples
):
    keys = list(voltage_by_key)
    if not keys:
        return {}
    values = np.column_stack([voltage_by_key[k] for k in keys])
    if len(values) == 0:
        return {k: np.empty(0) for k in keys}
    result = WindowSumJerk(len(keys), integration_window_samples).process(values)
    return {k: result[:, i] for i, k in enumerate(keys)}
