"""v2_test (TestBoard_7953, CapTest firmware 1.11.0 ``capv2``): one sensor alternating with Vmid,
two independent added waits, a measured settled baseline per timing condition and repeat, and a
joint fit of the sensor-side (C_pz) and drain-side (C_d) capacitance of the v2 voltage model.

Widget-free: the ``v2_test`` tab (``v2_test_panel.py``), the tests and offline replay use it.

Terms (plan-captest-testboard7953-v2.md): ``Lag_m`` (``T_m_lag``) is the added wait while the
sensor is connected, ``Lag_l`` (``T_l_lag``) the added wait while the MUX is parked on Vmid (the
disconnected, leakage interval; called ``T_e``/``Lag_e`` before 2026-11-24 - files with the old
names are obsolete). Both are added to the firmware's mandatory guard and never coupled.

Timing of every transition comes from the recorded CS timestamps, each phase period separately
(T_CS,l after the sensor sample, T_CS,m before the next one; firmware overhead, added lags and
interrupt pauses land in the period where they happened; nothing is averaged or scaled across the
phases). delta_mux, the CS fall to the MUX selection, is a configuration-specific *estimate*
(``pzt_force_engine...v2.switch_delay``): T_m = T_CS,m - delta_mux and T_l = T_CS,l + delta_mux.
The firmware's independent pattern duration checks the bookkeeping of the recorded periods; it
cannot check delta_mux, which cancels in T_m + T_l. The frame-overhead constant below is a
planning estimate only.

Record layout (``v2_protocol``): park frames (the pre-switch Vmid group), then pattern frame f
commands the sensor for even f and Vmid for odd f; frame f returns the input of command f - 2,
so sensor samples are pattern frames 2, 4, ... and the Vmid samples between them 3, 5, ....
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
import copy
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from pzt_force_engine.boards.testboard_7953.v2 import switch_delay as v2switch
from pzt_force_engine.boards.testboard_7953.v2 import timing as v2timing
from pzt_force_engine.boards.testboard_7953.v2.forward import DEFAULT_R_L_OHM, ElectricalParams

from . import protocol, v2_protocol, v2_metadata, array_labels as arrays
from pzt_force_engine.integration.baseline_stats import clipped_mean, BASELINE_ESTIMATOR, CLIP_K, MAD_FLOOR_LSB, MAX_DROPPED_FRACTION
from pzt_force_engine.boards.testboard_7953.v2.sensor_params import ANALYSIS_REVISION
from . import settings as settings_module

VMID_CHANNEL = protocol.VMID_CHANNEL
CODE_DENOMINATOR = 4096
MIN_SPI_HZ = 100_000
MAX_SPI_HZ = 20_000_000
DEFAULT_SPI_RATES_HZ = (5_000_000, 10_000_000, 20_000_000)
DEFAULT_LAGS_US = (0.0, 2.0, 10.0, 50.0)
DISCONNECTED_FIXED_LAG_M_US = 2.0
MAX_LAG_US = v2_protocol.MAX_LAG_NS / 1000.0
# Planning estimate of the firmware overhead per frame (Scope Test board measurement). Never used
# as measured timing: every analysed period comes from the recorded timestamps.
PLANNING_OVERHEAD_NS = 580
# The cycle-counter timestamp is read a constant few tens of ns after the physical CS fall; the
# offset is the same for every frame and cancels in every period. Stored for provenance.
TIMESTAMP_TO_CS_OFFSET_S = 0.0
SUBFOLDER = "v2_test"
LEAD = v2_protocol.LEAD_FRAMES

# Quality flags of one transient.
NOT_SETTLED = "NOT_SETTLED"
SMALL_STARTUP_SPAN = "SMALL_STARTUP_SPAN"
TAG_ERRORS = "TAG_ERRORS"
INCOMPLETE = "INCOMPLETE"
VMID_UNSTABLE = "VMID_UNSTABLE"
VMID_RESET_OFFSET = "VMID_RESET_OFFSET"
TIMING_INVALID = "TIMING_INVALID"
CLIPPED = "CLIPPED"
TOO_SHORT = "TOO_SHORT"
GAP = "UNRECORDED_GAP"
BATCH_TIMING_MISMATCH = "BATCH_TIMING_MISMATCH"
CROSSING_NOT_SUSTAINED = "FIT_CUTOFF_NOT_SUSTAINED"
# An invalid Vmid measurement never feeds an ACCEPTED calibration: the record is kept (raw data and
# flags, for review) but left out of every fit.
CALIBRATION_REJECT_FLAGS = (VMID_UNSTABLE, VMID_RESET_OFFSET)
# A transient with any of these is kept as evidence but not fitted (incomplete coverage, no
# settled baseline, no identifiable startup span, invalid Vmid, or inconsistent timing bookkeeping).
EXCLUDING_FLAGS = (INCOMPLETE, GAP, TOO_SHORT, NOT_SETTLED, SMALL_STARTUP_SPAN,
                   BATCH_TIMING_MISMATCH) + CALIBRATION_REJECT_FLAGS
# Independent pattern duration vs the recorded periods: the two read points (counter before the
# CS store, timestamp after the TDR store) differ by a few cycles at each end.
BATCH_TOLERANCE_CYCLES = 32


class V2TestError(Exception):
    pass


# ------------------------------------------------------------------------- timing conditions

@dataclass(frozen=True)
class Condition:
    """One timing cell: requested SPI clock and the two independent added waits."""

    spi_hz: int
    lag_m_us: float
    lag_l_us: float
    scenario: str = "custom"

    @property
    def command_spi_hz(self) -> int:
        return protocol.spi_command_hz(self.spi_hz)

    @property
    def actual_spi_hz(self) -> float:
        return protocol.actual_spi_hz(self.spi_hz)

    @property
    def lag_m_ns(self) -> int:
        return int(round(self.lag_m_us * 1000.0))

    @property
    def lag_l_ns(self) -> int:
        return int(round(self.lag_l_us * 1000.0))

    @property
    def key(self) -> Tuple[float, int, int]:
        """Identity used for deduplication: (actual SPI clock, Lag_m, Lag_l)."""
        return (round(self.actual_spi_hz, 3), self.lag_m_ns, self.lag_l_ns)

    @property
    def label(self) -> str:
        return "SPI %s, T_m_lag %g us, T_l_lag %g us" % (format_hz(self.actual_spi_hz), self.lag_m_us, self.lag_l_us)

    @property
    def ident(self) -> str:
        return ("spi%gkHz_m%gus_l%gus" % (round(self.actual_spi_hz / 1e3, 3), self.lag_m_us,
                                          self.lag_l_us)).replace(".", "p")

    @classmethod
    def from_dict(cls, data: dict) -> "Condition":
        """Read the current disconnected-interval names only."""
        if "lag_e_us" in data:
            raise V2TestError("Obsolete condition; repeat the measurement")
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


SCENARIOS: Dict[str, str] = {
    "production": "Production-style connected sweep: Lag_l fixed at 0, Lag_m varied (short Vmid interval).",
    "disconnected": "Disconnected sweep: Lag_m fixed (2 us), Lag_l varied (T_m held, T_l varied).",
    "symmetric": "Symmetric reference: Lag_l set equal to Lag_m explicitly (previous equal-gap scenario).",
    "custom": "Custom pairs: Lag_m and Lag_l chosen independently.",
}


def preset_conditions(scenario: str, spi_rates_hz: Sequence[int] = DEFAULT_SPI_RATES_HZ,
                      lags_us: Sequence[float] = DEFAULT_LAGS_US,
                      fixed_lag_m_us: float = DISCONNECTED_FIXED_LAG_M_US) -> List[Condition]:
    out = []
    for hz in spi_rates_hz:
        for lag in lags_us:
            if scenario == "production":
                out.append(Condition(int(hz), float(lag), 0.0, scenario))
            elif scenario == "disconnected":
                out.append(Condition(int(hz), float(fixed_lag_m_us), float(lag), scenario))
            elif scenario == "symmetric":
                out.append(Condition(int(hz), float(lag), float(lag), scenario))
            else:
                raise V2TestError("unknown preset %r" % scenario)
    return out


def build_matrix(conditions: Sequence[Condition]) -> List[Condition]:
    """Deduplicate identical (actual SPI, Lag_m, Lag_l) cells; the first occurrence is kept and the
    scenario names of its duplicates are merged into it. Never a Cartesian product."""
    seen: Dict[tuple, int] = {}
    out: List[Condition] = []
    for cond in conditions:
        if cond.key in seen:
            index = seen[cond.key]
            names = out[index].scenario.split("+")
            if cond.scenario not in names:
                out[index] = replace(out[index], scenario="+".join(names + [cond.scenario]))
            continue
        seen[cond.key] = len(out)
        out.append(cond)
    return out


# --------------------------------------------------------------------------------- setup

@dataclass
class SettlingCriteria:
    """Noise-aware settling test of the sensor tail (recorded defaults of the plan):
    two adjacent windows of ``window_samples`` sensor samples whose medians differ by less than
    max(lsb_floor LSB, se_factor * SE_difference), and a fitted drift over one window below
    max(drift_lsb_floor LSB, se_factor * SE_drift). SEs come from a moving-block bootstrap
    (``block_samples`` per block, ``n_boot`` resamples, fixed ``seed``) because samples correlate."""

    window_samples: int = 64
    lsb_floor: float = 3.0
    se_factor: float = 3.0
    drift_lsb_floor: float = 3.0
    block_samples: int = 8
    n_boot: int = 200
    seed: int = 7953


@dataclass
class V2TestSetup:
    routes: List[Tuple[int, int]] = field(default_factory=lambda: [(2, 5)])
    conditions: List[Condition] = field(default_factory=lambda: build_matrix(preset_conditions("production")))
    repeats: int = 3
    rest_s: float = 3.0                    # sensor rest before every transient (distinct from Vmid warmup)
    rest_retry_factor: float = 2.0         # longer rest when the startup span is too small
    max_rest_retries: int = 2
    min_startup_span_lsb: float = 20.0
    park_frames: int = 64                  # pre-switch Vmid group (recorded)
    # Sent to the firmware for its mandatory guard (acquisition check); the analysis uses the
    # configuration-specific switch-delay estimate instead (this value is only the legacy one).
    first_clock_delay_ns: int = 25
    sclk_high_fraction: float = 0.5        # SCLK duty cycle
    measure_switch_timing: bool = True     # capv2timing before each SPI clock / ADC (firmware 1.12.0)
    r_l_ohm: float = DEFAULT_R_L_OHM
    settling: SettlingCriteria = field(default_factory=SettlingCriteria)
    max_frames: int = v2_protocol.MAX_FRAMES
    max_record_s: float = 60.0
    max_attempts: int = 4                  # frame-count doublings when NOT_SETTLED
    pilot: bool = True
    c_tot_guess_pf: float = 150.0          # planning only
    # Fit window: from the first valid sensor sample until |V_i - V_inf| <= fit_settle_fraction *
    # |V_0 - V_inf| holds for fit_sustain_samples consecutive valid samples (95 % of the transition).
    fit_settle_fraction: float = 0.05
    fit_sustain_samples: int = 3

    def switch_estimate(self, cond: Condition, timing: Optional[dict] = None) -> v2switch.SwitchDelayEstimate:
        """Planning/default switch-delay estimate of a condition (measured parts when given)."""
        return v2switch.estimate_from_reply(timing, cond.command_spi_hz, self.sclk_high_fraction)

    def sclk(self, cond: Condition) -> v2timing.SclkTiming:
        return self.switch_estimate(cond).sclk

    def to_dict(self) -> dict:
        data = asdict(self)
        data["baseline_estimator"] = dict(revision=BASELINE_ESTIMATOR, clip_k=CLIP_K, mad_floor_lsb=MAD_FLOOR_LSB, maximum_dropped_fraction=MAX_DROPPED_FRACTION)
        data["conditions"] = [asdict(c) for c in self.conditions]
        data["routes"] = [list(r) for r in self.routes]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "V2TestSetup":
        data = dict(data)
        data["conditions"] = [Condition.from_dict(c) for c in data.get("conditions", [])]
        data["routes"] = [tuple(r) for r in data.get("routes", [])]
        data["settling"] = SettlingCriteria(**data.get("settling", {}))
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


def format_hz(hz: float) -> str:
    if hz >= 1e6:
        return "%.6g MHz" % (hz / 1e6)
    return "%.6g kHz" % (hz / 1e3)


@dataclass
class TimingPreview:
    """Planning estimate of one condition (never used as measured timing)."""

    condition: Condition
    guard_ns: int
    t_cs_l_s: float
    t_cs_m_s: float
    delta_mux_s: float
    t_l_s: float
    t_m_s: float
    problems: List[str]

    @property
    def ok(self) -> bool:
        return not self.problems


def timing_preview(cond: Condition, setup: V2TestSetup) -> TimingPreview:
    problems = validate_condition(cond, setup)
    hz_cmd = cond.command_spi_hz
    guard = v2_protocol.mandatory_guard_ns(hz_cmd, setup.first_clock_delay_ns)
    base = 16.0 / cond.actual_spi_hz + (guard + PLANNING_OVERHEAD_NS) * 1e-9
    t_cs_l = base + cond.lag_l_ns * 1e-9
    t_cs_m = base + cond.lag_m_ns * 1e-9
    try:
        delta = setup.sclk(cond).delta_mux_s
    except v2timing.TimingError as exc:
        problems.append(str(exc))
        delta = float("nan")
    t_l, t_m = t_cs_l + delta, t_cs_m - delta
    if not (t_m > 0):
        problems.append("T_m would not be positive")
    return TimingPreview(cond, guard, t_cs_l, t_cs_m, delta, t_l, t_m, problems)


def validate_condition(cond: Condition, setup: V2TestSetup) -> List[str]:
    problems = []
    if not MIN_SPI_HZ <= cond.spi_hz <= MAX_SPI_HZ:
        problems.append("SPI clock must be 100 kHz - 20 MHz")
    for name, lag in (("T_m_lag", cond.lag_m_us), ("T_l_lag", cond.lag_l_us)):
        if not (0.0 <= lag <= MAX_LAG_US) or not math.isfinite(lag):
            problems.append("%s must be 0 - %g us" % (name, MAX_LAG_US))
    if not 0 <= setup.first_clock_delay_ns <= 1000:
        problems.append("first-clock delay must be 0 - 1000 ns")
    if problems:
        return problems
    hz_cmd = cond.command_spi_hz
    guard = v2_protocol.mandatory_guard_ns(hz_cmd, setup.first_clock_delay_ns)
    base_ns = 16_000_000_000 // hz_cmd + guard
    clock_ns = 1_000_000_000 // hz_cmd
    # The guard makes zero added lag valid; verify with the firmware's own arithmetic.
    if base_ns < 1000 or base_ns < setup.first_clock_delay_ns + 13 * clock_ns + 325:
        problems.append("zero-lag frame violates the 1 us / 325 ns acquisition limits (guard %d ns)" % guard)
    return problems


# ---------------------------------------------------------------------------- record analysis

def _block_bootstrap(values: np.ndarray, statistic: Callable[[np.ndarray], float], block: int, n_boot: int,
                     rng: np.random.Generator) -> float:
    """SD of a statistic under a moving-block bootstrap (samples are serially correlated)."""
    n = len(values)
    if n < 2:
        return float("nan")
    block = max(1, min(block, n))
    starts = np.arange(n - block + 1)
    n_blocks = int(math.ceil(n / block))
    stats = np.empty(n_boot)
    for b in range(n_boot):
        chosen = rng.choice(starts, n_blocks)
        sample = np.concatenate([values[s:s + block] for s in chosen])[:n]
        stats[b] = statistic(sample)
    return float(np.std(stats, ddof=1))


def _drift(t: np.ndarray, v: np.ndarray, span_s: float) -> float:
    if len(v) < 3 or np.ptp(t) <= 0:
        return float("nan")
    return float(np.polyfit(t, v, 1)[0] * span_s)


@dataclass
class Baseline:
    n: int
    median_v: float
    sd_v: float
    se_v: float
    drift_v: float
    stable: bool
    detail: str = ""
    dropped_count: int = 0
    total_count: int = 0
    estimator: str = BASELINE_ESTIMATOR

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Settling:
    status: str                    # SETTLED | NOT_SETTLED
    window_samples: int
    median_1_v: float = float("nan")
    median_2_v: float = float("nan")
    diff_v: float = float("nan")
    diff_se_v: float = float("nan")
    diff_limit_v: float = float("nan")
    drift_v: float = float("nan")
    drift_se_v: float = float("nan")
    drift_limit_v: float = float("nan")
    tail_start: int = 0            # index into the sensor samples of the baseline (tail) window
    reason: str = ""
    dropped_1: int = 0
    dropped_2: int = 0
    estimator: str = BASELINE_ESTIMATOR

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class TransientAnalysis:
    lsb_v: float
    times_s: np.ndarray            # every recorded frame, from frame 0 (CS fall, unwrapped)
    volts: np.ndarray
    tags: np.ndarray
    expected_tags: np.ndarray
    park_index: np.ndarray         # frames of the pre-switch Vmid group used for V_vmid
    sensor_index: np.ndarray       # frame index of each sensor sample
    sensor_ok: np.ndarray          # tag correct and not clipped
    vmid_index: np.ndarray         # intervening Vmid samples during the alternation
    t_cs_l: np.ndarray             # per transition (sensor sample i -> i+1), measured
    t_cs_m: np.ndarray             # measured
    t_l: np.ndarray                # T_CS,l + delta_mux (calculated with the estimated delta_mux)
    t_m: np.ndarray                # T_CS,m - delta_mux
    timing_ok: np.ndarray
    link_ok: np.ndarray            # predecessor linkage valid (tags, clipping, timing)
    link_reason: List[str]
    fit_mask: np.ndarray           # transitions inside the declared transient fit window
    fit_reason: List[str]          # why a transition is outside the fit window ("" = inside)
    delta_mux_s: float
    first_selection_s: float
    vmid: Baseline
    vmid_alternation: Baseline
    vinf: Baseline
    settling: Settling
    startup_span_lsb: float
    flags: List[str]
    switch: Optional[v2switch.SwitchDelayEstimate] = None
    phases: Dict[str, object] = field(default_factory=dict)
    batch: Dict[str, object] = field(default_factory=dict)
    fit_window: Dict[str, object] = field(default_factory=dict)

    @property
    def sensor_t(self) -> np.ndarray:
        return self.times_s[self.sensor_index]

    @property
    def sensor_v(self) -> np.ndarray:
        return self.volts[self.sensor_index]

    @property
    def v_inf(self) -> float:
        return self.vinf.median_v

    @property
    def v_vmid(self) -> float:
        return self.vmid.median_v

    @property
    def n_transitions(self) -> int:
        return int(len(self.t_l))

    @property
    def fit_sample_index(self) -> np.ndarray:
        """Sensor-sample positions (into sensor_index) used by the fit: predecessors and successors."""
        idx = np.flatnonzero(self.fit_mask)
        return np.unique(np.concatenate([idx, idx + 1])) if len(idx) else np.zeros(0, dtype=int)


def parse_info(info_line: str) -> Optional[dict]:
    """Parsed capv2 info line, or None when absent or unreadable."""
    if not info_line:
        return None
    try:
        return v2_protocol.parse_v2_info(info_line)
    except protocol.FormatError:
        return None


def switch_estimate_for(record: v2_protocol.V2Record, setup: V2TestSetup, info: Optional[dict] = None,
                        timing: Optional[dict] = None) -> v2switch.SwitchDelayEstimate:
    """Best switch-delay estimate available for a record: the firmware's capv2timing measurement of
    the same ADC and SPI setting, else the CCR from the info line, else the divider formula."""
    hf = setup.sclk_high_fraction
    if (timing and int(timing.get("spi_clock_hz", -1)) == int(record.spi_clock_hz)
            and int(timing.get("adc", record.adc)) == int(record.adc)):
        est = v2switch.estimate(v2switch.clock_from_reply(timing), v2switch.launch_from_reply(timing), high_fraction=hf)
    elif info and info.get("ccr") is not None and info.get("lpspi_src_hz"):
        est = v2switch.estimate(v2switch.LpspiClock.from_ccr(info["ccr"], info["lpspi_src_hz"]), None, high_fraction=hf)
    else:
        est = v2switch.estimate(v2switch.LpspiClock.from_divider_formula(record.spi_clock_hz), None, high_fraction=hf)
    actual = protocol.actual_spi_hz(record.spi_clock_hz)
    if abs(est.spi_hz_actual - actual) > 1e-6 * actual:
        est.notes.append("LPSPI clock %.6g Hz differs from the expected %.6g Hz" % (est.spi_hz_actual, actual))
    if timing and est.method != v2switch.METHOD_MEASURED:
        est.notes.append("capv2timing reply is for another ADC or SPI setting; not used")
    return est


def _stats(values: np.ndarray) -> dict:
    values = np.asarray(values, dtype=np.float64)
    if not len(values):
        return {"n": 0}
    return {"n": int(len(values)), "mean_s": float(np.mean(values)), "median_s": float(np.median(values)),
            "sd_s": float(np.std(values, ddof=1)) if len(values) > 1 else 0.0,
            "min_s": float(np.min(values)), "max_s": float(np.max(values))}


def batch_check(record: v2_protocol.V2Record, info: Optional[dict],
                tolerance_cycles: int = BATCH_TOLERANCE_CYCLES) -> dict:
    """Independent pattern duration (firmware, counter read before each CS fall, 64-bit sum from the
    first pattern frame to the first release frame) against the same span rebuilt from the recorded
    phase periods: every pattern frame's period, l after even pattern frames and m after odd ones,
    the last one ending at the first release frame. Park, release and transfer are outside both."""
    out: Dict[str, object] = {
        "boundaries": "CS fall of pattern frame 0 to the CS fall of the first release frame (pattern_frames "
                      "intervals); park frames, release frames and the data transfer are excluded",
        "note": "agreement checks the recorded periods, their count and their phase bookkeeping; delta_mux "
                "cancels in T_m + T_l, so it is not checked"}
    if not info or info.get("pattern_cycles") is None or info.get("release_ts") is None:
        out.update(status="UNAVAILABLE", reason="no independent pattern duration (firmware before 1.12.0)")
        return out
    n_pattern, park = record.pattern_frames, record.park_frames
    if record.n_frames != park + n_pattern or n_pattern < 2:
        out.update(status="INCOMPLETE", reason="the record does not hold the whole pattern")
        return out
    stamps = record.timestamps.astype(np.int64)
    inner = np.diff(stamps[park:park + n_pattern]) & 0xFFFFFFFF
    last = (int(info["release_ts"]) - int(stamps[park + n_pattern - 1])) & 0xFFFFFFFF
    periods = np.append(inner, last).astype(np.int64)
    f = np.arange(n_pattern)
    is_l = f % 2 == 0                      # the wait after an even pattern frame leaves the MUX on Vmid
    sum_l, sum_m = int(periods[is_l].sum()), int(periods[~is_l].sum())
    rebuilt = sum_l + sum_m
    measured = int(info["pattern_cycles"])
    reported = int(info.get("pattern_intervals") or 0)
    diff = measured - rebuilt
    status = "OK"
    reason = ""
    if reported != n_pattern:
        status, reason = "INTERVAL_COUNT_MISMATCH", "firmware summed %d intervals, the pattern has %d" % (reported, n_pattern)
    elif abs(diff) > tolerance_cycles:
        status, reason = "MISMATCH", "independent duration differs by %d cycles" % diff
    cpu = float(record.cpu_hz)
    out.update(status=status, reason=reason, measured_cycles=measured, rebuilt_cycles=rebuilt,
               difference_cycles=int(diff), tolerance_cycles=int(tolerance_cycles), intervals_expected=int(n_pattern),
               intervals_reported=reported, n_l=int(is_l.sum()), n_m=int((~is_l).sum()), sum_l_cycles=sum_l,
               sum_m_cycles=sum_m, measured_s=measured / cpu, rebuilt_s=rebuilt / cpu, difference_s=diff / cpu)
    return out


def analyze_record(record: v2_protocol.V2Record, vref: float, setup: V2TestSetup,
                   cond: Optional[Condition] = None, *, info: Optional[dict] = None,
                   timing: Optional[dict] = None) -> TransientAnalysis:
    crit = setup.settling
    lsb = vref / CODE_DENOMINATOR
    rng = np.random.default_rng(crit.seed)
    n = record.n_frames
    times = record.times_s()          # relative to frame 0; the constant edge offset cancels
    codes = record.codes
    volts = codes.astype(np.float64) * lsb
    tags = record.tags
    expected = record.expected_tags()
    park = record.park_frames
    flags: List[str] = []
    if not record.complete:
        flags.append(INCOMPLETE)
    if record.tag_errors or np.any(tags != expected):
        flags.append(TAG_ERRORS)
    clipped = (codes <= 0) | (codes >= CODE_DENOMINATOR - 1)

    # Pre-switch Vmid group: the first two park words return results of earlier commands.
    park_index = np.arange(min(LEAD, park), min(park, n))
    pv, pt = volts[park_index], times[park_index]
    pv_ok = pv[tags[park_index] == VMID_CHANNEL]
    vmid = _baseline(pv_ok, pt[tags[park_index] == VMID_CHANNEL], lsb, crit, rng, "pre-switch Vmid group")

    f = np.arange(n) - park
    sensor_index = np.flatnonzero((f >= LEAD) & ((f - LEAD) % 2 == 0))
    vmid_index = np.flatnonzero((f >= LEAD + 1) & ((f - LEAD) % 2 == 1))
    sensor_ok = (tags[sensor_index] == record.channel) & ~clipped[sensor_index]
    if np.any(clipped[sensor_index]):
        flags.append(CLIPPED)

    # Transitions A -> C with the Vmid frame B between them (consecutive pattern frames). Each
    # phase period is measured on its own from the timestamps: T_CS,l = B - A, T_CS,m = C - B.
    a_idx = sensor_index[:-1]
    b_idx = a_idx + 1
    c_idx = sensor_index[1:]
    t_cs_l = times[b_idx] - times[a_idx] if len(a_idx) else np.zeros(0)
    t_cs_m = times[c_idx] - times[b_idx] if len(a_idx) else np.zeros(0)
    if cond is None:
        cond = Condition(int(protocol.actual_spi_hz(record.spi_clock_hz)), record.lag_m_ns / 1000.0,
                         record.lag_l_ns / 1000.0)
    switch = switch_estimate_for(record, setup, info, timing)
    sclk = switch.sclk
    delta = switch.delta_mux_s
    t_l, t_m, timing_ok = v2timing.intervals_checked(t_cs_l, t_cs_m, delta)
    # Every period must also allow a valid acquisition (T_m > 0 alone does not prove it).
    acq_ok = np.array([v2timing.acquisition_ok(p, sclk) for p in np.minimum(t_cs_l, t_cs_m)], dtype=bool) \
        if len(t_cs_l) else np.zeros(0, dtype=bool)
    timing_ok = timing_ok & acq_ok
    # Unrecorded time: a period far above its class median (beyond block pauses and interrupt
    # overruns) means frames are missing from the record. Such a span is never scored or bridged.
    gap = _gap_breaks(t_cs_l, t_cs_m, record)
    if np.any(gap):
        flags.append(GAP)
    timing_ok = timing_ok & ~gap
    b_ok = tags[b_idx] == VMID_CHANNEL if len(a_idx) else np.zeros(0, dtype=bool)
    link_ok = sensor_ok[:-1] & sensor_ok[1:] & b_ok & timing_ok
    link_reason = []
    for i in range(len(a_idx)):
        if link_ok[i]:
            link_reason.append("")
        elif gap[i]:
            link_reason.append("gap")
        elif not timing_ok[i]:
            link_reason.append("timing")
        elif not b_ok[i]:
            link_reason.append("vmid_tag")
        elif clipped[a_idx[i]] or clipped[c_idx[i]]:
            link_reason.append("clipped")
        else:
            link_reason.append("tag")
    if len(timing_ok) and not np.all(timing_ok):
        flags.append(TIMING_INVALID)
    batch = batch_check(record, info)
    if batch["status"] in ("MISMATCH", "INTERVAL_COUNT_MISMATCH"):
        flags.append(BATCH_TIMING_MISMATCH)

    # Settled tail and V_inf.
    sv, st = volts[sensor_index], times[sensor_index]
    settling, vinf = _settling(sv, st, sensor_ok, lsb, crit, rng)
    if settling.status != "SETTLED":
        flags.append(NOT_SETTLED if settling.reason != "too_short" else TOO_SHORT)
    # Intervening Vmid samples over the same span as the baseline tail.
    tail_t0 = st[settling.tail_start] if len(st) else 0.0
    vi_sel = (times[vmid_index] >= tail_t0) & (tags[vmid_index] == VMID_CHANNEL)
    vmid_alt = _baseline(volts[vmid_index][vi_sel], times[vmid_index][vi_sel], lsb, crit, rng,
                         "Vmid samples between sensor samples (baseline span)")
    if not vmid.stable or not vmid_alt.stable:
        flags.append(VMID_UNSTABLE)
    if vmid.n and vmid_alt.n:
        limit = max(crit.lsb_floor * lsb, crit.se_factor * math.hypot(vmid.se_v or 0.0, vmid_alt.se_v or 0.0))
        if abs(vmid_alt.median_v - vmid.median_v) > limit:
            flags.append(VMID_RESET_OFFSET)

    first_ok = np.flatnonzero(sensor_ok)
    span = abs(sv[first_ok[0]] - vinf.median_v) / lsb if len(first_ok) and math.isfinite(vinf.median_v) else 0.0
    if span < setup.min_startup_span_lsb:
        flags.append(SMALL_STARTUP_SPAN)

    fit_mask, fit_reason, window = _fit_window(sv, sensor_ok, link_ok, link_reason, settling, vinf, setup)
    if window.get("sustained") is False:
        flags.append(CROSSING_NOT_SUSTAINED)
    first_selection = float(times[park + 1] + delta) if park + 1 < n else float("nan")
    guard_s = record.guard_ns * 1e-9
    clocks_s = 16.0 / switch.spi_hz_actual
    phases = {
        "t_cs_l": dict(_stats(t_cs_l), kind=v2switch.MEASURED),
        "t_cs_m": dict(_stats(t_cs_m), kind=v2switch.MEASURED),
        "t_l": dict(_stats(t_l), kind=v2switch.CALCULATED),
        "t_m": dict(_stats(t_m), kind=v2switch.CALCULATED),
        # What the timestamps hold beyond 16 clocks + guard + the requested lag (firmware overhead,
        # interrupt pauses): measured period minus the configured part, per phase.
        "overhead_l_s": float(np.mean(t_cs_l)) - (clocks_s + guard_s + record.lag_l_ns * 1e-9) if len(t_cs_l) else None,
        "overhead_m_s": float(np.mean(t_cs_m)) - (clocks_s + guard_s + record.lag_m_ns * 1e-9) if len(t_cs_m) else None,
        "sum_identity": "T_l + T_m = T_CS,l + T_CS,m for every transition (delta_mux cancels)",
    }
    return TransientAnalysis(lsb, times, volts, tags, expected, park_index, sensor_index, sensor_ok, vmid_index,
                             t_cs_l, t_cs_m, np.asarray(t_l, float), np.asarray(t_m, float), timing_ok, link_ok,
                             link_reason, fit_mask, fit_reason, delta, first_selection, vmid, vmid_alt, vinf,
                             settling, float(span), flags, switch, phases, batch, window)


GAP_ABS_S = 20e-6          # tolerance above a class median before a period counts as unrecorded time
GAP_REL = 0.5


def _gap_breaks(t_cs_l: np.ndarray, t_cs_m: np.ndarray, record) -> np.ndarray:
    if not len(t_cs_l):
        return np.zeros(0, dtype=bool)
    pause = record.max_pause_cycles / float(record.cpu_hz)
    out = np.zeros(len(t_cs_l), dtype=bool)
    for periods in (t_cs_l, t_cs_m):
        med = float(np.median(periods))
        out |= periods > med + max(GAP_ABS_S, GAP_REL * med) + pause
    return out


def _baseline(v: np.ndarray, t: np.ndarray, lsb: float, crit: SettlingCriteria, rng, detail: str) -> Baseline:
    if len(v) == 0:
        return Baseline(0, float("nan"), float("nan"), float("nan"), float("nan"), False, detail + ": no samples")
    estimate = clipped_mean(v, lsb=lsb)
    statistic = lambda x: clipped_mean(x, lsb=lsb).value
    med = estimate.value
    sd = float(np.std(v, ddof=1)) if len(v) > 1 else 0.0
    se = _block_bootstrap(v, statistic, crit.block_samples, crit.n_boot, rng) if len(v) > 2 else float("nan")
    drift = _drift(t, v, float(np.ptp(t))) if len(v) > 2 else 0.0
    half = len(v) // 2
    stable = not estimate.spiky
    if half >= 4:
        d = statistic(v[half:]) - statistic(v[:half])
        se_d = math.hypot(*(_block_bootstrap(part, statistic, crit.block_samples, crit.n_boot, rng)
                            for part in (v[:half], v[half:])))
        stable &= abs(d) <= max(crit.lsb_floor * lsb, crit.se_factor * (se_d if math.isfinite(se_d) else 0.0))
    return Baseline(estimate.count, med, sd, se, drift, bool(stable), detail + ("; spikes" if estimate.spiky else ""), estimate.dropped_count, estimate.total_count)


def _settling(sv, st, ok, lsb, crit: SettlingCriteria, rng):
    w = int(crit.window_samples)
    valid = np.flatnonzero(ok)
    if len(valid) < 2 * w:
        return (Settling("NOT_SETTLED", w, reason="too_short", tail_start=max(len(sv) - 2 * w, 0)),
                Baseline(0, float("nan"), float("nan"), float("nan"), float("nan"), False, "too few sensor samples"))
    tail = valid[-2 * w:]
    w1, w2 = sv[tail[:w]], sv[tail[w:]]
    e1, e2 = clipped_mean(w1, lsb=lsb), clipped_mean(w2, lsb=lsb)
    statistic = lambda x: clipped_mean(x, lsb=lsb).value
    m1, m2 = e1.value, e2.value
    se1 = _block_bootstrap(w1, statistic, crit.block_samples, crit.n_boot, rng)
    se2 = _block_bootstrap(w2, statistic, crit.block_samples, crit.n_boot, rng)
    se_d = math.hypot(se1, se2)
    diff_limit = max(crit.lsb_floor * lsb, crit.se_factor * se_d)
    t_tail, v_tail = st[tail], sv[tail]
    window_span = float(np.ptp(st[tail[w:]]))
    drift = _drift(t_tail, v_tail, window_span)
    # Drift SE by the block bootstrap of residual blocks around the fitted line.
    coeff = np.polyfit(t_tail, v_tail, 1)
    resid = v_tail - np.polyval(coeff, t_tail)
    n = len(resid)
    block = max(1, min(crit.block_samples, n))
    starts = np.arange(n - block + 1)
    drifts = np.empty(crit.n_boot)
    for b in range(crit.n_boot):
        chosen = rng.choice(starts, int(math.ceil(n / block)))
        sample = np.concatenate([resid[s:s + block] for s in chosen])[:n]
        drifts[b] = np.polyfit(t_tail, np.polyval(coeff, t_tail) + sample, 1)[0] * window_span
    drift_se = float(np.std(drifts, ddof=1))
    drift_limit = max(crit.drift_lsb_floor * lsb, crit.se_factor * drift_se)
    spiky = e1.spiky or e2.spiky
    settled = not spiky and abs(m2 - m1) < diff_limit and abs(drift) < drift_limit
    reason = "" if settled else ("spikes" if spiky else "baseline_step" if abs(m2 - m1) >= diff_limit else "drift")
    v_all = sv[tail]
    vinf = Baseline(int(len(v_all)), statistic(v_all), float(np.std(v_all, ddof=1)),
                    _block_bootstrap(v_all, statistic, crit.block_samples, crit.n_boot, rng),
                    drift, bool(settled), "settled sensor tail (2 x %d samples)" % w, e1.dropped_count+e2.dropped_count, len(v_all))
    return (Settling("SETTLED" if settled else "NOT_SETTLED", w, m1, m2, m2 - m1, se_d, diff_limit, drift, drift_se,
                     drift_limit, int(tail[0]), reason, e1.dropped_count, e2.dropped_count), vinf)


def _fit_window(sv, sensor_ok, link_ok, link_reason, settling: Settling, vinf: Baseline, setup: V2TestSetup):
    """Transient fit window: consecutive sensor samples from the first valid one (V_0) until 95 % of
    the transition toward V_inf is complete, |V_i - V_inf| <= fit_settle_fraction * |V_0 - V_inf|,
    found as a crossing that holds for fit_sustain_samples consecutive valid samples (one noisy
    sample does not end the window). The crossing sample is the last successor in the window; later
    near-baseline samples are left out, and the window never enters the baseline tail. Returns
    (mask, reasons, window description)."""
    n_tr = len(link_ok)
    mask = np.zeros(n_tr, dtype=bool)
    reasons = [""] * n_tr
    tail_start = settling.tail_start
    window: Dict[str, object] = {"fraction": setup.fit_settle_fraction, "sustain_samples": setup.fit_sustain_samples}
    if not math.isfinite(vinf.median_v):
        return mask, ["no_baseline"] * n_tr, dict(window, status="no_baseline")
    valid = np.flatnonzero(sensor_ok)
    if not len(valid):
        return mask, ["no_valid_sample"] * n_tr, dict(window, status="no_valid_sample")
    first = int(valid[0])
    v0 = float(sv[first])
    limit = setup.fit_settle_fraction * abs(v0 - vinf.median_v)
    inside = np.abs(sv - vinf.median_v) <= limit
    sustain = max(1, int(setup.fit_sustain_samples))
    cutoff, sustained, run = None, True, 0
    for k in valid[1:]:
        if k >= tail_start:
            break
        if inside[k]:
            run += 1
            if run == 1:
                start = int(k)
            if run >= sustain:
                cutoff = start
                break
        else:
            run = 0
    if cutoff is None:
        # Never held inside the band before the baseline tail: fall back to the first crossing (or
        # the tail) and say so.
        sustained = False
        crossing = [int(k) for k in valid[1:] if inside[k] and k < tail_start]
        cutoff = crossing[0] if crossing else max(tail_start - 1, first)
    window.update(status="ok", first_index=first, v0=v0, v_inf=float(vinf.median_v), limit_v=float(limit),
                  cutoff_index=int(cutoff), sustained=sustained)
    for i in range(n_tr):
        if i < first:
            reasons[i] = "before_first_valid_sample"
        elif i + 1 >= tail_start:
            reasons[i] = "baseline_window"
        elif i + 1 > cutoff:
            reasons[i] = "after_95pct_settling"
        elif not link_ok[i]:
            reasons[i] = link_reason[i] or "link"
        else:
            mask[i] = True
    window["n_transitions"] = int(mask.sum())
    return mask, reasons, window


# ------------------------------------------------------------------------------ transients

@dataclass
class V2Transient:
    """One acquired (or replayed) capv2 record with its acquisition context and analysis."""

    record: v2_protocol.V2Record
    chunks: List[bytes]
    info_line: str
    condition: Condition
    route: Tuple[int, int]
    purpose: str                   # fit | pilot | comparison
    repeat: int
    attempt: int
    started: datetime
    vref: float
    r_m_ohm: float
    r_m_source: str
    rest_s: float = 0.0
    history: Dict[str, object] = field(default_factory=dict)
    superseded: bool = False       # a later attempt replaced it (still saved as evidence)
    analysis: Optional[TransientAnalysis] = None
    path: str = ""
    fingerprint: str = ""
    sclk_high_fraction: float = 0.5
    switch_timing: Optional[dict] = None   # capv2timing reply used for this record (None: not measured)
    firmware: Dict[str, object] = field(default_factory=dict)
    # Printed physical array labels frozen for this acquisition.
    array_labels: dict = field(default_factory=lambda: {"1": None, "2": None})
    acquired_at_range: list = field(default_factory=list)

    @property
    def info(self) -> Optional[dict]:
        return parse_info(self.info_line)

    @property
    def label(self) -> str:
        return "%s r%d%s" % (self.condition.label, self.repeat + 1,
                             (" (%s)" % self.purpose) if self.purpose != "fit" else "")

    @property
    def flags(self) -> List[str]:
        return list(self.analysis.flags) if self.analysis else []

    def usable_for_fit(self, include_comparisons: bool = False) -> bool:
        a = self.analysis
        purposes = ("fit", "comparison") if include_comparisons else ("fit",)
        return (self.purpose in purposes and not self.superseded and a is not None
                and not any(flag in a.flags for flag in EXCLUDING_FLAGS) and int(a.fit_mask.sum()) >= 2)

    def exclusion_reason(self, include_comparisons: bool = False) -> str:
        if self.purpose != "fit" and not (include_comparisons and self.purpose == "comparison"):
            return self.purpose
        if self.superseded:
            return "superseded by a later attempt"
        a = self.analysis
        if a is None:
            return "not analysed"
        for flag in EXCLUDING_FLAGS:
            if flag in a.flags:
                return flag
        if int(a.fit_mask.sum()) < 2:
            return "fewer than 2 transitions in the fit window"
        return ""


def make_transient(record, chunks, info, cond, route, purpose, repeat, attempt, started, vref, r_m, r_m_src,
                   setup: V2TestSetup, rest_s=0.0, history=None, *, switch_timing: Optional[dict] = None,
                   firmware: Optional[dict] = None, acquired_at_range=None) -> V2Transient:
    transient = V2Transient(record, list(chunks), info, cond, tuple(route), purpose, int(repeat), int(attempt),
                            started, float(vref), float(r_m), r_m_src, float(rest_s), dict(history or {}))
    transient.sclk_high_fraction = setup.sclk_high_fraction
    transient.switch_timing = dict(switch_timing) if switch_timing else None
    transient.firmware = dict(firmware or {})
    reanalyse(transient, setup)
    transient.acquired_at_range = list(acquired_at_range or v2_metadata.acquisition_range(transient))
    return transient


def reanalyse(transient: V2Transient, setup: V2TestSetup) -> TransientAnalysis:
    """(Re)compute a transient's analysis from its raw frames and its saved timing context."""
    transient.analysis = analyze_record(transient.record, transient.vref, setup, transient.condition,
                                        info=transient.info, timing=transient.switch_timing)
    return transient.analysis


