"""Configuration-specific estimate of delta_mux, the CS fall to the second falling SCLK edge
(the ADS7953 MUX selection event), without hardware wiring changes.

The CapTest firmware drives CS as a GPIO store and then writes the command to the LPSPI
transmit FIFO; the LPSPI starts the frame, waits its programmed PCS-to-SCK delay and clocks.
So, from the CS fall:

    t_CS_to_first_rising = t_cs_to_tdr        CS store issue -> TDR store issue (measured)
                         + t_launch           TDR store -> word leaves the TX FIFO (measured)
                         + (PCSSCK + 1) / f_lpspi            (configured, CCR read back)
    T_SCLK               = (SCKDIV + 2) / f_lpspi            (configured)
    delta_mux            = t_CS_to_first_rising + T_SCLK + high_fraction * T_SCLK

The two software terms come from the firmware's ``capv2timing`` characterisation: the cycle
counter is read between the same register stores the frame uses, and the cost of one counter
read (the instrumentation itself) is measured and subtracted; the FIFO-empty event is found by
polling, so half a poll period is subtracted and kept as uncertainty. ``PCSSCK`` and ``SCKDIV``
are read back from the LPSPI CCR (or, for firmware without the characterisation, derived from
the Teensy SPI library's divider formula and marked as such).

What software cannot see stays *unverified* and is listed, never folded into the estimate:
the GPIO store-to-pin latency, the LPSPI's internal FIFO-to-PCS-start latency and any switching
delay inside the ADS7953 after the second falling edge. The physical connection time therefore
remains an estimate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .timing import SclkTiming, TimingError

SWITCH_DELAY_REVISION = "testboard7953-v2-switch-delay-1"
LPSPI_SOURCE_HZ = 240_000_000          # Teensy 4.1 default LPSPI functional clock (PLL3 PFD0 / 3)
LPSPI_MAX_DIVIDER = 257

# Methods, from best to worst.
METHOD_MEASURED = "measured_software_launch+lpspi_ccr"
METHOD_CONFIGURED = "lpspi_divider_formula+assumed_software_launch"
METHOD_LEGACY = "legacy_first_clock_delay"
METHODS = (METHOD_MEASURED, METHOD_CONFIGURED, METHOD_LEGACY)

# Kinds of every quantity in a report.
MEASURED = "measured"
CONFIGURED = "configured"
CALCULATED = "calculated"
ASSUMED = "assumed"

# Software launch assumed when the firmware cannot characterise it (planning value; flagged).
ASSUMED_SOFTWARE_LAUNCH_S = 20e-9
ASSUMED_SOFTWARE_LAUNCH_BOUND_S = 40e-9

UNVERIFIED = (
    ("gpio_store_to_cs_pin", "latency from the CS store to the CS pin edge (not observable in software)"),
    ("lpspi_fifo_to_pcs_start", "LPSPI internal latency from the word leaving the FIFO to the start of its "
                                "PCS-to-SCK delay"),
    ("ads7953_mux_switching", "ADS7953 internal MUX switching time after the second falling SCLK edge "
                              "(not specified in SLAS605C)"),
)


def lpspi_divider(requested_hz: float, source_hz: float = LPSPI_SOURCE_HZ) -> int:
    """The Teensy SPI library's divider d = SCKDIV + 2 (smallest d with source/d <= requested)."""
    requested = int(requested_hz)
    if requested <= 0:
        return LPSPI_MAX_DIVIDER
    d = int(source_hz) // requested
    if d and source_hz / d > requested:
        d += 1
    return int(min(max(d, 2), LPSPI_MAX_DIVIDER))


