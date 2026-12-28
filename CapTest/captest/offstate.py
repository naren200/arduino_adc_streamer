"""Off-state (disconnected) discharge of one sensor channel: the tau_off characterization.

Hypothesis tested here (Force Calibration plan, section 6.4)::

    V_sensor_off(T) = V_target + (V_release - V_target) * exp(-T / tau_off),   V_target = 0 V

The time constant is the *combined* off-state behaviour of sensor, strip, PCB and the
unselected mux path in the tested wiring; nothing here isolates intrinsic sensor leakage and
nothing here needs Coff, so no Roff is ever reported.

Measurement (firmware ``capoff``): charge the sensor near VD with capalt-style cycles, release
it, wait a disconnected time, then probe with the same capalt cycles. The first probe sample
is not the stored voltage: the sensor is reconnected to the shared node, so it is read through
the electrical map of the CapTest fit,

    U_probe = VD - E * ((1 - c0 - c1*d) * d + qv),   d = VD - V_stored,   E = exp(-Tc / (Rb*Ctotal))

(`force_model.predict`). ``V_stored`` is the release voltage propagated through the off time.
That map is part of the observation model: a read floor above 0 V is *not* a leakage target.

The module is widget- and serial-free. Statuses of acquisition, qualification and application
are separate; a proposed or failed model is never applied automatically.
"""

from __future__ import annotations

from . import array_labels as arrays

import base64
import hashlib
import json
import math
from dataclasses import dataclass, field
from functools import cached_property
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import force_model as fm
from . import protocol

SCHEMA = "captest-offstate-2"

KIND_ZERO_TARGET = "zero_target_exponential"
KIND_EFFECTIVE = "effective_observation"

# acquisition status
ACQ_NOT_MEASURED = "not_measured"
ACQ_ACQUIRED = "acquired"
ACQ_FAILED = "failed"
ACQ_CANCELLED = "cancelled"
# qualification status
QUAL_NOT_EVALUATED = "not_evaluated"
QUAL_QUALIFIED = "qualified"
QUAL_BOUNDED = "bounded_negligible"      # only negligible loss over the tested range is shown
QUAL_NOT_IDENTIFIED = "not_identified"
QUAL_REJECTED = "rejected"
# application status
APPLY_NOT_APPLIED = "not_applied"
APPLY_APPLIED = "applied"
APPLY_BOUNDED = "applied_as_bound"

# condition / fit flags
TAG_MISMATCH = "TAG_MISMATCH"
TIMING_INCONSISTENT = "TIMING_INCONSISTENT"
GAP_COUNTER_ADJUSTED = "GAP_COUNTER_ADJUSTED"
WAIT_SHORT = "WAIT_SHORTER_THAN_REQUESTED"
PREP_NOT_SETTLED = "PREP_NOT_SETTLED"
PREP_TOO_SHORT = "PREPARATION_SHORTER_THAN_REQUESTED"
ADC_CLIPPED = "ADC_CLIPPED"
NO_VMID = "NO_VMID_READING"
OUT_OF_DOMAIN = "OUT_OF_READ_MAP_DOMAIN"
FOLLOW_MAP_MISMATCH = "FOLLOW_UP_READ_MAP_MISMATCH"
INCOMPLETE = "INCOMPLETE_BURST"
VD_UNSTABLE = "VD_UNSTABLE"
CONTROL_DRIFT = "CONTROL_DRIFT"
LACK_OF_FIT = "LACK_OF_FIT"
HOLDOUT_FAIL = "HOLDOUT_FAIL"
ZERO_TARGET_REJECTED = "ZERO_TARGET_REJECTED"
NOT_CONVERGED = "JOINT_FIT_NOT_CONVERGED"

MIN_USABLE_CONDITIONS = 8
MIN_DISTINCT_WAITS = 4
MIN_RESOLVED_EACH_SIDE = 2          # conditions with T < tau and with T >= 0.3 tau
MIN_CONTRAST_LSB = 12.0             # least change of the probe reading the decay must produce
VD_SPREAD_LSB = 3.0
CONTROL_DRIFT_LSB = 4.0
PREP_SETTLE_LSB = 4.0
FOLLOW_MAP_LSB = 6.0
CLIP_CODES = 8
MAX_CI_RATIO = 4.0                  # hi/lo of the 95 % interval for a qualified tau
TARGET_FREE_GAIN = 12.0             # chi2 improvement of a free target that rejects 0 V
HOLDOUT_FACTOR = 2.5
DOMAIN_MARGIN = 0.05
PRIMARY_DELTA_CHI2 = 3.84           # 95 % profile interval
NOISE_FLOOR_LSB = 0.5
READ_MAP_FLOOR_LSB = 2.0            # accuracy of the electrical read map (its own fit tolerance)

# What the electrical fit may neglect (see negligible_bound).
NEGLIGIBLE_PER_TRANSITION_LSB = 0.5
NEGLIGIBLE_ACCUMULATED_LSB = 1.0
LONG_TOFF_S = 1.0e-3                # an off time above this is "long" for an electrical fit


class OffStateError(ValueError):
    pass