def timing_report(t: V2Transient) -> dict:
    """Timing of one record, measured quantities kept apart from calculated and assumed ones."""
    a = t.analysis
    r = t.record
    cond = t.condition
    switch = a.switch.as_dict() if a and a.switch else None
    return {
        "timing_revision": v2timing.TIMING_REVISION,
        "method": a.switch.method if a and a.switch else None,
        "firmware": dict(t.firmware),
        "spi": {"requested_hz": cond.spi_hz, "command_hz": cond.command_spi_hz, "set_on_board_hz": r.spi_clock_hz,
                "actual_hz": a.switch.spi_hz_actual if a and a.switch else cond.actual_spi_hz,
                "kind": v2switch.CONFIGURED},
        "lags": {"lag_m_requested_ns": cond.lag_m_ns, "lag_l_requested_ns": cond.lag_l_ns,
                 "lag_m_applied_ns": r.lag_m_ns, "lag_l_applied_ns": r.lag_l_ns, "guard_ns": r.guard_ns,
                 "kind": v2switch.CONFIGURED},
        "phase_periods": a.phases if a else {},
        "switch_delay": switch,
        "batch_check": a.batch if a else {},
        "statement": ("T_CS,l and T_CS,m are measured from the cycle-counter timestamps. delta_mux is a calculated "
                      "estimate (%s); T_m = T_CS,m - delta_mux and T_l = T_CS,l + delta_mux inherit its "
                      "uncertainty. The physical connection time is not independently verified."
                      % (a.switch.method if a and a.switch else "unknown")),
    }


