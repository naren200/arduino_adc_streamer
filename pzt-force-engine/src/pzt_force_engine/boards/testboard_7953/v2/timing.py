"""Versioned derivation of the v2 intervals T_l and T_m from the CS frame schedule.

Reference event (ADS7953 datasheet SLAS605C, sections 8.1 and 8.4.1, Figures 1 and 2): the
multiplexer selects a new channel on the **second falling SCLK edge** of the frame after the
command. With SPI mode 0 (clock idles low, data sampled on the rising edge) the first rising
edge is the clock-counting origin, the first falling edge follows after the high time and
the second falling edge one SCLK period later:

    delta_mux = t_CS_to_first_rising + T_SCLK + t_SCLK_high
              = t_CS_to_first_rising + 1.5 * T_SCLK        (50 % duty cycle)

This is the same instant as the older ``first_clock_delay + 1.5 / f_SPI`` of
CapTest/captest/capfit.py (``analyze_burst``/``analyze_vinf``); it is *not* two full periods
from the first rising edge. The actual edge delay and duty cycle are inputs, so a non-50 %
duty cycle is not corrected twice. The CS-to-first-rising delay is configuration specific (the
LPSPI PCS-to-SCK delay is about half an SCLK period, plus the software launch): its estimate,
parts and uncertainty come from ``switch_delay``; the old universal 25 ns is a legacy estimate.

Frame labels: A is the CS fall acquiring sensor sample V_t, B the next CS fall (acquiring
Vmid), C the CS fall acquiring V_next. In frame B the MUX selects the sensor at B + delta_mux:

    T_CS,l = B - A        T_CS,m = C - B
    T_l    = T_CS,l + delta_mux        (disconnected interval of the requested model)
    T_m    = T_CS,m - delta_mux        (connected interval)
    T_l + T_m = C - A

The two CS periods are independent inputs; they are never assumed equal. A change of
delta_mux lowers T_m and raises T_l by the same amount; their sum C - A does not depend on it,
so total-duration checks cannot validate delta_mux.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Tuple

import numpy as np

TIMING_REVISION = "testboard7953-v2-timing-2"   # 2: T_l naming, configuration-specific delta_mux
SWITCH_EDGE_CONVENTION = "ads7953-slas605c-second-sclk-falling-edge"
SPI_MODE = 0
FRAME_CLOCKS = 16
ACQUISITION_START_RISING_EDGE = 14     # acquisition starts on the 14th rising SCLK edge
MIN_FRAME_PERIOD_S = 1.0e-6            # firmware limit
MIN_ACQUISITION_S = 325e-9             # SLAS605C t_acq
MAX_SPI_HZ = 20e6


class TimingError(ValueError):
    """Invalid timing input or a schedule that violates the v2 timing contract."""


@dataclass(frozen=True)
class SclkTiming:
    """SCLK edge geometry of one frame.

    ``spi_hz_actual``: the clock that really runs (after divider quantisation).
    ``cs_to_first_rising_s``: CS fall to the first rising SCLK edge.
    ``high_fraction``: SCLK high time / period (duty cycle; 0.5 nominal)."""

    spi_hz_actual: float
    cs_to_first_rising_s: float = 25e-9
    high_fraction: float = 0.5

    def __post_init__(self) -> None:
        for name in ("spi_hz_actual", "cs_to_first_rising_s", "high_fraction"):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(float(value)):
                raise TimingError("%s must be finite" % name)
            object.__setattr__(self, name, float(value))
        if self.spi_hz_actual <= 0:
            raise TimingError("SPI clock must be positive")
        if self.cs_to_first_rising_s < 0:
            raise TimingError("CS-to-first-rising delay must be nonnegative")
        if not 0.0 < self.high_fraction < 1.0:
            raise TimingError("SCLK duty cycle must be strictly between 0 and 1")

    @property
    def t_sclk_s(self) -> float:
        return 1.0 / self.spi_hz_actual

    @property
    def t_high_s(self) -> float:
        return self.high_fraction * self.t_sclk_s

    @property
    def delta_mux_s(self) -> float:
        """CS fall to the second falling SCLK edge (the MUX selection event)."""
        return self.cs_to_first_rising_s + self.t_sclk_s + self.t_high_s

    @property
    def acquisition_start_s(self) -> float:
        """CS fall to the 14th rising edge, where acquisition starts."""
        return self.cs_to_first_rising_s + (ACQUISITION_START_RISING_EDGE - 1) * self.t_sclk_s

    @property
    def transfer_s(self) -> float:
        """CS fall to the end of the 16th clock period."""
        return self.cs_to_first_rising_s + FRAME_CLOCKS * self.t_sclk_s

    def as_dict(self) -> Dict[str, object]:
        return {"spi_hz_actual": self.spi_hz_actual, "cs_to_first_rising_s": self.cs_to_first_rising_s,
                "sclk_high_fraction": self.high_fraction, "t_sclk_s": self.t_sclk_s,
                "delta_mux_s": self.delta_mux_s, "spi_mode": SPI_MODE,
                "switch_edge": SWITCH_EDGE_CONVENTION, "timing_revision": TIMING_REVISION}


def intervals(t_cs_l, t_cs_m, delta_mux_s: float) -> Tuple[np.ndarray, np.ndarray]:
    """(T_l, T_m) from the two CS periods (arrays or scalars). Raises TimingError when a
    period is not finite, T_l is negative or T_m is not positive."""
    t_l, t_m, valid = intervals_checked(t_cs_l, t_cs_m, delta_mux_s)
    if not np.all(valid):
        raise TimingError("CS periods give T_l < 0 or T_m <= 0 (or are not finite)")
    return t_l, t_m


def intervals_checked(t_cs_l, t_cs_m, delta_mux_s: float):
    """(T_l, T_m, valid) without raising; ``valid`` marks transitions that satisfy the contract."""
    delta = float(delta_mux_s)
    if not math.isfinite(delta) or delta < 0:
        raise TimingError("delta_mux must be finite and nonnegative")
    cs_l = np.asarray(t_cs_l, dtype=np.float64)
    cs_m = np.asarray(t_cs_m, dtype=np.float64)
    t_l = cs_l + delta
    t_m = cs_m - delta
    valid = np.isfinite(t_l) & np.isfinite(t_m) & (cs_l >= 0) & (t_l >= 0) & (t_m > 0)
    return t_l, t_m, valid


def intervals_from_cs_falls(a, b, c, delta_mux_s: float) -> Tuple[np.ndarray, np.ndarray]:
    """(T_l, T_m) from the CS-fall times of frames A (sensor), B (Vmid) and C (next sensor)."""
    a, b, c = (np.asarray(x, dtype=np.float64) for x in (a, b, c))
    return intervals(b - a, c - b, delta_mux_s)


def acquisition_ok(period_s: float, sclk: SclkTiming) -> bool:
    """Frame period long enough for the 1 us firmware minimum and the 325 ns acquisition that
    starts at the 14th rising edge. T_m > 0 alone does not prove a valid acquisition."""
    return period_s >= MIN_FRAME_PERIOD_S and period_s >= sclk.acquisition_start_s + MIN_ACQUISITION_S