def _clean(value):
    """JSON-safe copy: NaN/Infinity -> None, numpy -> python."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, np.ndarray):
        return _clean(value.tolist())
    if isinstance(value, (np.floating, float)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    return value


# =================================================================== model for application
@dataclass(frozen=True)
class OffStateModel:
    """A qualified (or bounded) off-state model of one channel.

    ``kind`` says what ``tau_off_s`` means: a physical single-exponential discharge to
    ``target_v`` (``zero_target_exponential``) or an effective observation relaxation
    (``effective_observation``) that is only valid in the tested domain."""

    kind: str
    status: str                                   # qualified | bounded_negligible
    tau_off_s: Optional[float] = None
    target_v: float = 0.0
    tau_ci95_s: Optional[Tuple[float, float]] = None
    tau_lower_bound_s: Optional[float] = None     # 95 % lower bound (bounded or qualified)
    toff_range_s: Tuple[float, float] = (float("nan"), float("nan"))
    v_range: Tuple[float, float] = (float("nan"), float("nan"))     # stored-voltage range tested
    scope: str = "parked"                         # background activity during the wait
    revision: str = ""

    def __post_init__(self) -> None:
        if self.status == QUAL_QUALIFIED:
            if not (self.tau_off_s and math.isfinite(self.tau_off_s) and self.tau_off_s > 0):
                raise OffStateError("a qualified model needs a finite positive tau_off")
        elif self.status == QUAL_BOUNDED:
            if self.tau_off_s is not None:
                raise OffStateError("a bound-only model has no tau_off value")
            if not (self.tau_lower_bound_s and math.isfinite(self.tau_lower_bound_s)
                    and self.tau_lower_bound_s > 0):
                raise OffStateError("a bound-only model needs a finite positive lower bound")
        else:
            raise OffStateError("an applicable model is qualified or bounded_negligible")
        if not self.revision:
            object.__setattr__(self, "revision", self.compute_revision())

    def compute_revision(self) -> str:
        core = {"kind": self.kind, "status": self.status, "tau": self.tau_off_s,
                "target": self.target_v, "lb": self.tau_lower_bound_s, "scope": self.scope,
                "toff": list(self.toff_range_s), "v": list(self.v_range)}
        text = json.dumps(_clean(core), sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    @property
    def corrects(self) -> bool:
        """True when applying it changes predictions (a bound-only model does not)."""
        return self.status == QUAL_QUALIFIED

    def lam(self, toff):
        """exp(-Toff / tau_off) per visit (1.0 for a bound-only model)."""
        toff = np.asarray(toff, dtype=np.float64)
        if not self.corrects:
            return np.ones_like(toff)
        return np.exp(-np.clip(toff, 0.0, None) / self.tau_off_s)

    def propagate(self, v_prev, toff):
        """Stored voltage after an off time: target + (V_release - target) * lam."""
        v_prev = np.asarray(v_prev, dtype=np.float64)
        if not self.corrects:
            return v_prev
        return self.target_v + (v_prev - self.target_v) * self.lam(toff)

    def leakage_model(self) -> fm.LeakageModel:
        """The force-model counterpart (per-visit lambda from the actual Toff)."""
        if not self.corrects:
            return fm.NO_LEAKAGE
        return fm.LeakageModel.from_tau_off(self.tau_off_s, self.target_v, self.revision,
                                            effective=self.kind == KIND_EFFECTIVE)

    def to_json(self) -> dict:
        return _clean({"kind": self.kind, "status": self.status, "tau_off_s": self.tau_off_s,
                       "target_v": self.target_v, "tau_ci95_s": self.tau_ci95_s,
                       "tau_lower_bound_s": self.tau_lower_bound_s,
                       "toff_range_s": self.toff_range_s, "v_range": self.v_range,
                       "scope": self.scope, "revision": self.revision})

    @classmethod
    def from_json(cls, data: dict) -> "OffStateModel":
        def pair(value, default):
            return tuple(float("nan") if v is None else float(v) for v in value) if value else default
        ci = data.get("tau_ci95_s")
        return cls(kind=data["kind"], status=data["status"], tau_off_s=data.get("tau_off_s"),
                   target_v=float(data.get("target_v") or 0.0),
                   tau_ci95_s=tuple(ci) if ci else None,
                   tau_lower_bound_s=data.get("tau_lower_bound_s"),
                   toff_range_s=pair(data.get("toff_range_s"), (float("nan"),) * 2),
                   v_range=pair(data.get("v_range"), (float("nan"),) * 2),
                   scope=data.get("scope", "parked"), revision=data.get("revision", ""))


# ================================================================= one measured condition
@dataclass
class OffCondition:
    """One prepare / wait / probe repeat, reduced to what the fit needs (SI units)."""

    order: int                       # acquisition order (randomised, seed in the sweep)
    wait_requested_s: float
    toff_s: float                    # actual: probe connection - preparation release
    v_release_v: float               # median final preparation voltage (stored-state estimate at release)
    v_probe_v: float                 # first probe sensor sample, tc after the reconnection
    tc_s: float                      # connected time of that probe sample
    v_d: float                       # Vmid reading around the probe (V)
    repeat: int = 0
    is_control: bool = False
    follow_v: List[float] = field(default_factory=list)       # later probe cycles
    follow_tc: List[float] = field(default_factory=list)
    follow_toff: List[float] = field(default_factory=list)
    prep_last_v: List[float] = field(default_factory=list)    # last preparation samples
    prep_hold_s: float = 0.0
    flags: List[str] = field(default_factory=list)
    timing_source: str = "firmware_gap64"     # measured; derived values never mix in silently
    gap_adjustment_cycles: int = 0
    raw_packet_b64: str = ""
    info_line: str = ""

    @property
    def usable(self) -> bool:
        return not any(f in (TAG_MISMATCH, TIMING_INCONSISTENT, INCOMPLETE, NO_VMID, ADC_CLIPPED,
                            PREP_NOT_SETTLED, PREP_TOO_SHORT)
                       for f in self.flags) and all(
            math.isfinite(x) for x in (self.toff_s, self.v_release_v, self.v_probe_v,
                                       self.tc_s, self.v_d)) and self.toff_s > 0 and self.tc_s > 0

    def to_json(self) -> dict:
        return _clean(self.__dict__)

    @classmethod
    def from_json(cls, data: dict) -> "OffCondition":
        known = {f for f in cls.__dataclass_fields__}
        item = {k: v for k, v in data.items() if k in known}
        for name in ("toff_s", "v_release_v", "v_probe_v", "tc_s", "v_d", "wait_requested_s"):
            if item.get(name) is None:
                item[name] = float("nan")
        return cls(**item)


def _wrap32(delta) -> int:
    return int(delta) & 0xFFFFFFFF


def condition_from_burst(off: protocol.OffStateBurst, vref: float, *, order: int = 0,
                         repeat: int = 0, is_control: bool = False, keep_raw: bool = True,
                         packet: Optional[bytes] = None, info_line: str = "") -> OffCondition:
    """Reduce one decoded capoff reply to an OffCondition.

    Off time: ``Toff = t_connect(probe) - t_release(prep)``. Both use the 32-bit time stamps of
    the frames around them; the span between the phases (which can wrap the counter many
    times) comes from the firmware's 64-bit ``gap_cycles``. Every timing convention is the
    capalt one of ``capfit.analyze_alternate``: the sensor commanded in frame j is connected
    delta after the CS fall of frame j+1 (the MUX closes at the 2nd falling SCLK edge,
    ``protocol.mux_select_delay_s``) and released at the CS fall of frame j+S+1, which samples it."""
    b = off.burst
    S, V, L = off.sensor_run, off.vmid_run, off.cycle
    lsb = vref / 4096.0
    flags: List[str] = []
    nan = float("nan")
    cond = OffCondition(order=order, wait_requested_s=off.wait_requested_us * 1e-6, toff_s=nan,
                        v_release_v=nan, v_probe_v=nan, tc_s=nan, v_d=nan, repeat=repeat,
                        is_control=is_control, info_line=info_line)
    if packet is not None and keep_raw:
        cond.raw_packet_b64 = base64.b64encode(packet).decode("ascii")
    if not off.valid_layout() or b.flags & protocol.FLAG_INCOMPLETE:
        cond.flags = [INCOMPLETE]
        return cond

    words = b.words
    tags = (words >> 12).astype(np.int64)
    volts = (words & 0x0FFF).astype(np.float64) * lsb
    stamps = b.timestamps.astype(np.int64)
    P = off.probe_offset
    nP, nQ = off.prep_frames, off.probe_frames

    # Tags: sample frames of each phase must carry the channel (sensor commands) or Vmid.
    for base, n in ((0, nP), (P, nQ)):
        cmds = np.arange(n)
        expected = np.where(cmds % L < S, b.channel, protocol.VMID_CHANNEL)
        if np.any(tags[base + 2:base + 2 + n] != expected):
            flags.append(TAG_MISMATCH)
            break

    # Preparation: estimate the released state from the median of the last nine
    # sensor samples. Require a flat final preparation before treating it as settled.
    last_start = nP - L
    prep_idx = [2 + (last_start - j * L) + S - 1 for j in range(9) if last_start - j * L >= 0]
    prep_v = [float(volts[i]) for i in prep_idx]
    cond.prep_last_v = prep_v[::-1]
    cond.v_release_v = float(np.median(prep_v))
    cond.prep_hold_s = off.prep_hold_cycles / float(b.cpu_hz)
    if len(prep_v) < 6 or abs(np.median(prep_v[:3]) - np.median(prep_v[-3:])) > PREP_SETTLE_LSB * lsb:
        flags.append(PREP_NOT_SETTLED)
    release_frame = last_start + S + 1

    # Off time with the 64-bit span between the phases.
    span32 = _wrap32(stamps[P] - stamps[P - 1])
    gap = off.gap_cycles
    # Original firmware 1.5.0 lost exactly three cycles between two DWT reads.
    # Correct only that known discrepancy; the frame stamps retain the exact
    # low 32 bits, and the reported gap retains the wrap count. Keep the raw
    # reply unchanged and expose the adjustment in the evidence.
    if gap >= 0 and (gap - span32) % (1 << 32) == (1 << 32) - 3:
        gap += 3
        cond.gap_adjustment_cycles = 3
        cond.timing_source = "firmware_gap64_timestamp_adjusted"
        flags.append(GAP_COUNTER_ADJUSTED)
    if gap < 0 or (gap - span32) % (1 << 32) != 0 or gap < span32:
        flags.append(TIMING_INCONSISTENT)
    toff_cycles = (gap + _wrap32(stamps[P + 1] - stamps[P])
                   - _wrap32(stamps[P - 1] - stamps[release_frame]))
    delta = protocol.mux_select_delay_s(b.first_clock_delay_ns, b.spi_clock_hz)
    cond.toff_s = toff_cycles / float(b.cpu_hz) + delta
    if cond.toff_s < off.wait_requested_us * 1e-6 * 0.999:
        flags.append(WAIT_SHORT)

    # First probe cycle.
    u_idx = P + 2 + S - 1
    cond.v_probe_v = float(volts[u_idx])
    cond.tc_s = _wrap32(stamps[P + S + 1] - stamps[P + 1]) / float(b.cpu_hz) - delta
    codes = (words & 0x0FFF).astype(np.int64)
    if codes[u_idx] <= CLIP_CODES or codes[u_idx] >= 4095 - CLIP_CODES or \
            codes[2 + last_start + S - 1] >= 4095 - CLIP_CODES:
        flags.append(ADC_CLIPPED)

    # Later probe cycles: tiny off times (the vmid run), used to check the read map in place.
    cycles = nQ // L
    for j in range(1, cycles):
        start = P + j * L
        cond.follow_v.append(float(volts[start + 2 + S - 1]))
        cond.follow_tc.append(_wrap32(stamps[start + S + 1] - stamps[start + 1]) / float(b.cpu_hz))
        prev = P + (j - 1) * L
        cond.follow_toff.append(_wrap32(stamps[start + 1] - stamps[prev + S + 1]) / float(b.cpu_hz))

    # VD: Vmid readings (tag 15) from the park, the lead frames of both phases and each
    # cycle's closing Vmid frames.
    vmid = [int(w & 0x0FFF) for w in b.vmid_words[-8:] if (w >> 12) == protocol.VMID_CHANNEL]
    for base in (0, P):
        vmid += [int(codes[base + i]) for i in range(2) if tags[base + i] == protocol.VMID_CHANNEL]
    if vmid:
        cond.v_d = float(np.median(vmid)) * lsb
    else:
        flags.append(NO_VMID)
    cond.flags = flags
    return cond


# ================================================================== observation map and fit
def predict_probe(model: fm.RouteModel, v_release, toff, tc, tau_off: float,
                  target: float = 0.0, v_d=None):
    """Probe reading predicted from the release voltage, the actual Toff and the probe's
    connected time: off-state propagation first, then the connected read map. Not a second
    pass through off time inside E (whose interval is Tc)."""
    v_release = np.asarray(v_release, dtype=np.float64)
    toff = np.asarray(toff, dtype=np.float64)
    vd = model.v_d if v_d is None else np.asarray(v_d, dtype=np.float64)
    lam = np.ones_like(toff) if not math.isfinite(tau_off) else np.exp(-toff / tau_off)
    stored = target + (v_release - target) * lam
    d = vd - stored
    decay = np.exp(-np.asarray(tc, dtype=np.float64) / model.tau)
    return vd - decay * ((1.0 - model.c0 - model.c1 * d) * d + model.qv)


@dataclass
class _Data:
    """Arrays of the conditions used by one fit (volts, seconds)."""

    wait: np.ndarray
    toff: np.ndarray
    vrel: np.ndarray
    vprobe: np.ndarray
    tc: np.ndarray
    vd: np.ndarray
    group: np.ndarray            # condition-group id (same requested wait)

    def __len__(self) -> int:
        return len(self.toff)

    def take(self, mask) -> "_Data":
        return _Data(*(getattr(self, f)[mask] for f in
                       ("wait", "toff", "vrel", "vprobe", "tc", "vd", "group")))

    @cached_property
    def median_fit(self):
        """Median observation/timing/reference per requested wait, with replicate weights.

        Raw repeats stay in this object for noise, stability and hold-out checks.
        Cache these arrays because the fit evaluates thousands of trial parameters.
        """
        groups = np.unique(self.group)
        masks = [self.group == g for g in groups]
        values = [np.array([np.median(getattr(self, name)[mask]) for mask in masks])
                  for name in ("wait", "toff", "vrel", "vprobe", "tc", "vd")]
        return _Data(*values, groups), np.array([mask.sum() for mask in masks])


def _arrays(conditions: Sequence[OffCondition]) -> _Data:
    waits = np.array([c.wait_requested_s for c in conditions])
    keys = sorted(set(np.round(waits, 9)))
    group = np.array([keys.index(round(w, 9)) for w in np.round(waits, 9)])
    return _Data(waits, np.array([c.toff_s for c in conditions]),
                 np.array([c.v_release_v for c in conditions]),
                 np.array([c.v_probe_v for c in conditions]),
                 np.array([c.tc_s for c in conditions]),
                 np.array([c.v_d for c in conditions]), group)


def _ssr(model, data: _Data, lsb: float, tau: float, target: float = 0.0) -> float:
    data, weights = data.median_fit
    pred = predict_probe(model, data.vrel, data.toff, data.tc, tau, target, data.vd)
    r = (data.vprobe - pred) / lsb
    return float(np.sum(weights * r ** 2))


def _tau_grid(data: _Data) -> np.ndarray:
    positive = data.toff[data.toff > 0]
    lo = max(float(positive.min()) * 0.02, 1e-7)
    hi = float(positive.max()) * 1e4
    return np.geomspace(lo, hi, 360)


def _best_tau(model, data: _Data, lsb: float, target: float = 0.0):
    """(tau, ssr, grid, costs): grid scan + golden refinement; tau = inf when no decay fits best."""
    grid = _tau_grid(data)
    costs = np.array([_ssr(model, data, lsb, g, target) for g in grid])
    best = int(np.argmin(costs))
    cost_inf = _ssr(model, data, lsb, float("inf"), target)
    if best in (0, len(grid) - 1):
        tau = float(grid[best])
        return (float("inf") if best == len(grid) - 1 and cost_inf <= costs[best] * (1 + 1e-9)
                else tau), (min(cost_inf, costs[best])), grid, costs, cost_inf
    a, b = math.log(grid[best - 1]), math.log(grid[best + 1])
    inv_phi = (math.sqrt(5.0) - 1.0) / 2.0
    c, d = b - inv_phi * (b - a), a + inv_phi * (b - a)
    fc, fd = (_ssr(model, data, lsb, math.exp(c), target), _ssr(model, data, lsb, math.exp(d), target))
    for _ in range(50):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - inv_phi * (b - a)
            fc = _ssr(model, data, lsb, math.exp(c), target)
        else:
            a, c, fc = c, d, fd
            d = a + inv_phi * (b - a)
            fd = _ssr(model, data, lsb, math.exp(d), target)
    tau = math.exp(0.5 * (a + b))
    cost = _ssr(model, data, lsb, tau, target)
    if cost_inf <= cost * (1 + 1e-9):
        return float("inf"), cost_inf, grid, costs, cost_inf
    return tau, cost, grid, costs, cost_inf


@dataclass
class OffStateFit:
    """Result of one qualification attempt (status and numbers; model() when applicable)."""

    status: str                                  # qualified | bounded_negligible | not_identified | rejected
    reason: str = ""
    kind: str = KIND_ZERO_TARGET
    tau_off_s: Optional[float] = None
    tau_ci95_s: Optional[Tuple[float, float]] = None
    tau_lower_bound_s: Optional[float] = None
    target_v: float = 0.0
    noise_lsb: float = float("nan")
    residual_rms_lsb: float = float("nan")
    holdout_rms_lsb: float = float("nan")
    repeatability: Optional[float] = None        # relative spread of tau between the two halves
    n_used: int = 0
    n_excluded: int = 0
    toff_range_s: Tuple[float, float] = (float("nan"), float("nan"))
    v_range: Tuple[float, float] = (float("nan"), float("nan"))
    read_floor_note: str = ""
    flags: List[str] = field(default_factory=list)
    iterations: List[dict] = field(default_factory=list)
    residuals_lsb: List[float] = field(default_factory=list)
    used_orders: List[int] = field(default_factory=list)
    free_target: Optional[dict] = None
    scope: str = "parked"
    uncertainty_basis: str = ("approximate profile interval of weighted wait medians, scaled by raw "
                              "replicate noise; conditional on the electrical read map used; "
                              "the read map's own uncertainty is not included")
    aggregation: str = "median_per_wait"
    comparison: dict = field(default_factory=dict)  # diagnostic compensated-space fits, never auto-applied

    def model(self) -> Optional[OffStateModel]:
        if self.status == QUAL_QUALIFIED:
            return OffStateModel(self.kind, QUAL_QUALIFIED, self.tau_off_s, self.target_v,
                                 self.tau_ci95_s, self.tau_lower_bound_s, self.toff_range_s,
                                 self.v_range, self.scope)
        if self.status == QUAL_BOUNDED:
            return OffStateModel(self.kind, QUAL_BOUNDED, None, self.target_v, None,
                                 self.tau_lower_bound_s, self.toff_range_s, self.v_range, self.scope)
        return None

    def to_json(self) -> dict:
        data = {k: v for k, v in self.__dict__.items()}
        return _clean(data)

    @classmethod
    def from_json(cls, data: dict) -> "OffStateFit":
        known = set(cls.__dataclass_fields__)
        item = {k: v for k, v in data.items() if k in known}
        item.setdefault("aggregation", "individual_readings_least_squares")
        for name in ("tau_ci95_s", "toff_range_s", "v_range"):
            if item.get(name) is not None:
                item[name] = tuple(float("nan") if v is None else v for v in item[name])
            elif name != "tau_ci95_s":
                item[name] = (float("nan"), float("nan"))
        for name in ("noise_lsb", "residual_rms_lsb", "holdout_rms_lsb"):
            if item.get(name) is None:
                item[name] = float("nan")
        return cls(**item)


def _fail(status: str, reason: str, flags: Sequence[str] = (), **extra) -> OffStateFit:
    return OffStateFit(status, reason, flags=list(flags), **extra)


def _profile_interval(model, data: _Data, lsb: float, tau: float, cost_min: float, sigma2: float,
                      delta: float, tau_max: float) -> Tuple[float, float]:
    """Profile-likelihood interval: the taus where the misfit has risen by delta * sigma^2.
    Bracketed outward from the optimum, then bisected (a coarse grid is too blunt for data
    this informative). An end that runs past ``tau_max`` is returned as infinity / 0."""
    limit = cost_min + delta * sigma2

    def over(t: float) -> bool:
        return _ssr(model, data, lsb, t) > limit

    def edge(direction: float) -> float:
        inner, step = tau, 1.02
        while True:
            outer = inner * step if direction > 0 else inner / step
            if outer > tau_max:
                return float("inf")
            if outer < 1e-9:
                return 0.0
            if over(outer):
                break
            inner, step = outer, step * 1.5
        lo_t, hi_t = (inner, outer) if direction > 0 else (outer, inner)
        for _ in range(60):                       # bisect in log tau
            mid = math.sqrt(lo_t * hi_t)
            if over(mid) == over(outer):
                if direction > 0:
                    hi_t = mid
                else:
                    lo_t = mid
            else:
                if direction > 0:
                    lo_t = mid
                else:
                    hi_t = mid
        return math.sqrt(lo_t * hi_t)

    return edge(-1.0), edge(1.0)


def _free_target_gain(model, data: _Data, lsb: float, sigma2: float, cost0: float):
    """Best fit with the target left free (target in -0.4..0.6 V). Returns
    (gain chi2, tau, target)."""
    best = (cost0, float("nan"), 0.0)
    for target in np.linspace(-0.4, 0.6, 21):
        tau, cost, *_ = _best_tau(model, data, lsb, float(target))
        if cost < best[0] and math.isfinite(tau):
            best = (cost, tau, float(target))
    return (cost0 - best[0]) / sigma2, best[1], best[2]


def _holdout(model, data: _Data, lsb: float, scope_tau: float):
    """Leave-one-wait-group-out: refit on the other groups, predict the held-out group."""
    errors: List[float] = []
    taus: List[float] = []
    for g in np.unique(data.group):
        train = data.take(data.group != g)
        test = data.take(data.group == g)
        if len(np.unique(train.group)) < MIN_DISTINCT_WAITS - 1 or len(train) < 5:
            continue
        tau, *_ = _best_tau(model, train, lsb)
        taus.append(tau)
        pred = predict_probe(model, test.vrel, test.toff, test.tc, tau, 0.0, test.vd)
        errors.extend(((test.vprobe - pred) / lsb).tolist())
    if not errors:
        return float("nan"), taus
    return float(math.sqrt(np.mean(np.square(errors)))), taus


def _domain_ok(model: fm.RouteModel, vrel, toff, tau, vd) -> np.ndarray:
    """Conditions whose stored distance below VD lies in the electrical fit's range."""
    stored = vrel * (np.exp(-toff / tau) if math.isfinite(tau) else 1.0)
    d = vd - stored
    ok = np.ones(len(d), dtype=bool)
    if math.isfinite(model.d_max):
        ok &= d <= model.d_max * (1.0 + DOMAIN_MARGIN) + 1e-9
    return ok


