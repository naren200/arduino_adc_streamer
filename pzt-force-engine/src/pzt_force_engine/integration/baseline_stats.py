"""Fractional-code baselines shared by electrical fits and force start-up."""
from dataclasses import dataclass, asdict
import numpy as np

BASELINE_ESTIMATOR = "clipped-mean-1"
CLIP_K = 5.
MAD_FLOOR_LSB = .5
MAX_DROPPED_FRACTION = .02
MAD_TO_SD = 1.4826


@dataclass(frozen=True)
class BaselineEstimate:
    value: float
    sd: float
    count: int
    dropped_count: int
    total_count: int
    estimator: str = BASELINE_ESTIMATOR

    @property
    def dropped_fraction(self):
        return self.dropped_count / self.total_count

    @property
    def spiky(self):
        return self.dropped_fraction > MAX_DROPPED_FRACTION

    def as_dict(self):
        return {**asdict(self), "dropped_fraction": self.dropped_fraction, "spiky": self.spiky}


def clipped_mean(values, *, lsb=1., k=CLIP_K, mad_floor_lsb=MAD_FLOOR_LSB):
    values = np.asarray(values, float)
    finite = values[np.isfinite(values)]
    if not len(finite) or not np.isfinite(lsb) or lsb <= 0:
        raise ValueError("baseline needs finite samples and a positive LSB")
    center = np.median(finite)
    spread = max(MAD_TO_SD * np.median(abs(finite - center)), mad_floor_lsb * lsb)
    kept = finite[abs(finite - center) <= k * spread]
    return BaselineEstimate(float(kept.mean()), float(kept.std()), len(kept), len(values) - len(kept), len(values))