@dataclass(frozen=True)
class LpspiClock:
    """LPSPI clock configuration of one frame (CCR fields)."""

    source_hz: float
    sckdiv: int
    pcssck: int
    dbt: int = 0
    sckpcs: int = 0
    origin: str = "ccr_read_back"          # or "divider_formula"

    def __post_init__(self) -> None:
        if not (self.source_hz > 0 and math.isfinite(self.source_hz)):
            raise TimingError("LPSPI source clock must be positive")
        for name in ("sckdiv", "pcssck", "dbt", "sckpcs"):
            if not 0 <= int(getattr(self, name)) <= 255:
                raise TimingError("CCR %s out of range" % name)

    @classmethod
    def from_divider_formula(cls, spi_hz: float, source_hz: float = LPSPI_SOURCE_HZ) -> "LpspiClock":
        """What Teensy's ``SPI.beginTransaction`` programs: SCKDIV = d - 2, DBT = PCSSCK = SCKDIV / 2."""
        div = lpspi_divider(spi_hz, source_hz) - 2
        return cls(float(source_hz), div, div // 2, div // 2, 0, "divider_formula")

    @classmethod
    def from_ccr(cls, ccr: int, source_hz: float) -> "LpspiClock":
        ccr = int(ccr)
        return cls(float(source_hz), ccr & 0xFF, (ccr >> 16) & 0xFF, (ccr >> 8) & 0xFF, (ccr >> 24) & 0xFF)

    @property
    def t_func_s(self) -> float:
        return 1.0 / self.source_hz

    @property
    def divider(self) -> int:
        return self.sckdiv + 2

    @property
    def t_sclk_s(self) -> float:
        return self.divider * self.t_func_s

    @property
    def spi_hz(self) -> float:
        return self.source_hz / self.divider

    @property
    def pcs_to_sck_s(self) -> float:
        return (self.pcssck + 1) * self.t_func_s

    def as_dict(self) -> dict:
        return {"source_hz": self.source_hz, "sckdiv": self.sckdiv, "pcssck": self.pcssck, "dbt": self.dbt,
                "sckpcs": self.sckpcs, "origin": self.origin, "divider": self.divider, "spi_hz": self.spi_hz,
                "t_sclk_s": self.t_sclk_s, "pcs_to_sck_s": self.pcs_to_sck_s}


@dataclass(frozen=True)
class SoftwareLaunch:
    """Firmware characterisation of the frame start (``capv2timing``), in CPU cycles."""

    cpu_hz: float
    counter_overhead_cycles: float       # one cycle-counter read (instrumentation cost)
    poll_cycles: float                   # one FIFO-status poll iteration (overhead removed)
    cs_to_tdr_cycles: float              # median, counter reads around the stores included
    launch_cycles: float                 # median, TDR store -> TX FIFO empty observed
    cs_to_tdr_spread_cycles: float = 0.0   # max - min
    launch_spread_cycles: float = 0.0
    frames: int = 0

    @property
    def cs_to_tdr_s(self) -> float:
        return max(self.cs_to_tdr_cycles - self.counter_overhead_cycles, 0.0) / self.cpu_hz

    @property
    def launch_s(self) -> float:
        # The empty FIFO is seen up to one poll after it happened: take the middle.
        return max(self.launch_cycles - self.counter_overhead_cycles - 0.5 * self.poll_cycles, 0.0) / self.cpu_hz

    @property
    def poll_uncertainty_s(self) -> float:
        return 0.5 * max(self.poll_cycles, 1.0) / self.cpu_hz

    @property
    def jitter_s(self) -> float:
        return 0.5 * (self.cs_to_tdr_spread_cycles + self.launch_spread_cycles) / self.cpu_hz

    def as_dict(self) -> dict:
        return {"cpu_hz": self.cpu_hz, "counter_overhead_cycles": self.counter_overhead_cycles,
                "poll_cycles": self.poll_cycles, "cs_to_tdr_cycles": self.cs_to_tdr_cycles,
                "launch_cycles": self.launch_cycles, "cs_to_tdr_spread_cycles": self.cs_to_tdr_spread_cycles,
                "launch_spread_cycles": self.launch_spread_cycles, "frames": self.frames,
                "cs_to_tdr_s": self.cs_to_tdr_s, "launch_s": self.launch_s}


@dataclass(frozen=True)
class SwitchDelayEstimate:
    """delta_mux with its parts, their kinds and the uncertainty software can bound."""

    method: str
    spi_hz_actual: float
    cs_to_first_rising_s: float
    t_sclk_s: float
    high_fraction: float
    uncertainty_s: float                       # combined bound of the measured/configured parts
    components: Dict[str, dict] = field(default_factory=dict)
    unverified: List[dict] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def delta_mux_s(self) -> float:
        return self.cs_to_first_rising_s + self.t_sclk_s + self.high_fraction * self.t_sclk_s

    @property
    def sclk(self) -> SclkTiming:
        return SclkTiming(self.spi_hz_actual, self.cs_to_first_rising_s, self.high_fraction)

    @property
    def legacy(self) -> bool:
        return self.method == METHOD_LEGACY

    def as_dict(self) -> dict:
        return {"revision": SWITCH_DELAY_REVISION, "method": self.method, "spi_hz_actual": self.spi_hz_actual,
                "cs_to_first_rising_s": self.cs_to_first_rising_s, "t_sclk_s": self.t_sclk_s,
                "sclk_high_fraction": self.high_fraction, "delta_mux_s": self.delta_mux_s,
                "delta_mux_kind": CALCULATED, "uncertainty_s": self.uncertainty_s,
                "components": self.components, "unverified": list(self.unverified), "notes": list(self.notes),
                "physical_connection_time_verified": False}


def _component(value: float, kind: str, uncertainty: float = 0.0, detail: str = "") -> dict:
    return {"value_s": float(value), "kind": kind, "uncertainty_s": float(uncertainty), "detail": detail}


def _unverified() -> List[dict]:
    return [{"name": name, "detail": detail, "status": "unverified", "bound_s": None} for name, detail in UNVERIFIED]


def _duty(clock: LpspiClock, high_fraction: float) -> tuple:
    """(high fraction, its uncertainty in seconds): an odd divider splits one functional clock."""
    unc = 0.5 * clock.t_func_s if clock.divider % 2 else 0.0
    return float(high_fraction), unc


def estimate(clock: LpspiClock, launch: Optional[SoftwareLaunch] = None, *,
             high_fraction: float = 0.5) -> SwitchDelayEstimate:
    """delta_mux from the LPSPI configuration and (when available) the measured software launch."""
    high, duty_unc = _duty(clock, high_fraction)
    pcs = clock.pcs_to_sck_s
    comps = {
        "pcs_to_sck_s": _component(pcs, CONFIGURED if clock.origin == "ccr_read_back" else CALCULATED, 0.0,
                                   "(PCSSCK + 1) / f_lpspi, PCSSCK %d (%s)" % (clock.pcssck, clock.origin)),
        "t_sclk_s": _component(clock.t_sclk_s, CONFIGURED if clock.origin == "ccr_read_back" else CALCULATED, 0.0,
                               "(SCKDIV + 2) / f_lpspi, SCKDIV %d" % clock.sckdiv),
        "sclk_high_s": _component(high * clock.t_sclk_s, ASSUMED if duty_unc else CALCULATED, duty_unc,
                                  "duty %.3f of the SCLK period" % high),
    }
    notes: List[str] = []
    if launch is not None:
        sw = launch.cs_to_tdr_s + launch.launch_s
        comps["cs_to_tdr_s"] = _component(launch.cs_to_tdr_s, MEASURED, 0.5 * launch.cs_to_tdr_spread_cycles / launch.cpu_hz,
                                          "CS store -> TDR store, %d frames, counter read %.0f cycles removed"
                                          % (launch.frames, launch.counter_overhead_cycles))
        comps["launch_s"] = _component(launch.launch_s, MEASURED,
                                       math.hypot(launch.poll_uncertainty_s,
                                                  0.5 * launch.launch_spread_cycles / launch.cpu_hz),
                                       "TDR store -> TX FIFO empty (poll %.0f cycles, half removed)" % launch.poll_cycles)
        method = METHOD_MEASURED if clock.origin == "ccr_read_back" else METHOD_CONFIGURED
        unc_parts = [comps["cs_to_tdr_s"]["uncertainty_s"], comps["launch_s"]["uncertainty_s"], duty_unc]
    else:
        sw = ASSUMED_SOFTWARE_LAUNCH_S
        comps["software_launch_s"] = _component(sw, ASSUMED, ASSUMED_SOFTWARE_LAUNCH_BOUND_S,
                                                "no firmware characterisation: assumed CS-to-launch time")
        notes.append("software launch not measured (firmware without capv2timing): assumed %.0f +- %.0f ns"
                     % (ASSUMED_SOFTWARE_LAUNCH_S * 1e9, ASSUMED_SOFTWARE_LAUNCH_BOUND_S * 1e9))
        method = METHOD_CONFIGURED
        unc_parts = [ASSUMED_SOFTWARE_LAUNCH_BOUND_S, duty_unc]
    cs_to_rise = sw + pcs
    comps["cs_to_first_rising_s"] = _component(cs_to_rise, CALCULATED, 0.0, "software launch + PCS-to-SCK delay")
    unc = math.sqrt(sum(u * u for u in unc_parts))
    return SwitchDelayEstimate(method, clock.spi_hz, cs_to_rise, clock.t_sclk_s, high, unc, comps, _unverified(),
                               notes)


def legacy_estimate(spi_hz_actual: float, first_clock_delay_ns: float, high_fraction: float = 0.5) -> SwitchDelayEstimate:
    """The earlier universal estimate: an assumed CS-to-first-rising delay (25 ns default) at any clock."""
    t = 1.0 / float(spi_hz_actual)
    comps = {"cs_to_first_rising_s": _component(first_clock_delay_ns * 1e-9, ASSUMED, float("nan"),
                                                "universal first-clock-delay assumption"),
             "t_sclk_s": _component(t, CALCULATED), "sclk_high_s": _component(high_fraction * t, ASSUMED)}
    return SwitchDelayEstimate(METHOD_LEGACY, float(spi_hz_actual), first_clock_delay_ns * 1e-9, t, high_fraction,
                               float("nan"), comps, _unverified(),
                               ["legacy estimate: universal first-clock delay, not configuration specific"])


def launch_from_reply(values: Dict[str, object]) -> SoftwareLaunch:
    """SoftwareLaunch from a parsed ``capv2timing`` reply."""
    def num(name):
        return float(values[name])
    return SoftwareLaunch(num("cpu_hz"), num("counter_overhead_cycles"), num("poll_cycles"), num("cs_to_tdr_med"),
                          num("launch_med"), num("cs_to_tdr_max") - num("cs_to_tdr_min"),
                          num("launch_max") - num("launch_min"), int(num("frames")))


def clock_from_reply(values: Dict[str, object]) -> LpspiClock:
    return LpspiClock.from_ccr(int(str(values["ccr"]), 0), float(values["lpspi_src_hz"]))


def estimate_from_reply(values: Optional[Dict[str, object]], spi_hz_set: float,
                        high_fraction: float = 0.5) -> SwitchDelayEstimate:
    """Best available estimate: the firmware reply when present, else the divider formula."""
    if values:
        return estimate(clock_from_reply(values), launch_from_reply(values), high_fraction=high_fraction)
    return estimate(LpspiClock.from_divider_formula(spi_hz_set), None, high_fraction=high_fraction)