def fit_tau_off(conditions: Sequence[OffCondition], model: fm.RouteModel, vref: float = 2.5,
                *, scope: str = "parked", kind: str = KIND_ZERO_TARGET,
                check_domain: bool = True) -> OffStateFit:
    """Fit tau_off of the zero-target hypothesis and decide whether it is supported.

    Never raises on bad data: it returns ``not_identified`` / ``rejected`` with a reason and
    null parameters (a prior qualified result is the caller's to keep). A fit is
    ``qualified`` only when the decay is resolved inside the tested range, the zero-target
    single exponential describes held-out waits and the residual structure, the reference
    and controls are stable and the interval is bounded; ``bounded_negligible`` when only a
    lower bound on tau is supported (loss negligible over the tested waits)."""
    lsb = vref / 4096.0
    flags: List[str] = []
    usable = [c for c in conditions if c.usable]
    n_excluded = len(conditions) - len(usable)
    if len(usable) < MIN_USABLE_CONDITIONS:
        return _fail(QUAL_NOT_IDENTIFIED, "only %d usable conditions (need %d)"
                     % (len(usable), MIN_USABLE_CONDITIONS), n_used=len(usable), n_excluded=n_excluded)
    data = _arrays(usable)
    orders = np.array([c.order for c in usable])
    if len(np.unique(data.group)) < MIN_DISTINCT_WAITS:
        return _fail(QUAL_NOT_IDENTIFIED, "needs at least %d distinct wait times" % MIN_DISTINCT_WAITS,
                     n_used=len(usable), n_excluded=n_excluded)

    # Reference stability and control drift are checked before any model is trusted.
    vd_spread = float(np.ptp(data.vd)) / lsb
    if vd_spread > VD_SPREAD_LSB:
        flags.append(VD_UNSTABLE)
        return _fail(QUAL_REJECTED, "VD moved by %.1f LSB between the repeats" % vd_spread, flags,
                     n_used=len(usable), n_excluded=n_excluded)
    # Stored-state model, first pass over every usable condition, then restricted to the
    # electrical map's tested domain.
    keep = np.ones(len(data), dtype=bool)
    tau, cost, grid, costs, cost_inf = _best_tau(model, data, lsb)
    if check_domain:
        ok = _domain_ok(model, data.vrel, data.toff, tau, data.vd)
        if not ok.all():
            keep = ok
            if keep.sum() < MIN_USABLE_CONDITIONS:
                return _fail(QUAL_NOT_IDENTIFIED, "%d of %d conditions leave the electrical fit's "
                             "distance range (extrapolated read map); too few remain"
                             % (int((~ok).sum()), len(ok)), [OUT_OF_DOMAIN],
                             n_used=int(keep.sum()), n_excluded=n_excluded + int((~ok).sum()))
            data = data.take(keep)
            orders = orders[keep]
            usable = [c for c, k in zip(usable, keep) if k]
            n_excluded += int((~ok).sum())
            flags.append(OUT_OF_DOMAIN)
            if len(np.unique(data.group)) < MIN_DISTINCT_WAITS:
                return _fail(QUAL_NOT_IDENTIFIED, "too few distinct waits remain inside the read-map domain",
                             flags, n_used=len(data), n_excluded=n_excluded)
            tau, cost, grid, costs, cost_inf = _best_tau(model, data, lsb)

    n = len(data)
    pred = predict_probe(model, data.vrel, data.toff, data.tc, tau, 0.0, data.vd)
    residual = (data.vprobe - pred) / lsb
    rms = float(math.sqrt(np.mean(residual ** 2)))
    # Noise of one reading: replicate scatter when repeats exist, else the residual RMS.
    sigma_rep = _replicate_sigma_lsb(data, lsb)
    sigma = max(sigma_rep if math.isfinite(sigma_rep) else rms, NOISE_FLOOR_LSB)
    # Decisions use the noise plus the read map's own accuracy: a systematic map error of a few
    # LSB must not be mistaken for a (small) discharge.
    sigma2 = sigma ** 2 + READ_MAP_FLOOR_LSB ** 2

    common = dict(noise_lsb=sigma, residual_rms_lsb=rms, n_used=n, n_excluded=n_excluded,
                  toff_range_s=(float(data.toff.min()), float(data.toff.max())),
                  v_range=(float((data.vrel * np.exp(-data.toff / tau)).min()) if math.isfinite(tau)
                           else float(data.vrel.min()), float(data.vrel.max())),
                  scope=scope, kind=kind, residuals_lsb=residual.tolist(),
                  used_orders=orders.astype(int).tolist(), flags=list(flags))

    # Reference / preparation / temperature drift: the model residuals must not trend with the
    # acquisition order (short-wait controls are checked on their own, then every condition).
    ctrl = np.array([c.is_control for c in usable])
    # Only the controls: they share one wait, so a model misfit is constant across them and
    # cannot imitate a trend.
    for label, sel in (("short-wait controls", ctrl),):
        if sel.sum() >= 3 and np.ptp(orders[sel]) > 0:
            slope = float(np.polyfit(orders[sel].astype(float), residual[sel], 1)[0])
            drift = abs(slope) * float(np.ptp(orders))
            if drift > CONTROL_DRIFT_LSB and drift > 3.0 * sigma / math.sqrt(sel.sum()):
                common["flags"] = flags + [CONTROL_DRIFT]
                return _fail(QUAL_REJECTED, "the %s drifted by %.1f LSB during the run (reference, "
                             "preparation or temperature changed)" % (label, drift), **common)

    # Contrast: how much can the decay change the probe reading over the tested waits?
    far = predict_probe(model, data.vrel, np.full(n, data.toff.max()), data.tc, 1e-12, 0.0, data.vd)
    near = predict_probe(model, data.vrel, np.full(n, data.toff.min()), data.tc, float("inf"), 0.0, data.vd)
    full_swing_lsb = float(np.median(np.abs(far - near))) / lsb

    # No measurable loss: only a lower bound on tau.
    gain_over_none = (cost_inf - cost) / sigma2
    if not math.isfinite(tau) or gain_over_none < PRIMARY_DELTA_CHI2 * 2:
        lower = _lower_bound(grid, costs, cost_inf, sigma2)
        if lower is not None and lower > 0:
            common["flags"] = flags
            fit = OffStateFit(QUAL_BOUNDED,
                              "no measurable discharge over %.3g-%.3g s: tau_off >= %.3g s (95 %%)"
                              % (data.toff.min(), data.toff.max(), lower),
                              tau_lower_bound_s=lower, **common)
            return fit
        return _fail(QUAL_NOT_IDENTIFIED, "no discharge detected and no bound can be derived", **common)

    lo, hi = _profile_interval(model, data, lsb, tau, cost, sigma2, PRIMARY_DELTA_CHI2,
                               float(grid[-1]))
    ci = (lo, hi)
    common["tau_ci95_s"] = ci if (math.isfinite(lo) and math.isfinite(hi)) else None
    lower_bound = _lower_bound(grid, costs, cost, sigma2)

    # Decay must be resolved on both sides of tau.
    below = int(np.sum(data.toff < tau))
    above = int(np.sum(data.toff >= 0.3 * tau))
    short_swing = float(np.ptp(data.vprobe)) / lsb
    if full_swing_lsb < MIN_CONTRAST_LSB or short_swing < MIN_CONTRAST_LSB * 0.5:
        return _fail(QUAL_NOT_IDENTIFIED, "too little voltage/time contrast: the probe readings change "
                     "by %.1f LSB over the tested waits and a full decay would change them by %.1f LSB"
                     % (short_swing, full_swing_lsb),
                     tau_lower_bound_s=lower_bound, **common)
    if below < MIN_RESOLVED_EACH_SIDE or above < MIN_RESOLVED_EACH_SIDE:
        return _fail(QUAL_NOT_IDENTIFIED,
                     "the decay is not resolved (%d waits shorter than tau, %d near or beyond it): "
                     "extend the wait range" % (below, above), tau_lower_bound_s=lower_bound, **common)
    if not (math.isfinite(lo) and math.isfinite(hi)) or lo <= 0 or hi / lo > MAX_CI_RATIO:
        return _fail(QUAL_NOT_IDENTIFIED,
                     "tau_off is confounded or poorly bounded (95 %% interval %.3g..%.3g s)" % (lo, hi),
                     tau_lower_bound_s=lower_bound, **common)

    # Zero-target hypothesis: a free target that fits significantly better rejects it.
    gain, tau_free, target_free = _free_target_gain(model, data, lsb, sigma2, cost)
    common["free_target"] = {"chi2_gain": gain, "tau_s": tau_free, "target_v": target_free}
    if gain > TARGET_FREE_GAIN and math.isfinite(tau_free) and abs(target_free) > 0.05:
        flags.append(ZERO_TARGET_REJECTED)
        common["flags"] = flags
        return _fail(QUAL_REJECTED,
                     "a discharge toward %.2f V fits significantly better than toward 0 V "
                     "(chi2 gain %.1f): the single exponential to zero is not supported (a different "
                     "target, or a decay that is not a single exponential)"
                     % (target_free, gain), **common)

    # Residual structure and lack of fit against the replicate noise.
    reasons = _lack_of_fit(data, residual, sigma)
    holdout_rms, fold_taus = _holdout(model, data, lsb, tau)
    common["holdout_rms_lsb"] = holdout_rms
    if reasons:
        flags.append(LACK_OF_FIT)
    if math.isfinite(holdout_rms) and holdout_rms > HOLDOUT_FACTOR * max(rms, sigma) + 1.0:
        flags.append(HOLDOUT_FAIL)
        reasons.append("held-out waits are predicted with %.1f LSB RMS against %.1f LSB in-sample"
                       % (holdout_rms, rms))
    common["flags"] = flags
    spread = _half_split_repeatability(model, data, lsb)
    common["repeatability"] = spread
    if reasons:
        return _fail(QUAL_REJECTED, "; ".join(reasons), tau_lower_bound_s=lower_bound, **common)

    note = ("a stable ADC floor above 0 V after a long wait is modelled by the connected read map, "
            "not taken as a leakage destination")
    return OffStateFit(QUAL_QUALIFIED, "", kind=kind, tau_off_s=float(tau),
                       tau_lower_bound_s=lower_bound, target_v=0.0,
                       read_floor_note=note, **{k: v for k, v in common.items()
                                                if k not in ("kind",)})