def timing_report_text(t: V2Transient) -> str:
    """Short human-readable timing summary of one record."""
    rep_ = timing_report(t)
    a = t.analysis
    if a is None:
        return "not analysed"
    sw = a.switch
    lines = ["%s" % t.label,
             "SPI requested %s, actual %s (configured)" % (format_hz(rep_["spi"]["requested_hz"]),
                                                           format_hz(rep_["spi"]["actual_hz"])),
             "Lag_m %g us, Lag_l %g us requested; guard %d ns (configured)" % (
                 t.condition.lag_m_us, t.condition.lag_l_us, t.record.guard_ns)]
    for name, label in (("t_cs_m", "T_CS,m"), ("t_cs_l", "T_CS,l")):
        st = a.phases.get(name, {})
        if st.get("n"):
            lines.append("%s %.4f us mean, SD %.4f us, %.4f-%.4f us, n %d (measured)" % (
                label, st["mean_s"] * 1e6, st["sd_s"] * 1e6, st["min_s"] * 1e6, st["max_s"] * 1e6, st["n"]))
    if sw is not None:
        unc = ("+- %.1f ns" % (sw.uncertainty_s * 1e9)) if math.isfinite(sw.uncertainty_s) else "uncertainty unknown"
        lines.append("delta_mux %.1f ns %s (calculated, %s; CS-to-first-rising %.1f ns)" % (
            sw.delta_mux_s * 1e9, unc, sw.method, sw.cs_to_first_rising_s * 1e9))
        lines.append("unverified: " + ", ".join(u["name"] for u in sw.unverified))
    for name, label in (("t_m", "T_m"), ("t_l", "T_l")):
        st = a.phases.get(name, {})
        if st.get("n"):
            lines.append("%s %.4f us mean, SD %.4f us (calculated)" % (label, st["mean_s"] * 1e6, st["sd_s"] * 1e6))
    b = a.batch or {}
    if b.get("status") in ("OK", "MISMATCH", "INTERVAL_COUNT_MISMATCH"):
        lines.append("batch duration %s: firmware %.6f ms vs recorded periods %.6f ms (%+d cycles, %d intervals)" % (
            b["status"], b["measured_s"] * 1e3, b["rebuilt_s"] * 1e3, b["difference_cycles"], b["intervals_expected"]))
        lines.append("  (checks period bookkeeping only; delta_mux cancels in T_m + T_l)")
    else:
        lines.append("batch duration: %s (%s)" % (b.get("status", "UNAVAILABLE"), b.get("reason", "")))
    return "\n".join(lines)


