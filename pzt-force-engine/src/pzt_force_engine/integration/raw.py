"""Sequential seeded addition keeps rounding independent of chunk boundaries."""

import numpy as np


def ordered_sum(values, previous):
    return np.cumsum(np.concatenate([np.asarray(previous)[None, :], values]), axis=0)[
        1:
    ]


class RawAccumulator:
    def __init__(self, width):
        self.total = np.zeros(width)

    def push(self, values):
        result = ordered_sum(values, self.total)
        if len(result):
            self.total = result[-1].copy()
        return result

    def zero(self):
        self.total[:] = 0.0