def _replicate_sigma_lsb(data: _Data, lsb: float) -> float:
    """Pooled standard deviation (LSB) of probe readings repeated at the same wait."""
    num = dof = 0.0
    for g in np.unique(data.group):
        sel = data.group == g
        if sel.sum() >= 2:
            r = data.vprobe[sel] / lsb
            num += float(np.sum((r - r.mean()) ** 2))
            dof += float(sel.sum() - 1)
    return math.sqrt(num / dof) if dof >= 3 else float("nan")


def _lower_bound(grid: np.ndarray, costs: np.ndarray, cost_min: float, sigma2: float
                 ) -> Optional[float]:
    """Smallest tau whose misfit exceeds the 95 % one-sided limit (2.71): tau >= result."""
    limit = min(costs.min(), cost_min) + 2.71 * sigma2
    inside = np.flatnonzero(costs <= limit)
    if not len(inside):
        return None
    return float(grid[inside[0]]) if inside[0] > 0 else None


def _lack_of_fit(data: _Data, residual_lsb: np.ndarray, sigma: float) -> List[str]:
    """Structure the single exponential leaves behind: group means against replicate noise,
    and a trend against log(Toff) and against the release voltage."""
    reasons: List[str] = []
    sigma = math.hypot(sigma, READ_MAP_FLOOR_LSB)     # the read map is only as good as its fit
    groups = np.unique(data.group)
    chi, dof = 0.0, 0
    for g in groups:
        r = residual_lsb[data.group == g]
        chi += len(r) * float(np.median(r)) ** 2 / sigma ** 2
        dof += 1
    if dof >= 3 and chi / dof > 4.0:
        reasons.append("the wait-group residuals are structured (reduced chi2 %.1f): the single "
                       "exponential to zero is not an adequate description" % (chi / dof))
    for name, x in (("log Toff", np.log(np.maximum(data.toff, 1e-12))), ("release voltage", data.vrel)):
        if len(x) >= 8 and np.ptp(x) > 0:
            rho = _spearman(x, residual_lsb)
            # Rank correlation alone fires on noise-level scatter of the regressor; the trend
            # must also be a real change of the probe reading (> 2 sigma over the whole range).
            effect = abs(float(np.polyfit(x, residual_lsb, 1)[0])) * float(np.ptp(x))
            if abs(rho) > 0.6 and effect > 2.0 * sigma:
                reasons.append("residuals trend with %s (rank correlation %.2f, %.1f LSB over the range)"
                               % (name, rho, effect))
    return reasons