# --------------------------------------------------------------------------- acquisition

def estimate_pattern_frames(cond: Condition, setup: V2TestSetup, r_m_ohm: float, c_tot_f: Optional[float] = None,
                            gamma: float = 0.9, d0_v: float = 1.25) -> int:
    """Frames for a transient that settles and leaves two baseline windows (planning only; the
    settling test and the doubling retry decide)."""
    preview = timing_preview(cond, setup)
    c_tot = c_tot_f if c_tot_f and c_tot_f > 0 else setup.c_tot_guess_pf * 1e-12
    r_eff = setup.r_l_ohm * r_m_ohm / (setup.r_l_ohm + r_m_ohm)
    tau = r_eff * c_tot
    a = gamma * math.exp(-max(preview.t_m_s, 1e-9) / tau)
    a = min(max(a, 1e-6), 0.999999)
    lsb = 2.5 / CODE_DENOMINATOR
    n_settle = math.ceil(math.log(0.25 * lsb / d0_v) / math.log(a))
    samples = int(1.5 * n_settle) + 2 * setup.settling.window_samples + setup.fit_sustain_samples + 8
    frames = 2 * samples + LEAD
    frames = min(max(frames, 4 * setup.settling.window_samples + 16), frame_limit(cond, setup))
    return max(v2_protocol.MIN_PATTERN_FRAMES, frames - frames % 2)


def frame_limit(cond: Condition, setup: V2TestSetup) -> int:
    """Largest pattern-frame count allowed by the record buffer and the configured time limit."""
    p = timing_preview(cond, setup)
    by_time = int(setup.max_record_s / max(p.t_cs_l_s + p.t_cs_m_s, 1e-9)) * 2
    limit = min(setup.max_frames - setup.park_frames, by_time)
    return max(v2_protocol.MIN_PATTERN_FRAMES, limit - limit % 2)


def expected_duration_s(cond: Condition, setup: V2TestSetup, pattern_frames: int) -> float:
    p = timing_preview(cond, setup)
    base = p.t_cs_m_s - cond.lag_m_ns * 1e-9
    return setup.park_frames * base + pattern_frames / 2 * (p.t_cs_l_s + p.t_cs_m_s)


def rest_wait(clock, seconds: float, should_stop: Callable[[], bool], step: float = 0.1) -> float:
    """Wait with the board parked on Vmid (the sensor floats); cancellable. Returns the time waited."""
    start = clock.now()
    remaining = float(seconds)
    # Count down the requested time (not clock differences): a remainder below the clock's float
    # resolution must not stall the loop.
    while remaining > 1e-9:
        if should_stop():
            break
        part = min(step, remaining)
        clock.sleep(part)
        remaining -= part
    return float(clock.now() - start)


def firmware_version_tuple(text: str) -> Tuple[int, ...]:
    try:
        return tuple(int(part) for part in str(text).split(".")[:3])
    except ValueError:
        return (0,)


def require_capability(client) -> Dict[str, str]:
    caps = client.v2_caps()
    if not caps or int(caps.get("layout", 0)) != v2_protocol.LAYOUT or caps.get("lags") != "independent":
        raise V2TestError("v2_test needs CapTest firmware %s or newer with the capv2 two-lag capability "
                          "(independent Lag_m and Lag_l); press 'Flash test firmware'. A single common gap is "
                          "never substituted." % ".".join(str(p) for p in v2_protocol.V2_MIN_FIRMWARE))
    return caps


def timing_supported(caps: Optional[dict]) -> bool:
    """Firmware 1.12.0 characterises the frame start (capv2timing) and reports the batch duration."""
    return bool(caps) and str(caps.get("timing", "0")) == "1"


class Acquirer:
    """Runs transients on one board: rest, capv2, analysis, settle/startup-span retries."""

    def __init__(self, client, setup: V2TestSetup, *, clock, vref: float,
                 log: Callable[[str], None] = lambda text: None,
                 should_stop: Callable[[], bool] = lambda: False,
                 on_transient: Callable[[V2Transient], None] = lambda t: None,
                 caps: Optional[dict] = None, firmware: Optional[dict] = None):
        self.client = client
        self.caps = dict(caps or {})
        self.firmware = dict(firmware or {})
        self.timing_cache: Dict[Tuple[int, int], Optional[dict]] = {}
        self.setup = setup
        self.clock = clock
        self.vref = vref
        self.log = log
        self.should_stop = should_stop
        self.on_transient = on_transient
        self.history: Dict[str, object] = {}
        self._spi = None

    def set_spi(self, cond: Condition) -> None:
        hz = cond.command_spi_hz
        if self._spi != hz:
            if not self.client.set_spi_clock(hz):
                raise V2TestError("the firmware rejected SPI clock %d Hz" % hz)
            self._spi = hz

    def switch_timing(self, adc: int) -> Optional[dict]:
        """capv2timing of this ADC at the current SPI setting (measured once per setting)."""
        if not (self.setup.measure_switch_timing and timing_supported(self.caps)):
            return None
        key = (int(adc), int(self._spi or 0))
        if key not in self.timing_cache:
            try:
                self.timing_cache[key] = self.client.v2_timing(adc)
            except Exception as exc:              # the record still gets the configured estimate
                self.log("capv2timing failed on ADC %d: %s" % (adc, exc))
                self.timing_cache[key] = None
        return self.timing_cache[key]

    def acquire_once(self, route, cond: Condition, pattern_frames: int, *, purpose: str, repeat: int, attempt: int,
                     rest_s: float, r_m: float, r_m_source: str) -> V2Transient:
        adc, channel = route
        self.set_spi(cond)
        timing = self.switch_timing(adc)
        waited = rest_wait(self.clock, rest_s, self.should_stop)
        if self.should_stop():
            raise V2TestError("stopped")
        history = dict(self.history)
        history["rest_requested_s"] = rest_s
        history["rest_waited_s"] = waited
        started = datetime.now(timezone.utc)
        expected = expected_duration_s(cond, self.setup, pattern_frames)
        record, chunks, info = self.client.v2_record(
            adc, channel, self.setup.park_frames, pattern_frames, cond.lag_m_ns, cond.lag_l_ns,
            self.setup.first_clock_delay_ns, expected_s=max(expected * 1.5 + 1.0, 2.0), should_cancel=self.should_stop)
        acquired_at_range = [v2_metadata.utc(started), v2_metadata.utc()]
        self.history = {"previous_route": "%d:%d" % (adc, channel), "previous_condition": cond.ident,
                        "previous_end_clock_s": float(self.clock.now()), "previous_purpose": purpose}
        transient = make_transient(record, chunks, info, cond, route, purpose, repeat, attempt, started, self.vref,
                                   r_m, r_m_source, self.setup, waited, history, switch_timing=timing,
                                   firmware=self.firmware, acquired_at_range=acquired_at_range)
        return transient

    def acquire(self, route, cond: Condition, pattern_frames: int, *, purpose: str, repeat: int, r_m: float,
                r_m_source: str) -> Tuple[V2Transient, List[V2Transient]]:
        """Acquire until settled with a sufficient startup span or the limits are reached. Returns
        (final transient, every attempt including the final one)."""
        setup = self.setup
        rest = setup.rest_s
        frames = pattern_frames
        attempts: List[V2Transient] = []
        span_retries = 0
        doublings = 0
        limit = frame_limit(cond, setup)
        while True:
            t = self.acquire_once(route, cond, frames, purpose=purpose, repeat=repeat, attempt=len(attempts) + 1,
                                  rest_s=rest, r_m=r_m, r_m_source=r_m_source)
            if attempts:
                attempts[-1].superseded = True
            attempts.append(t)
            self.on_transient(t)
            flags = t.flags
            if (NOT_SETTLED in flags or TOO_SHORT in flags) and frames < limit and doublings < setup.max_attempts - 1:
                doublings += 1
                new = min(frames * 2, limit)
                frames = new - new % 2
                self.log("%s: not settled (%s); repeating with %d frames"
                         % (t.label, t.analysis.settling.reason, frames))
                continue
            if SMALL_STARTUP_SPAN in flags and span_retries < setup.max_rest_retries:
                span_retries += 1
                rest *= setup.rest_retry_factor
                self.log("%s: startup span %.1f LSB is small; repeating after %.3g s rest"
                         % (t.label, t.analysis.startup_span_lsb, rest))
                continue
            break
        return attempts[-1], attempts