def _spearman(x: np.ndarray, y: np.ndarray) -> float:
    rx = np.argsort(np.argsort(x)).astype(float)
    ry = np.argsort(np.argsort(y)).astype(float)
    if rx.std() == 0 or ry.std() == 0:
        return 0.0
    return float(np.corrcoef(rx, ry)[0, 1])


def _half_split_repeatability(model, data: _Data, lsb: float) -> Optional[float]:
    """Relative difference of tau fitted to the even and odd repeats."""
    idx = np.arange(len(data))
    taus = []
    for part in (idx % 2 == 0, idx % 2 == 1):
        sub = data.take(part)
        if len(sub) < 5:
            return None
        tau, *_ = _best_tau(model, sub, lsb)
        taus.append(tau)
    if not all(math.isfinite(t) for t in taus):
        return None
    return float(abs(taus[0] - taus[1]) / (0.5 * (taus[0] + taus[1])))


# ============================================================== joint electrical iteration
def qualify(conditions: Sequence[OffCondition], model: fm.RouteModel, vref: float = 2.5, *,
            refit: Optional[Callable[[OffStateModel], Optional[fm.RouteModel]]] = None,
            max_iterations: int = 5, tolerance: float = 0.02, scope: str = "parked"
            ) -> Tuple[OffStateFit, fm.RouteModel]:
    """tau_off fit with the explicit electrical iteration of plan 6.4.

    The electrical map of the first pass is the short-Toff bootstrap. When a qualified (not
    merely bounded) tau comes out, ``refit(candidate)`` may return the electrical model
    re-fitted with that off-state model applied; the two are iterated until tau changes by
    less than ``tolerance``. A loop that does not converge returns ``not_identified``
    (a leakage-biased original fit is not silently treated as an exact observation map).
    Returns (fit, electrical model used last)."""
    history: List[dict] = []
    current = model
    fit = fit_tau_off(conditions, current, vref, scope=scope)
    history.append({"iteration": 0, "status": fit.status, "tau_off_s": fit.tau_off_s,
                    "electrical_tau_s": current.tau})
    if refit is None or fit.status != QUAL_QUALIFIED:
        fit.iterations = history
        return fit, current
    for k in range(1, max_iterations + 1):
        candidate = fit.model()
        updated = refit(candidate)
        if updated is None:
            break
        current = updated
        previous = fit.tau_off_s
        fit = fit_tau_off(conditions, current, vref, scope=scope)
        history.append({"iteration": k, "status": fit.status, "tau_off_s": fit.tau_off_s,
                        "electrical_tau_s": current.tau})
        if fit.status != QUAL_QUALIFIED:
            fit.flags = list(fit.flags) + [NOT_CONVERGED]
            fit.iterations = history
            return fit, current
        if abs(fit.tau_off_s - previous) <= tolerance * previous:
            fit.iterations = history
            return fit, current
    # no convergence
    failed = _fail(QUAL_NOT_IDENTIFIED, "the electrical fit and tau_off did not converge in %d iterations"
                   % max_iterations, [NOT_CONVERGED], n_used=fit.n_used, n_excluded=fit.n_excluded,
                   scope=scope)
    failed.iterations = history
    return failed, current


# ============================================================ negligible-leakage bound
def negligible_bound(tau_lower_bound_s: Optional[float], toff_max_s: float, v_max: float,
                     lsb: float, *, transitions: int = 1, gain: float = 0.5) -> dict:
    """Is the neglected off-state loss below the electrical-fit error budgets?

    Worst case per transition (stored voltage up to ``v_max``, target 0 V): the voltage lost
    during ``toff_max_s`` for tau at its lower bound, propagated through the read map (``gain``
    is the contraction factor of one cycle, < 1: errors accumulate to at most err/(1-gain)).
    Returns the per-transition and accumulated bounds (LSB) and whether both are inside the
    budgets. No bound (None) -> not negligible."""
    if tau_lower_bound_s is None or not (tau_lower_bound_s > 0):
        return {"negligible": False, "reason": "no independent bound on tau_off",
                "per_transition_lsb": None, "accumulated_lsb": None}
    loss_v = v_max * (1.0 - math.exp(-toff_max_s / tau_lower_bound_s))
    per = loss_v / lsb
    acc = per / (1.0 - gain) if gain < 1.0 else per * transitions
    acc = min(acc, per * max(transitions, 1))
    ok = per <= NEGLIGIBLE_PER_TRANSITION_LSB and acc <= NEGLIGIBLE_ACCUMULATED_LSB
    return {"negligible": bool(ok), "per_transition_lsb": per, "accumulated_lsb": acc,
            "reason": "" if ok else "off-state loss bound %.2f LSB per transition / %.2f LSB "
                      "accumulated exceeds the %.1f / %.1f LSB budgets"
                      % (per, acc, NEGLIGIBLE_PER_TRANSITION_LSB, NEGLIGIBLE_ACCUMULATED_LSB)}