# ------------------------------------------------------------------------------- utilities

def safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text)


def output_root(board_id: str):
    path = settings_module.results_dir(board_id) / SUBFOLDER
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------- parameter snapshots

BASELINE_SHIFT_VMID = "VMID_SHIFT"
BASELINE_SHIFT_VINF = "VINF_SHIFT"
EXTRAPOLATION = "EXTRAPOLATION"


@dataclass
class ParamSnapshot:
    """Frozen, identified parameters of one route (fitted, entered or loaded). A comparison uses a
    snapshot unchanged; changing timing inputs never refits it."""

    id: str
    route: Tuple[int, int]
    params: ElectricalParams
    c_pz_origin: str
    c_d_origin: str
    r_m_source: str
    source: str
    status: List[str] = field(default_factory=list)
    t_m_range_s: Optional[Tuple[float, float]] = None
    t_l_range_s: Optional[Tuple[float, float]] = None
    spi_hz_values: List[float] = field(default_factory=list)
    v_vmid_ref: Optional[Tuple[float, float]] = None          # (median, SE) over the fit records
    v_inf_refs: Dict[str, Tuple[float, float]] = field(default_factory=dict)   # condition key -> (V_inf, SE)
    uncertainty: Dict[str, float] = field(default_factory=dict)
    created: str = ""
    source_fingerprint: str = ""
    mapped_from: str = ""          # explicit mapping: route of the file entry these values came from
    metadata: dict = field(default_factory=dict)

    @staticmethod
    def make_id(route, params: ElectricalParams, origins, source: str) -> str:
        text = json.dumps({"route": list(route), "params": params.as_dict(), "origins": list(origins),
                           "source": source}, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    @property
    def label(self) -> str:
        return "%s  A%d:%d  C_pz %.2f pF (%s)  C_d0 %.2f pF, k %.3f /V (%s)  %s" % (
            self.id[:8], self.route[0], self.route[1], self.params.c_pz_f * 1e12, self.c_pz_origin,
            self.params.c_d_f * 1e12, self.params.k_cd_per_v, self.c_d_origin, "+".join(self.status))

    def as_dict(self) -> dict:
        return {"id": self.id, "route": list(self.route), "params": self.params.as_dict(),
                "c_pz_origin": self.c_pz_origin, "c_d_origin": self.c_d_origin, "r_m_source": self.r_m_source,
                "source": self.source, "status": list(self.status),
                "t_m_range_s": list(self.t_m_range_s) if self.t_m_range_s else None,
                "t_l_range_s": list(self.t_l_range_s) if self.t_l_range_s else None,
                "spi_hz_values": list(self.spi_hz_values),
                "v_vmid_ref": list(self.v_vmid_ref) if self.v_vmid_ref else None,
                "v_inf_refs": {k: list(v) for k, v in self.v_inf_refs.items()},
                "uncertainty": dict(self.uncertainty), "created": self.created,
                "source_fingerprint": self.source_fingerprint, "mapped_from": self.mapped_from, "metadata": copy.deepcopy(self.metadata)}

    @classmethod
    def from_dict(cls, d: dict) -> "ParamSnapshot":
        p = d["params"]
        if "t_e_range_s" in d or "k_cd_per_v" not in p:
            raise V2TestError("Obsolete parameter snapshot; repeat the measurement")
        params = ElectricalParams.from_dict(p)
        return cls(d["id"], tuple(d["route"]), params, d["c_pz_origin"], d["c_d_origin"], d.get("r_m_source", ""),
                   d.get("source", ""), list(d.get("status", [])),
                   tuple(d["t_m_range_s"]) if d.get("t_m_range_s") else None,
                   tuple(d["t_l_range_s"]) if d.get("t_l_range_s") else None,
                   list(d.get("spi_hz_values", [])), tuple(d["v_vmid_ref"]) if d.get("v_vmid_ref") else None,
                   {k: tuple(v) for k, v in (d.get("v_inf_refs") or {}).items()},
                   {k: v for k, v in (d.get("uncertainty") or {}).items() if v is not None},
                   d.get("created", ""), d.get("source_fingerprint", ""), d.get("mapped_from", ""), copy.deepcopy(d.get("metadata", {})))


def cond_key_text(cond: Condition) -> str:
    return "%.3f|%d|%d" % cond.key


def snapshot_from_fit(route, fit, used: Sequence[V2Transient], r_m_source: str, source: str) -> ParamSnapshot:
    """Snapshot of a fit; used are the transients that entered it (reference baselines and ranges)."""
    t_m = np.concatenate([t.analysis.t_m[t.analysis.fit_mask] for t in used]) if used else np.zeros(0)
    t_l = np.concatenate([t.analysis.t_l[t.analysis.fit_mask] for t in used]) if used else np.zeros(0)
    vm = np.array([t.analysis.v_vmid for t in used if math.isfinite(t.analysis.v_vmid)])
    vm_ref = None
    if len(vm):
        se = float(np.std(vm, ddof=1) / math.sqrt(len(vm))) if len(vm) > 1 else \
            float(used[0].analysis.vmid.se_v or 0.0)
        vm_ref = (float(np.median(vm)), se)
    refs: Dict[str, List[float]] = {}
    for t in used:
        refs.setdefault(cond_key_text(t.condition), []).append(t.analysis.v_inf)
    v_inf_refs = {}
    for key_text, values in refs.items():
        arr = np.array(values)
        se = float(np.std(arr, ddof=1) / math.sqrt(len(arr))) if len(arr) > 1 else 0.0
        v_inf_refs[key_text] = (float(np.median(arr)), se)
    unc = {k: v for k, v in fit.bootstrap.items() if k.endswith("rel_sd") or k == "k_sd_per_v"}
    origins = (fit.c_pz_origin, fit.c_d_origin)
    snap_id = ParamSnapshot.make_id(route, fit.params, origins, source)
    return ParamSnapshot(snap_id, tuple(route), fit.params, fit.c_pz_origin, fit.c_d_origin, r_m_source, source,
                         list(fit.status), (float(t_m.min()), float(t_m.max())) if len(t_m) else None,
                         (float(t_l.min()), float(t_l.max())) if len(t_l) else None,
                         sorted({round(t.condition.actual_spi_hz, 3) for t in used}), vm_ref, v_inf_refs, unc,
                         v2_metadata.utc(), metadata=v2_metadata.fit_metadata(route, used))


def snapshot_from_values(route, params: ElectricalParams, c_pz_origin: str, c_d_origin: str, r_m_source: str,
                         source: str, source_fingerprint: str = "", status=None, t_m_range=None, t_l_range=None,
                         spi_values=None) -> ParamSnapshot:
    snap_id = ParamSnapshot.make_id(route, params, (c_pz_origin, c_d_origin), source + source_fingerprint)
    return ParamSnapshot(snap_id, tuple(route), params, c_pz_origin, c_d_origin, r_m_source, source,
                         list(status or []), t_m_range, t_l_range, list(spi_values or []),
                         created=v2_metadata.utc(), source_fingerprint=source_fingerprint, metadata=v2_metadata.fit_metadata(route, []))


# ---------------------------------------------------------------------------- comparison

@dataclass
class ComparisonResult:
    id: str
    snapshot_id: str
    transient: V2Transient
    rms_v: float
    rms_lsb: float
    n: int
    flags: List[str]
    baseline: Dict[str, object]
    extrapolation: List[str]
    created: str

    @property
    def label(self) -> str:
        return "compare %s with %s: RMS %.2f LSB%s" % (self.transient.condition.label, self.snapshot_id[:8],
                                                      self.rms_lsb, " (extrapolated)" if self.extrapolation else "")

    def as_dict(self, folder=None) -> dict:
        record = self.transient.path
        if folder and record:
            record = os.path.relpath(record, folder)
        return {"id": self.id, "snapshot_id": self.snapshot_id, "record": record,
                "condition": asdict(self.transient.condition), "rms_v": self.rms_v, "rms_lsb": self.rms_lsb,
                "n": self.n, "flags": list(self.flags), "baseline": self.baseline,
                "extrapolation": list(self.extrapolation), "created": self.created,
                "purpose": "comparison using fixed parameters"}


def compare_transient(t: V2Transient, snap: ParamSnapshot, *, item_id: str = "", created: str = "") -> ComparisonResult:
    """Predict a freshly measured transient with frozen parameters and its own new V_inf; compare
    its baselines with the snapshot's references (flagged, never forced to match)."""
    from . import v2_fit

    a = t.analysis
    pred = v2_fit.predict_transient(t, snap.params)
    flags = list(a.flags)
    floor = 3.0 * a.lsb_v
    baseline: Dict[str, object] = {"v_vmid_new": a.v_vmid, "v_vmid_new_se": a.vmid.se_v,
                                   "v_inf_new": a.v_inf, "v_inf_new_se": a.vinf.se_v}
    if snap.v_vmid_ref:
        ref, se = snap.v_vmid_ref
        delta = a.v_vmid - ref
        limit = max(floor, 3.0 * math.hypot(se or 0.0, a.vmid.se_v if math.isfinite(a.vmid.se_v) else 0.0))
        baseline.update({"v_vmid_ref": ref, "v_vmid_shift": delta, "v_vmid_limit": limit})
        if abs(delta) > limit:
            flags.append(BASELINE_SHIFT_VMID)
    ref = snap.v_inf_refs.get(cond_key_text(t.condition))
    if ref:
        delta = a.v_inf - ref[0]
        limit = max(floor, 3.0 * math.hypot(ref[1] or 0.0, a.vinf.se_v if math.isfinite(a.vinf.se_v) else 0.0))
        baseline.update({"v_inf_ref": ref[0], "v_inf_shift": delta, "v_inf_limit": limit})
        if abs(delta) > limit:
            flags.append(BASELINE_SHIFT_VINF)
    else:
        baseline["v_inf_ref"] = None
        baseline["v_inf_note"] = "no fit record at this timing; V_inf depends on timing, so no shift test"
    extrap = []
    window = a.fit_mask & a.link_ok
    tm, tl = a.t_m[window], a.t_l[window]
    if snap.t_m_range_s and len(tm) and (tm.min() < snap.t_m_range_s[0] * 0.98 or tm.max() > snap.t_m_range_s[1] * 1.02):
        extrap.append("T_m outside the fitted range")
    if snap.t_l_range_s and len(tl) and (tl.min() < snap.t_l_range_s[0] * 0.98 or tl.max() > snap.t_l_range_s[1] * 1.02):
        extrap.append("T_l outside the fitted range")
    if snap.spi_hz_values and round(t.condition.actual_spi_hz, 3) not in [round(v, 3) for v in snap.spi_hz_values]:
        extrap.append("SPI rate not used for fitting")
    if extrap:
        flags.append(EXTRAPOLATION)
    return ComparisonResult(item_id or ("cmp-" + t.condition.ident + "-" + datetime.now().strftime("%H%M%S%f")),
                            snap.id, t, pred.rms_v, pred.rms_lsb, pred.n, flags, baseline, extrap,
                            created or datetime.now().isoformat(timespec="seconds"))


# ------------------------------------------------------------------------------- session

class V2Session:
    """State of one v2_test session: transients, fits, append-only analysis revisions, parameter
    snapshots and comparisons."""

    def __init__(self, board_id: str, vref: float, setup: V2TestSetup, *, created: Optional[datetime] = None,
                 folder=None, board_instance: str = "", firmware: Optional[dict] = None,
                 capability: Optional[dict] = None, array_labels=None, origin="hardware", layout_hash=None, mapping=None):
        from .array_labels import labels
        self.array_labels = labels(array_labels or {"1": None, "2": None})
        self.session_id = uuid.uuid4().hex
        self.origin = origin
        default_layout, default_mapping = v2_metadata.context(board_id)
        self.layout_hash, self.mapping = layout_hash or default_layout, mapping or default_mapping
        self.latest_error = ""
        self.latest_notice = ""
        self.board_id = board_id
        self.vref = float(vref)
        self.setup = setup
        self.created = created or datetime.now(timezone.utc)
        self.folder = folder
        self.board_instance = board_instance
        self.firmware = dict(firmware or {})
        self.capability = dict(capability or {})
        self.transients: List[V2Transient] = []
        self.fits: Dict[Tuple[int, int], object] = {}
        self.analyses: List[dict] = []
        self.snapshots: Dict[str, ParamSnapshot] = {}
        self.comparisons: List[ComparisonResult] = []
        self.routes_info: Dict[str, dict] = {}
        self.notes: List[str] = []
        # Loaded parameters, one snapshot per physical route; never shared across routes.
        self.loaded: Dict[str, ParamSnapshot] = {}
        # Shared-C_d tests per ADC (SharedCdResult.as_dict of the latest test).
        self.shared_cd: Dict[int, dict] = {}

    def set_loaded(self, snap: ParamSnapshot) -> None:
        """Register loaded parameters for the route they were loaded (or explicitly mapped) to."""
        self.snapshots[snap.id] = snap
        self.loaded["%d:%d" % tuple(snap.route)] = snap

    def loaded_for(self, route) -> ParamSnapshot:
        """The loaded parameters of exactly this route; never another route's values."""
        route = tuple(route)
        snap = self.loaded.get("%d:%d" % route)
        if snap is None:
            raise V2TestError("'Use loaded value' for A%d:%d needs parameters loaded for that channel (or a file "
                              "mapped to it explicitly); parameters loaded for another channel are not applied" % route)
        if tuple(snap.route) != route:
            raise V2TestError("loaded parameters belong to A%d:%d, not A%d:%d" % (tuple(snap.route) + route))
        info = self.routes_info.get("%d:%d" % route)
        if info and abs(float(info["r_m_ohm"]) - snap.params.r_m_ohm) > 1e-9 * snap.params.r_m_ohm:
            raise V2TestError("loaded parameters for A%d:%d used R_m %.6g ohm, the board configuration gives %.6g ohm"
                              % (route + (snap.params.r_m_ohm, float(info["r_m_ohm"]))))
        return snap

    def route_transients(self, route, purpose: str = "fit") -> List[V2Transient]:
        return [t for t in self.transients if t.route == tuple(route) and t.purpose == purpose]

    def latest_snapshot(self, route) -> Optional[ParamSnapshot]:
        for revision in reversed(self.analyses):
            if tuple(revision.get("route", ())) == tuple(route) and revision.get("snapshot_id") in self.snapshots:
                return self.snapshots[revision["snapshot_id"]]
        return None

    def save(self) -> str:
        from . import v2_io
        return v2_io.save_session(self)

    def add_transient(self, t: V2Transient, store: bool = True) -> None:
        t.array_labels = dict(self.array_labels)
        self.transients.append(t)
        if store:
            from . import v2_io
            if self.folder is None:
                self.folder = v2_io.session_folder(self.board_id, self.created)
            v2_io.save_record(t, self.folder)

    def analyse_route(self, route, fit_config, *, kind: str = "fit", note: str = "",
                      source_fingerprint: str = "", include_comparisons: bool = False
                      ) -> Tuple[object, Optional[ParamSnapshot]]:
        """Fit (or evaluate) one route from its saved transients and append an analysis revision.
        The record of an earlier revision is never replaced. Comparison records join only when
        include_comparisons is set (an explicit Refit)."""
        from . import v2_fit

        transients = self.route_transients(route)
        if include_comparisons:
            transients = transients + self.route_transients(route, "comparison")
        usable = [t for t in transients if t.usable_for_fit(include_comparisons)]
        inputs = [v2_fit.inputs_from_transient(t) for t in usable]
        inputs = [i for i in inputs if i is not None]
        result = v2_fit.fit_channel(inputs, fit_config)
        self.fits[tuple(route)] = result
        revision_id = "%s-%d" % (kind, len(self.analyses) + 1)
        info = self.routes_info.get("%d:%d" % tuple(route), {})
        snap = None
        if result.params is not None:
            source = "session %s analysis %s" % (self.session_id, revision_id)
            snap = snapshot_from_fit(route, result, usable, info.get("r_m_source", ""), source)
            snap.source_fingerprint = source_fingerprint
            self._snapshot_metadata(snap, revision_id)
            self.snapshots[snap.id] = snap
        self.analyses.append({
            "id": revision_id, "kind": kind, "route": list(route),
            "created": v2_metadata.utc(), "note": note,
            "config": {k: (list(v) if isinstance(v, tuple) else v) for k, v in vars(fit_config).items()},
            "include_comparisons": include_comparisons,
            "timing": {"timing_revision": v2timing.TIMING_REVISION,
                       "switch_delay_revision": v2switch.SWITCH_DELAY_REVISION,
                       "methods": sorted({t.analysis.switch.method for t in usable if t.analysis.switch})},
            "loaded_snapshot_id": self.loaded.get("%d:%d" % tuple(route)).id
            if "%d:%d" % tuple(route) in self.loaded else None,
            "records_used": [t.fingerprint for t in usable],
            "excluded": {"%s %s r%d a%d" % (t.purpose, t.condition.ident, t.repeat + 1, t.attempt):
                         t.exclusion_reason(include_comparisons) for t in transients if t not in usable},
            "fit": result.as_dict(), "snapshot_id": snap.id if snap else None})
        self._publish_latest()
        return result, snap

    def analyse_shared_cd(self, adc: int, configs: Dict[Tuple[int, int], object], *, note: str = ""):
        """Test whether the listed channels of one ADC share C_d0 and k: one joint fit (C_pz per channel)
        against each channel's individual fit of the same records. Appends a ``shared_cd`` revision and
        one parameter snapshot per channel (source names the shared test); the individual fits stay."""
        from . import v2_fit

        groups, used = {}, {}
        for route, cfg in configs.items():
            route = tuple(route)
            if route[0] != adc:
                raise V2TestError("A%d:%d is not on ADC %d" % (route + (adc,)))
            usable = [t for t in self.route_transients(route) if t.usable_for_fit()]
            inputs = [i for i in (v2_fit.inputs_from_transient(t) for t in usable) if i is not None]
            groups[route] = (inputs, cfg)
            used[route] = usable
        individual = {r: f for r, f in self.fits.items() if r in groups and f is not None and f.params is not None
                      and f.k_cd_origin == v2_fit.k_origin(groups[r][1])}
        result = v2_fit.fit_shared_cd(groups, individual=dict(individual))
        revision_id = "shared_cd-%d" % (len(self.analyses) + 1)
        snapshot_ids = {}
        for route in result.routes:
            key = "%d:%d" % route
            info = self.routes_info.get(key, {})
            source = "session %s analysis %s (C_d0 and k shared by ADC %d: %s)" % (
                self.created.isoformat(timespec="seconds"), revision_id, adc,
                ", ".join("A%d:%d" % r for r in result.routes))
            fake = v2_fit.FitResult(result.params[key], groups[route][1].c_pz_mode, v2_fit.FIT, [result.status],
                                    float("nan"), result.rms_lsb[key], 0, float("nan"), [])
            snap = snapshot_from_fit(route, fake, used[route], info.get("r_m_source", ""), source)
            self.snapshots[snap.id] = snap
            snapshot_ids[key] = snap.id
        doc = result.as_dict()
        doc["snapshot_ids"] = snapshot_ids
        self.shared_cd[adc] = doc
        self.analyses.append({
            "id": revision_id, "kind": "shared_cd", "adc": adc, "routes": [list(r) for r in result.routes],
            "created": v2_metadata.utc(), "note": note,
            "config": {"%d:%d" % r: {k: (list(v) if isinstance(v, tuple) else v) for k, v in vars(c).items()}
                       for r, c in configs.items()},
            "records_used": {"%d:%d" % r: [t.fingerprint for t in used[r]] for r in used},
            "shared": doc, "fit": None, "snapshot_id": None})
        return result

    def _snapshot_metadata(self, snap, analysis_id):
        metadata = snap.metadata
        if not metadata.get('array_labels') or not any(metadata['array_labels'].values()):
            metadata.update(array_labels=copy.deepcopy(self.array_labels), **arrays.route_identity(self.array_labels,snap.route))
        metadata.update(snapshot_id=snap.id,analysis_id=analysis_id,session=self.session_id)
        metadata.setdefault('fitted_at',v2_metadata.utc())
        for key,value in dict(origin=self.origin,board_instance=self.board_instance,layout_hash=self.layout_hash,mapping=self.mapping,voltage_span_v=self.vref).items():
            metadata.setdefault(key,value)

    def _publish_latest(self):
        if self.folder is None:
            return
        from . import v2_io
        try:
            v2_io.save_latest(self,self.layout_hash,simulated=self.origin=='simulated')
            self.latest_error=''
        except Exception as exc:
            self.latest_error='Latest V2 parameters could not be saved: '+str(exc)

    def add_snapshot(self, snap: ParamSnapshot, *, kind: str, note: str = "") -> None:
        self._snapshot_metadata(snap, "%s-%d" % (kind,len(self.analyses)+1))
        self.snapshots[snap.id] = snap
        self.analyses.append({"id": "%s-%d" % (kind, len(self.analyses) + 1), "kind": kind,
                              "route": list(snap.route), "created": datetime.now().isoformat(timespec="seconds"),
                              "note": note, "snapshot_id": snap.id, "fit": None})
        self._publish_latest()


def fit_config_for(session: V2Session, route, *, c_pz_mode="fit", c_pz_value_f=None, c_d_mode="fit",
                   c_d_value_f=None, cd_voltage_dependent: bool = True, k_cd_per_v: Optional[float] = None):
    """Fit configuration of one route. A 'loaded' capacitance always comes from the parameters loaded
    for this route (``V2Session.loaded_for``); a value passed in for it is ignored, so values loaded
    for one channel are never applied to another. A loaded C_d brings its own slope k and reference
    voltage. An entered C_d uses ``k_cd_per_v`` (0 when not given); a fitted C_d fits k unless
    ``k_cd_per_v`` fixes it or ``cd_voltage_dependent`` is off (constant C_d)."""
    from . import v2_fit
    v_ref = session.vref / 2.0
    if v2_fit.LOADED in (c_pz_mode, c_d_mode):
        snap = session.loaded_for(route)
        if c_pz_mode == v2_fit.LOADED:
            c_pz_value_f = snap.params.c_pz_f
        if c_d_mode == v2_fit.LOADED:
            c_d_value_f = snap.params.c_d_f
            k_cd_per_v = snap.params.k_cd_per_v
            v_ref = snap.params.v_cd_ref_v
            cd_voltage_dependent = True
    if c_d_mode == v2_fit.ENTERED and k_cd_per_v is None:
        k_cd_per_v = 0.0
    info = session.routes_info.get("%d:%d" % tuple(route), {})
    return v2_fit.FitConfig(r_m_ohm=float(info["r_m_ohm"]), r_l_ohm=session.setup.r_l_ohm, c_pz_mode=c_pz_mode,
                            c_pz_value_f=c_pz_value_f, c_d_mode=c_d_mode, c_d_value_f=c_d_value_f,
                            cd_voltage_dependent=cd_voltage_dependent, k_cd_per_v=k_cd_per_v, v_cd_ref_v=v_ref)


def _park_and_restore(client, restore_spi_hz, log) -> None:
    try:
        client.abort()
    except Exception as exc:               # the run result (or its error) matters more
        log("Could not park the converters: %s" % exc)
    if restore_spi_hz:
        try:
            client.set_spi_clock(int(restore_spi_hz))
        except Exception as exc:
            log("Could not restore SPI clock %d Hz: %s" % (restore_spi_hz, exc))


def run_session(client, session: V2Session, *, clock, bias_lookup: Callable[[int, int], Tuple[float, str]],
                restore_spi_hz: Optional[int] = None, store: bool = True,
                log: Callable[[str], None] = lambda text: None,
                progress: Callable[[int, int, str], None] = lambda done, total, text: None,
                should_stop: Callable[[], bool] = lambda: False,
                on_transient: Callable[[V2Transient], None] = lambda t: None,
                on_fit: Callable[[Tuple[int, int], object], None] = lambda route, fit: None,
                fit_modes: Optional[dict] = None) -> V2Session:
    """Channel-major run: every condition and repeat of one sensor, its fit and its saved result,
    before the next sensor. Other ADCs stay parked; afterwards every converter is parked and the
    prior SPI clock restored, also after an error or a cancellation."""
    setup = session.setup
    from .array_labels import require_connected, connector_for_adc
    for route in setup.routes:
        require_connected(session.array_labels, connector_for_adc(route[0]))
    problems = [p for c in setup.conditions for p in validate_condition(c, setup)]
    if not setup.conditions or problems:
        raise V2TestError("invalid timing matrix: %s" % ("; ".join(sorted(set(problems))) or "no conditions"))
    caps = require_capability(client)
    status = client.status()
    session.firmware = {"version": status.version, "git": status.git, "build": status.build,
                        "boot_id": "0x%X" % status.boot_id}
    session.capability = dict(caps)
    modes = dict(fit_modes or {})
    from . import v2_fit
    if v2_fit.LOADED in (modes.get("c_pz_mode"), modes.get("c_d_mode")):
        # Every route needs its own loaded parameters before anything is measured.
        missing = [r for r in setup.routes if "%d:%d" % tuple(r) not in session.loaded]
        if missing:
            raise V2TestError("'Use loaded value' needs parameters loaded for every tested channel; missing for %s"
                              % ", ".join("A%d:%d" % tuple(r) for r in missing))
    total = len(setup.routes) * (len(setup.conditions) * setup.repeats + (1 if setup.pilot else 0))
    done = 0

    def stored(t: V2Transient) -> None:
        t.array_labels = dict(session.array_labels)
        session.add_transient(t, store)
        on_transient(t)

    acq = Acquirer(client, setup, clock=clock, vref=session.vref, log=log, should_stop=should_stop,
                   on_transient=stored, caps=caps, firmware=session.firmware)
    try:
        for route in setup.routes:
            adc, channel = route
            r_m, r_m_source = bias_lookup(adc, channel)
            session.routes_info["%d:%d" % tuple(route)] = {"r_m_ohm": float(r_m), "r_m_source": r_m_source}
            log("v2_test A%d:%d: R_m %.4g ohm (%s), %d conditions x %d repeats; leave the sensor unloaded and "
                "untouched" % (adc, channel, r_m, r_m_source, len(setup.conditions), setup.repeats))
            c_tot = None
            if setup.pilot:
                cond = setup.conditions[0]
                frames = estimate_pattern_frames(cond, setup, r_m)
                pilot, _ = acq.acquire(route, cond, frames, purpose="pilot", repeat=0, r_m=r_m,
                                       r_m_source=r_m_source)
                c_tot = _pilot_c_tot(pilot, setup, r_m)
                done += 1
                progress(done, total, "pilot %s" % cond.label)
                log("pilot: %s, settling %s, C_tot planning estimate %s" % (
                    pilot.label, pilot.analysis.settling.status,
                    ("%.0f pF" % (c_tot * 1e12)) if c_tot else "none"))
            for cond in setup.conditions:
                frames = estimate_pattern_frames(cond, setup, r_m, c_tot)
                for repeat in range(setup.repeats):
                    if should_stop():
                        raise V2TestError("stopped")
                    t, _attempts = acq.acquire(route, cond, frames, purpose="fit", repeat=repeat, r_m=r_m,
                                               r_m_source=r_m_source)
                    frames = max(frames, t.record.pattern_frames)
                    done += 1
                    progress(done, total, "A%d:%d %s repeat %d" % (adc, channel, cond.label, repeat + 1))
                    log("%s: V_inf %.4f V, V_vmid %.4f V, %s, %d fit transitions%s" % (
                        t.label, t.analysis.v_inf, t.analysis.v_vmid, t.analysis.settling.status,
                        int(t.analysis.fit_mask.sum()), (", flags " + "+".join(t.flags)) if t.flags else ""))
            result, _snap = session.analyse_route(route, fit_config_for(session, route, **modes), kind="fit")
            log("fit A%d:%d: %s" % (adc, channel, result.summary()))
            if store:
                session.save()
            on_fit(tuple(route), result)
    finally:
        _park_and_restore(client, restore_spi_hz, log)
        if store and session.transients:
            try:
                session.save()
            except OSError as exc:
                log("Could not save the session: %s" % exc)
    return session


def _pilot_c_tot(pilot: V2Transient, setup: V2TestSetup, r_m: float) -> Optional[float]:
    """Planning estimate of C_tot from the pilot's decay ratio (gamma taken as 1, then doubled)."""
    a = pilot.analysis
    if a is None or a.n_transitions < 4 or not math.isfinite(a.v_inf):
        return None
    idx = np.flatnonzero(a.fit_mask)
    if len(idx) < 3:
        return None
    x = a.sensor_v[idx] - a.v_inf
    y = a.sensor_v[idx + 1] - a.v_inf
    keep = np.abs(x) > 5 * a.lsb_v
    if keep.sum() < 2:
        return None
    ratio = float(np.sum(x[keep] * y[keep]) / np.sum(x[keep] ** 2))
    if not 0 < ratio < 1:
        return None
    tau = float(np.mean(a.t_m[idx])) / -math.log(ratio)
    r_eff = setup.r_l_ohm * r_m / (setup.r_l_ohm + r_m)
    return 2.0 * tau / r_eff


def measure_and_compare(client, session: V2Session, snap: ParamSnapshot, cond: Condition, *, clock,
                        restore_spi_hz: Optional[int] = None, store: bool = True,
                        log: Callable[[str], None] = lambda text: None,
                        should_stop: Callable[[], bool] = lambda: False,
                        on_transient: Callable[[V2Transient], None] = lambda t: None,
                        current_r_m: Optional[Tuple[float, str]] = None) -> ComparisonResult:
    """Fresh unloaded measurement at a new timing on the snapshot's route, predicted with the frozen
    snapshot (no refit). Saved as a new record linked to the snapshot; the original fit is unchanged."""
    problems = validate_condition(cond, session.setup)
    if problems:
        raise V2TestError("; ".join(problems))
    route = snap.route
    r_m, r_m_source = current_r_m if current_r_m else (snap.params.r_m_ohm, snap.r_m_source)
    if abs(r_m - snap.params.r_m_ohm) > 1e-9 * snap.params.r_m_ohm:
        raise V2TestError("the board configuration gives R_m %.6g ohm for A%d:%d but the parameter snapshot used "
                          "%.6g ohm; map the parameters explicitly before comparing"
                          % (r_m, route[0], route[1], snap.params.r_m_ohm))
    caps = require_capability(client)
    session.snapshots.setdefault(snap.id, snap)
    session.routes_info.setdefault("%d:%d" % tuple(route), {"r_m_ohm": float(r_m), "r_m_source": r_m_source})

    def stored(t: V2Transient) -> None:
        t.array_labels = dict(session.array_labels)
        session.add_transient(t, store)
        on_transient(t)

    acq = Acquirer(client, session.setup, clock=clock, vref=session.vref, log=log, should_stop=should_stop,
                   on_transient=stored, caps=caps, firmware=session.firmware)
    try:
        frames = estimate_pattern_frames(cond, session.setup, r_m, snap.params.c_tot_f, snap.params.gamma)
        repeat = len([c for c in session.comparisons if c.transient.condition.key == cond.key])
        t, _attempts = acq.acquire(route, cond, frames, purpose="comparison", repeat=repeat, r_m=r_m,
                                   r_m_source=r_m_source)
        result = compare_transient(t, snap)
        session.comparisons.append(result)
        log("Measure and compare %s with %s: RMS %.3f mV (%.2f LSB), V_inf %.4f V, V_vmid %.4f V%s" % (
            cond.label, snap.id[:8], result.rms_v * 1e3, result.rms_lsb, t.analysis.v_inf, t.analysis.v_vmid,
            (", flags " + "+".join(result.flags)) if result.flags else ""))
        return result
    finally:
        _park_and_restore(client, restore_spi_hz, log)
        if store and session.transients:
            try:
                session.save()
            except OSError as exc:
                log("Could not save the session: %s" % exc)