# ===================================================================== sweep and record
def plan_waits(waits_s: Sequence[float], repeats: int, *, seed: int, control_s: Optional[float] = None,
               control_every: int = 6) -> List[dict]:
    """Randomised, interleaved condition order. Each wait gets ``repeats`` repeats; a
    short-wait control is inserted every ``control_every`` conditions and at both ends."""
    if repeats < 1 or not waits_s or any(w < 0 for w in waits_s):
        raise OffStateError("needs at least one wait and one repeat")
    rng = np.random.default_rng(seed)
    items = [{"wait_s": float(w), "repeat": r, "control": False}
             for w in waits_s for r in range(repeats)]
    order = rng.permutation(len(items))
    items = [items[i] for i in order]
    ctl = min(waits_s) if control_s is None else control_s
    plan: List[dict] = [{"wait_s": float(ctl), "repeat": -1, "control": True}]
    for i, item in enumerate(items, start=1):
        plan.append(item)
        if i % control_every == 0:
            plan.append({"wait_s": float(ctl), "repeat": -1, "control": True})
    plan.append({"wait_s": float(ctl), "repeat": -1, "control": True})
    for k, item in enumerate(plan):
        item["order"] = k
    return plan


@dataclass
class OffStateRecord:
    """Everything kept for one channel: raw evidence, the fit and the three statuses."""

    ref: Tuple[int, ...]
    conditions: List[OffCondition] = field(default_factory=list)
    plan: List[dict] = field(default_factory=list)
    seed: int = 0
    settings: dict = field(default_factory=dict)
    read_map: dict = field(default_factory=dict)
    fit: Optional[OffStateFit] = None
    acquisition_status: str = ACQ_NOT_MEASURED
    application_status: str = APPLY_NOT_APPLIED
    applied_revision: str = ""
    measured_at: str = ""
    firmware: str = ""
    failures: List[dict] = field(default_factory=list)       # failed / cancelled conditions

    @property
    def qualification_status(self) -> str:
        if self.fit and self.fit.status in (QUAL_QUALIFIED, QUAL_BOUNDED) and not self.acquisition_complete:
            return QUAL_NOT_IDENTIFIED
        return self.fit.status if self.fit else QUAL_NOT_EVALUATED

    @property
    def acquisition_complete(self) -> bool:
        if self.acquisition_status != ACQ_ACQUIRED or self.failures or not self.conditions:
            return False
        return (not self.plan or
                (len(self.conditions) == len(self.plan) and
                 {c.order for c in self.conditions} == {p["order"] for p in self.plan}))

    def acquisition_problem(self) -> str:
        reason = "acquisition %s: %d/%d conditions recorded" % (
            self.acquisition_status, len(self.conditions), len(self.plan))
        if self.failures:
            reason += "; " + self.failures[-1].get("reason", "measurement condition failed")
        return reason

    def model(self) -> Optional[OffStateModel]:
        return self.fit.model() if self.fit and self.acquisition_complete else None

    array_labels: dict = field(default_factory=lambda: {"1": None, "2": None})

    def runtime(self) -> dict:
        """Compact companion data: runtime parameters, scope, revisions and statuses only."""
        model = self.model()
        out = {"acquisition_status": self.acquisition_status,
               "qualification_status": self.qualification_status,
               "application_status": self.application_status,
               "kind": model.kind if model else None,
               "tau_off_s": model.tau_off_s if model else None,
               "tau_lower_bound_s": model.tau_lower_bound_s if model else None,
               "target_v": model.target_v if model else None,
               "revision": model.revision if model else None,
               "scope": model.scope if model else None,
               "toff_range_s": list(model.toff_range_s) if model else None,
               "v_range": list(model.v_range) if model else None,
               "measured_at": self.measured_at or None}
        return _clean(out)

    def to_json(self) -> dict:
        if self.fit and self.fit.comparison:
            arrays.stamp(self.fit.comparison, self.array_labels, arrays.connector_for_adc(self.ref[0]))
        return arrays.stamp(_clean({"format": SCHEMA, "ref": list(self.ref), "seed": self.seed,
                       "settings": self.settings, "read_map": self.read_map, "plan": self.plan,
                       "conditions": [c.to_json() for c in self.conditions],
                       "failures": self.failures,
                       "fit": self.fit.to_json() if self.fit else None,
                       "acquisition_status": self.acquisition_status,
                       "qualification_status": self.qualification_status,
                       "application_status": self.application_status,
                       "applied_revision": self.applied_revision,
                       "measured_at": self.measured_at, "firmware": self.firmware}), self.array_labels)

    @classmethod
    def from_json(cls, data: dict) -> "OffStateRecord":
        arrays.reject_obsolete_tree(data, error=OffStateError)
        arrays.check_format(data, SCHEMA, error=OffStateError)
        arrays.labels(data.get("array_labels"))
        rec = cls(tuple(int(x) for x in data["ref"]),
                  [OffCondition.from_json(c) for c in data.get("conditions", [])],
                  data.get("plan", []), int(data.get("seed", 0)), data.get("settings", {}),
                  data.get("read_map", {}),
                  OffStateFit.from_json(data["fit"]) if data.get("fit") else None,
                  data.get("acquisition_status", ACQ_NOT_MEASURED),
                  data.get("application_status", APPLY_NOT_APPLIED),
                  data.get("applied_revision", ""), data.get("measured_at", ""),
                  data.get("firmware", ""), data.get("failures", []))
        rec.array_labels = arrays.labels(data["array_labels"])
        if rec.fit and rec.fit.status in (QUAL_QUALIFIED, QUAL_BOUNDED) and not rec.acquisition_complete:
            # Older files could label a failed partial acquisition as qualified.
            # Preserve the original file; refuse its candidate when loading it.
            rec.fit = _fail(QUAL_NOT_IDENTIFIED, rec.acquisition_problem(),
                            n_used=len(rec.conditions))
        return rec


def read_map_json(model: fm.RouteModel) -> dict:
    return _clean({"v_d": model.v_d, "r_bias": model.r_bias, "c_total": model.c_total,
                   "c0": model.c0, "c1": model.c1, "qv": model.qv,
                   "d_min": model.d_min, "d_max": model.d_max, "signature": model.signature})


def manifest_entry(record: OffStateRecord, evidence=None) -> dict:
    """Full-file summary; raw packets remain in the separately hashed evidence."""
    body = record.to_json()
    for condition in body["conditions"]:
        condition.pop("raw_packet_b64", None)
    body.update(runtime=record.runtime(), evidence=evidence,
                qualification_status=record.qualification_status,
                scope=record.settings.get("scope"))
    return body


def record_from_manifest(entry: dict) -> OffStateRecord:
    """Restore measured results for review/explicit application, never auto-apply."""
    arrays.check_format(entry, SCHEMA, error=OffStateError)
    body = {**entry, "format": SCHEMA,
            "measured_at": entry.get("measured_at") or entry.get("runtime", {}).get("measured_at", "")}
    record = OffStateRecord.from_json(body)
    record.application_status = APPLY_NOT_APPLIED
    record.applied_revision = ""
    return record


# ===================================================================== applied set (session)
@dataclass(frozen=True)
class AppliedOffState:
    """The per-channel off-state models a force session applies (explicitly, all or nothing).

    It stands where a fixed-lambda leakage correction stands (``_applied_leakage``): the two are
    never active together, so the same leakage is never subtracted twice."""

    models: Dict[Tuple[int, ...], OffStateModel]
    status: str = "identified"

    def leakage_models(self) -> Dict[Tuple[int, ...], fm.LeakageModel]:
        return {ref: m.leakage_model() for ref, m in self.models.items()}

    @property
    def revision(self) -> str:
        text = json.dumps({"%d:%d" % tuple(r): m.revision for r, m in sorted(self.models.items())},
                          sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    def to_json(self) -> dict:
        return _clean({"kind": "tau_off_set", "status": "applied", "revision": self.revision,
                       "channels": {"%d:%d" % tuple(r): {**m.leakage_model().to_json(), "model": m.to_json()}
                                    for r, m in self.models.items()}})


def applied_from_json(data: dict) -> Dict[Tuple[int, ...], fm.LeakageModel]:
    """Per-channel LeakageModels of a saved ``AppliedOffState.to_json()`` (evidence replay)."""
    return {tuple(int(x) for x in key.split(":")):
            fm.LeakageModel.from_json({k: v for k, v in item.items() if k != "model"})
            for key, item in data["channels"].items()}
