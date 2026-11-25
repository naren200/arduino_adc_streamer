"""Joint fit of C_pz and C_d(V) of the TestBoard_7953 v2 voltage model across timing conditions.

C_d is voltage dependent (model revision 2): C_d(V) = C_d0 * (1 + k * (V_ref - V_t)). By default
C_pz, C_d0 and the slope k are fitted; switching the voltage dependence off (or fixing k) gives
the constant-C_d model. :func:`fit_shared_cd` tests whether C_d0 and k are shared by the
channels of one ADC (one C_pz per channel), against the individual fits.

Objective (fixed, declared): the ordinary RMS of one-step prediction errors over the declared
transient windows,

    e[k,i] = V[k,i+1] - predict(V[k,i], T_l[k,i], T_m[k,i], V_inf[k]);  RMS = sqrt(sum e^2 / N)

with actual sensor samples as predecessors (never Vmid), each record's own measured V_inf and
per-transition times. R_l and R_m are fixed. C_pz and C_d are fitted in log space by a
deterministic NumPy Levenberg-Marquardt with an analytic Jacobian from several fixed starts
(no optional SciPy dependency); either capacitance can instead be fixed (entered/loaded), and
with both fixed the model is only evaluated. The predictor is the engine's
(``pzt_force_engine.boards.testboard_7953.v2.forward``); nothing else is added to the model.

Identifiability is judged on the complete model: the Jacobian with respect to both capacitances
over every transition (its conditioning), the covariance and bootstrap uncertainty, and the
sensitivity of the predictions. Variation in T_m or in T_l (or both) can separate C_pz from C_d;
neither is required on its own. Records with an invalid Vmid measurement never yield ACCEPTED.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from pzt_force_engine.boards.testboard_7953.v2.forward import (DEFAULT_V_CD_REF_V, ElectricalParams, ModelError,
                                                               decay_factor, predict_next, predict_recursive,
                                                               sensitivity_report)

FIT = "fit"
ENTERED = "entered"
LOADED = "loaded"
ORIGINS = (FIT, ENTERED, LOADED)

ACCEPTED = "ACCEPTED"
VMID_INVALID = "VMID_INVALID"
# Flags of a record that must never contribute to an ACCEPTED calibration (v2_test).
REJECT_RECORD_FLAGS = ("VMID_UNSTABLE", "VMID_RESET_OFFSET")
UNDERDETERMINED = "UNDERDETERMINED"
MODEL_MISFIT = "MODEL_MISFIT"
FIXED_ONLY = "FIXED_PARAMETERS"
NO_DATA = "NO_DATA"
AT_BOUND = "AT_BOUND"
STARTS_FAILED = "STARTS_FAILED"


@dataclass
class FitInput:
    """Transitions of one condition/repeat record (only linked transitions inside the window)."""

    key: str                      # record identity (condition + repeat)
    condition: str                # condition ident (for per-condition RMS)
    v_t: np.ndarray
    v_next: np.ndarray
    t_l: np.ndarray
    t_m: np.ndarray
    v_inf: float
    v_inf_se: float = 0.0
    noise_v: float = float("nan")   # tail SD (V)
    lsb_v: float = 2.5 / 4096
    repeat: int = 0
    spi_hz: float = 0.0
    lag_m_us: float = 0.0
    lag_l_us: float = 0.0
    flags: Tuple[str, ...] = ()

    @property
    def n(self) -> int:
        return int(len(self.v_t))


def inputs_from_transient(transient) -> Optional[FitInput]:
    """FitInput of one analysed V2Transient (fit-window transitions only)."""
    a = transient.analysis
    if a is None:
        return None
    sv = a.sensor_v
    mask = a.fit_mask
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        return None
    cond = transient.condition
    return FitInput("%s_r%d_a%d" % (cond.ident, transient.repeat + 1, transient.attempt), cond.ident,
                    sv[idx], sv[idx + 1], a.t_l[idx], a.t_m[idx], a.v_inf,
                    a.vinf.se_v if math.isfinite(a.vinf.se_v) else 0.0,
                    a.vinf.sd_v, a.lsb_v, transient.repeat, cond.actual_spi_hz, cond.lag_m_us, cond.lag_l_us,
                    tuple(a.flags))


@dataclass
class FitConfig:
    r_m_ohm: float
    r_l_ohm: float = 10e9
    c_pz_mode: str = FIT
    c_pz_value_f: Optional[float] = None
    c_d_mode: str = FIT
    c_d_value_f: Optional[float] = None
    c_pz_bounds_f: Tuple[float, float] = (0.5e-12, 20e-9)
    c_d_bounds_f: Tuple[float, float] = (0.05e-12, 5e-9)
    # C_d(V) = C_d0 (1 + k (V_ref - V)). With cd_voltage_dependent False, k = 0 (constant C_d).
    # k_cd_per_v None: k is fitted together with C_d0 when C_d is fitted; otherwise it is fixed to the
    # given value (an entered/loaded C_d brings its own k through k_cd_per_v).
    cd_voltage_dependent: bool = True
    k_cd_per_v: Optional[float] = None
    v_cd_ref_v: float = DEFAULT_V_CD_REF_V
    k_cd_bounds_per_v: Tuple[float, float] = (-5.0, 5.0)
    max_k_se_per_v: float = 0.25        # standard error of a fitted k above this -> UNDERDETERMINED
    starts_c_pz_pf: Tuple[float, ...] = (10.0, 50.0, 150.0, 500.0)
    starts_c_d_pf: Tuple[float, ...] = (3.0, 15.0, 60.0)
    max_iter: int = 200
    tol: float = 1e-12
    n_boot: int = 40
    seed: int = 7953
    misfit_factor: float = 1.5          # RMS above this times the noise expectation -> MODEL_MISFIT
    trend_r_limit: float = 0.3          # |corr(residual, V_t - V_inf)| above this -> MODEL_MISFIT
    max_rel_se: float = 0.25            # either capacitance less certain -> UNDERDETERMINED
    max_condition_number: float = 1e8   # of the column-normalised Jacobian (both capacitances)
    init_min_dev_lsb: float = 5.0       # initializer: only samples this far from V_inf (log ratios near the
                                        # baseline are noise dominated)
    rl_sensitivity_factors: Tuple[float, ...] = (0.1, 10.0)

    def thresholds(self) -> dict:
        return {"misfit_factor": self.misfit_factor, "trend_r_limit": self.trend_r_limit,
                "max_rel_se": self.max_rel_se, "max_condition_number": self.max_condition_number,
                "init_min_dev_lsb": self.init_min_dev_lsb}


@dataclass
class StartReport:
    c_pz_pf: float
    c_d_pf: float
    converged: bool
    at_bound: bool
    rms_v: float
    iterations: int
    note: str = ""


@dataclass
class ConditionStats:
    condition: str
    n: int
    rms_v: float
    rms_lsb: float
    spi_hz: float
    lag_m_us: float
    lag_l_us: float
    t_m_mean_s: float
    t_l_mean_s: float
    a_measured: float               # least-squares decay ratio of the data (initializer estimate)
    a_model: float                  # the same least-squares ratio of the model predictions


@dataclass
class FitResult:
    params: Optional[ElectricalParams]
    c_pz_origin: str
    c_d_origin: str
    status: List[str]
    rms_v: float
    rms_lsb: float
    n_transitions: int
    equal_condition_rms_v: float
    per_condition: List[ConditionStats]
    starts: List[StartReport] = field(default_factory=list)
    log_se: Dict[str, float] = field(default_factory=dict)
    correlation: float = float("nan")
    condition_number: float = float("nan")
    bootstrap: Dict[str, float] = field(default_factory=dict)
    rl_sensitivity: Dict[str, Dict[str, float]] = field(default_factory=dict)
    bound_sensitivity: Dict[str, float] = field(default_factory=dict)
    holdout: Dict[str, float] = field(default_factory=dict)
    initializer: Dict[str, float] = field(default_factory=dict)
    contrast: float = float("nan")              # T_m span / connected tau (diagnostic only)
    contrast_t_l: float = float("nan")          # T_l span / leakage tau (diagnostic only)
    identifiability: Dict[str, object] = field(default_factory=dict)
    trend_r: float = float("nan")
    noise_expected_v: float = float("nan")
    residual_lag1: float = float("nan")
    sensitivity: Dict[str, float] = field(default_factory=dict)
    thresholds: Dict[str, float] = field(default_factory=dict)
    solver: Dict[str, object] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    k_cd_origin: str = ""                       # "fit", "entered", "loaded" or "off" (constant C_d)

    @property
    def accepted(self) -> bool:
        return self.status == [ACCEPTED]

    def summary(self) -> str:
        if self.params is None:
            return "no fit: " + ", ".join(self.status)
        p = self.params
        unc = self.bootstrap
        return ("C_pz %.2f pF (%s)  C_d0 %.2f pF (%s) at %.3g V  k %.3f /V (%s)  C_tot %.2f pF  gamma %.4f  "
                "R_eff %.4g ohm  RMS %.3f mV (%.2f LSB, %d transitions)  status %s%s" % (
                    p.c_pz_f * 1e12, self.c_pz_origin, p.c_d_f * 1e12, self.c_d_origin, p.v_cd_ref_v,
                    p.k_cd_per_v, self.k_cd_origin or "off", p.c_tot_f * 1e12,
                    p.gamma, p.r_eff_ohm, self.rms_v * 1e3, self.rms_lsb, self.n_transitions,
                    "+".join(self.status),
                    ("  (bootstrap SD %.1f%% / %.1f%%)" % (100 * unc.get("c_pz_rel_sd", float("nan")),
                                                           100 * unc.get("c_d_rel_sd", float("nan"))))
                    if unc else ""))

    def as_dict(self) -> dict:
        p = self.params
        return {
            "params": p.as_dict() if p else None, "c_pz_origin": self.c_pz_origin, "c_d_origin": self.c_d_origin,
            "k_cd_origin": self.k_cd_origin,
            "status": list(self.status), "rms_v": self.rms_v, "rms_lsb": self.rms_lsb,
            "n_transitions": self.n_transitions, "equal_condition_rms_v": self.equal_condition_rms_v,
            "per_condition": [vars(c) for c in self.per_condition], "starts": [vars(s) for s in self.starts],
            "log_se": self.log_se, "correlation": self.correlation, "condition_number": self.condition_number,
            "bootstrap": self.bootstrap, "rl_sensitivity": self.rl_sensitivity,
            "bound_sensitivity": self.bound_sensitivity, "holdout": self.holdout, "initializer": self.initializer,
            "contrast": self.contrast, "contrast_t_l": self.contrast_t_l, "identifiability": self.identifiability,
            "trend_r": self.trend_r, "noise_expected_v": self.noise_expected_v,
            "residual_lag1": self.residual_lag1, "sensitivity": self.sensitivity, "thresholds": self.thresholds,
            "solver": self.solver, "notes": list(self.notes)}


# --------------------------------------------------------------------------------- core

class _Problem:
    """Stacked transitions of all inputs."""

    def __init__(self, inputs: Sequence[FitInput]):
        self.inputs = [i for i in inputs if i.n > 0]
        self.v_t = np.concatenate([i.v_t for i in self.inputs]) if self.inputs else np.zeros(0)
        self.v_next = np.concatenate([i.v_next for i in self.inputs]) if self.inputs else np.zeros(0)
        self.t_l = np.concatenate([i.t_l for i in self.inputs]) if self.inputs else np.zeros(0)
        self.t_m = np.concatenate([i.t_m for i in self.inputs]) if self.inputs else np.zeros(0)
        self.v_inf = np.concatenate([np.full(i.n, i.v_inf) for i in self.inputs]) if self.inputs else np.zeros(0)
        self.group = np.concatenate([np.full(i.n, k) for k, i in enumerate(self.inputs)]) if self.inputs else \
            np.zeros(0, int)

    @property
    def n(self) -> int:
        return int(len(self.v_t))


def _params(theta: Dict[str, float], cfg: FitConfig, r_l: Optional[float] = None) -> ElectricalParams:
    # Fixed (entered/loaded) values are used verbatim, not through log/exp.
    c_pz = cfg.c_pz_value_f if cfg.c_pz_mode != FIT else math.exp(theta["c_pz"])
    c_d = cfg.c_d_value_f if cfg.c_d_mode != FIT else math.exp(theta["c_d"])
    return ElectricalParams(c_pz, c_d, cfg.r_m_ohm, cfg.r_l_ohm if r_l is None else r_l,
                            float(theta.get("k", 0.0)), cfg.v_cd_ref_v)


def residuals(problem: _Problem, params: ElectricalParams, v_inf: Optional[np.ndarray] = None) -> np.ndarray:
    vi = problem.v_inf if v_inf is None else v_inf
    return problem.v_next - predict_next(params, problem.v_t, problem.t_l, problem.t_m, vi)


def _jacobian(problem: _Problem, params: ElectricalParams, free: Sequence[str],
              v_inf: Optional[np.ndarray] = None) -> np.ndarray:
    """d(prediction)/d(log C_pz), d(prediction)/d(log C_d0) and d(prediction)/dk of the free
    parameters (analytic; C_d evaluated at each V_t)."""
    vi = problem.v_inf if v_inf is None else v_inf
    a = np.asarray(decay_factor(params, problem.t_l, problem.t_m, problem.v_t), float)
    cp = params.c_pz_f
    cd = np.asarray(params.c_d_at(problem.v_t), float)
    ct = cp + cd
    x_l = problem.t_l / (params.r_l_ohm * cp)
    x_m = problem.t_m / (params.r_eff_ohm * ct)
    common = (problem.v_t - vi) * a
    cols = []
    for name in free:
        if name == "c_pz":
            dlog = cd / ct + x_l + x_m * cp / ct
        elif name == "c_d":
            dlog = -cd / ct + x_m * cd / ct
        else:   # k: dC_tot/dk = C_d0 (V_ref - V_t); d log a / dC_tot = (x_m - 1) / C_tot
            dlog = params.c_d_f * (params.v_cd_ref_v - problem.v_t) * (x_m - 1.0) / ct
        cols.append(common * dlog)
    return np.column_stack(cols) if cols else np.zeros((problem.n, 0))


def _projected_step(H: np.ndarray, g: np.ndarray, damping: np.ndarray, x: np.ndarray, lo: np.ndarray,
                    hi: np.ndarray) -> np.ndarray:
    """Damped Gauss-Newton step with parameters that sit on a bound and push outward held there
    (active set), so a pinned parameter does not stall the others."""
    step = np.linalg.solve(H + damping, g)
    pinned = ((x >= hi - 1e-12) & (step > 0)) | ((x <= lo + 1e-12) & (step < 0))
    if pinned.any() and not pinned.all():
        keep = ~pinned
        step = np.zeros_like(step)
        step[keep] = np.linalg.solve((H + damping)[np.ix_(keep, keep)], g[keep])
    elif pinned.all():
        step = np.zeros_like(step)
    return step


def _lm(problem: _Problem, cfg: FitConfig, theta0: Dict[str, float], free: Sequence[str],
        bounds: Dict[str, Tuple[float, float]], r_l: Optional[float] = None,
        v_inf: Optional[np.ndarray] = None):
    """Levenberg-Marquardt on the free log-capacitances; returns (theta, cost, converged, at_bound, iters)."""
    theta = dict(theta0)
    for name in free:
        lo, hi = bounds[name]
        theta[name] = min(max(theta[name], lo), hi)

    def cost_of(th):
        try:
            r = residuals(problem, _params(th, cfg, r_l), v_inf)
        except ModelError:
            return float("inf"), None
        if not np.all(np.isfinite(r)):
            return float("inf"), None
        return float(r @ r), r

    cost, r = cost_of(theta)
    lam = 1e-3
    converged = False
    iters = 0
    for iters in range(1, cfg.max_iter + 1):
        if r is None or not math.isfinite(cost):
            break
        J = _jacobian(problem, _params(theta, cfg, r_l), free, v_inf)
        H = J.T @ J
        g = J.T @ r
        diag = np.diag(H).copy()
        diag[diag <= 0] = 1e-30
        improved = False
        for _ in range(30):
            try:
                x_now = np.array([theta[name] for name in free])
                step = _projected_step(H, g, lam * np.diag(diag), x_now,
                                       np.array([bounds[name][0] for name in free]),
                                       np.array([bounds[name][1] for name in free]))
            except np.linalg.LinAlgError:
                lam *= 10
                continue
            trial = dict(theta)
            theta_before = theta
            for name, s in zip(free, step):
                lo, hi = bounds[name]
                trial[name] = min(max(theta[name] + float(s), lo), hi)
            new_cost, new_r = cost_of(trial)
            if new_cost <= cost:
                change = cost - new_cost
                theta, r = trial, new_r
                lam = max(lam / 3.0, 1e-12)
                improved = True
                applied = max((abs(trial[name] - theta_before[name]) for name in free), default=0.0)
                if change <= cfg.tol * max(cost, 1e-30) or applied < 1e-10:
                    converged = True
                cost = new_cost
                break
            lam *= 4.0
        if not improved:
            converged = True          # no descent direction left: a (local) minimum
        if converged:
            break
    at_bound = any(abs(theta[name] - b) < 1e-6 for name in free for b in bounds[name])
    return theta, cost, converged, at_bound, iters


def _decay_estimates(problem: _Problem, cfg: FitConfig) -> List[Tuple[int, float, float, float]]:
    """(input index, a_k, mean T_m, mean T_l): through-origin LS of (V_next - V_inf) on (V_t - V_inf),
    using only samples far from the baseline."""
    out = []
    for k, inp in enumerate(problem.inputs):
        x = inp.v_t - inp.v_inf
        y = inp.v_next - inp.v_inf
        keep = np.abs(x) >= cfg.init_min_dev_lsb * inp.lsb_v
        if keep.sum() < 2:
            continue
        a = float(np.sum(x[keep] * y[keep]) / np.sum(x[keep] ** 2))
        if 0 < a < 1:
            out.append((k, a, float(np.mean(inp.t_m[keep])), float(np.mean(inp.t_l[keep]))))
    return out


def initializer(problem: _Problem, cfg: FitConfig) -> Dict[str, float]:
    """log(a_k) = log(gamma) - T_l/(R_l C_pz) - T_m/(R_eff C_tot). With T_m varied (leakage
    negligible) the slope against T_m gives C_tot and the intercept gamma; with only T_l varied the
    slope against T_l gives C_pz and the intercept, at the common T_m, C_d. Initialization and
    diagnosis only (the multi-start solver does not depend on it)."""
    est = _decay_estimates(problem, cfg)
    out: Dict[str, float] = {"n_conditions": float(len(est))}
    if len(est) < 2:
        return out
    tm = np.array([e[2] for e in est])
    tl = np.array([e[3] for e in est])
    la = np.log([e[1] for e in est])
    r_eff = cfg.r_l_ohm * cfg.r_m_ohm / (cfg.r_l_ohm + cfg.r_m_ohm)
    if np.ptp(tm) > 0.02 * np.mean(tm):
        slope, intercept = np.polyfit(tm, la, 1)
        if slope >= 0:
            return out
        c_tot = -1.0 / (slope * r_eff)
        gamma = min(max(math.exp(intercept), 0.01), 0.99)
        out.update({"c_tot_f": c_tot, "gamma": gamma, "c_pz_f": gamma * c_tot, "c_d_f": (1 - gamma) * c_tot,
                    "slope_per_s": float(slope), "intercept": float(intercept), "axis": "t_m"})
        return out
    out["note_single_tm"] = 1.0
    if np.ptp(tl) <= 0.02 * max(np.mean(tl), 1e-12):
        return out
    slope, intercept = np.polyfit(tl, la, 1)
    if slope >= 0:
        return out
    c_pz = -1.0 / (slope * cfg.r_l_ohm)
    t_m = float(np.mean(tm))
    grid = np.logspace(math.log10(cfg.c_d_bounds_f[0]), math.log10(cfg.c_d_bounds_f[1]), 400)
    model = np.log(c_pz / (c_pz + grid)) - t_m / (r_eff * (c_pz + grid))
    c_d = float(grid[int(np.argmin(np.abs(model - intercept)))])
    out.update({"c_tot_f": c_pz + c_d, "gamma": c_pz / (c_pz + c_d), "c_pz_f": c_pz, "c_d_f": c_d,
                "slope_per_s": float(slope), "intercept": float(intercept), "axis": "t_l"})
    return out


def _free_and_fixed(cfg: FitConfig):
    free, theta = [], {}
    for name, mode, value in (("c_pz", cfg.c_pz_mode, cfg.c_pz_value_f), ("c_d", cfg.c_d_mode, cfg.c_d_value_f)):
        if mode not in ORIGINS:
            raise ModelError("capacitance mode must be one of %s" % (ORIGINS,))
        if mode == FIT:
            free.append(name)
        else:
            if value is None or not (value > 0) or not math.isfinite(value):
                raise ModelError("%s is %s but has no positive value" % (name, mode))
            theta[name] = math.log(value)
    if not cfg.cd_voltage_dependent:
        theta["k"] = 0.0
    elif cfg.k_cd_per_v is not None:
        if not math.isfinite(cfg.k_cd_per_v):
            raise ModelError("k_cd must be finite")
        theta["k"] = float(cfg.k_cd_per_v)
    elif cfg.c_d_mode == FIT:
        free.append("k")
    else:
        theta["k"] = 0.0
    return free, theta


def k_origin(cfg: FitConfig) -> str:
    """Where the C_d slope k of a fit comes from."""
    if not cfg.cd_voltage_dependent:
        return "off"
    if cfg.k_cd_per_v is None:
        return FIT if cfg.c_d_mode == FIT else "off"
    return cfg.c_d_mode if cfg.c_d_mode != FIT else ENTERED


def _bounds(cfg: FitConfig, widen: float = 1.0) -> Dict[str, Tuple[float, float]]:
    return {"c_pz": (math.log(cfg.c_pz_bounds_f[0] / widen), math.log(cfg.c_pz_bounds_f[1] * widen)),
            "c_d": (math.log(cfg.c_d_bounds_f[0] / widen), math.log(cfg.c_d_bounds_f[1] * widen)),
            "k": (cfg.k_cd_bounds_per_v[0] * widen, cfg.k_cd_bounds_per_v[1] * widen)}


def _solve(problem: _Problem, cfg: FitConfig, free, fixed, starts, bounds, r_l=None, v_inf=None):
    reports, best = [], None
    for start in starts:
        c_pz_pf, c_d_pf = start[0], start[1]
        theta0 = dict(fixed)
        theta0.setdefault("c_pz", math.log(c_pz_pf * 1e-12))
        theta0.setdefault("c_d", math.log(c_d_pf * 1e-12))
        theta0.setdefault("k", float(start[2]) if len(start) > 2 else 0.0)
        theta, cost, converged, at_bound, iters = _lm(problem, cfg, theta0, free, bounds, r_l, v_inf)
        rms = math.sqrt(cost / problem.n) if math.isfinite(cost) and problem.n else float("nan")
        reports.append(StartReport(c_pz_pf, c_d_pf, converged, at_bound, rms, iters))
        if converged and math.isfinite(cost) and (best is None or cost < best[1]):
            best = (theta, cost, at_bound)
    return best, reports


def evaluate(inputs: Sequence[FitInput], params: ElectricalParams) -> Dict[str, object]:
    """Predictions, residuals and RMS of fixed parameters (no optimisation)."""
    problem = _Problem(inputs)
    if problem.n == 0:
        return {"rms_v": float("nan"), "n": 0}
    r = residuals(problem, params)
    lsb = np.mean([i.lsb_v for i in problem.inputs])
    rms = float(np.sqrt(np.mean(r ** 2)))
    return {"rms_v": rms, "rms_lsb": rms / lsb, "n": problem.n, "residuals": r}


def fit_channel(inputs: Sequence[FitInput], cfg: FitConfig) -> FitResult:
    problem = _Problem(inputs)
    free, fixed = _free_and_fixed(cfg)
    origins = (cfg.c_pz_mode, cfg.c_d_mode)
    thresholds = cfg.thresholds()
    thresholds["max_k_se_per_v"] = cfg.max_k_se_per_v
    if problem.n == 0:
        return FitResult(None, *origins, [NO_DATA], float("nan"), float("nan"), 0, float("nan"), [],
                         thresholds=thresholds, k_cd_origin=k_origin(cfg))
    bounds = _bounds(cfg)
    init = initializer(problem, cfg)
    starts = []
    if "c_pz_f" in init:
        starts.append((init["c_pz_f"] * 1e12, init["c_d_f"] * 1e12))
    starts += [(p, d) for p in cfg.starts_c_pz_pf for d in cfg.starts_c_d_pf]
    if not free:
        starts = starts[:1]
    status: List[str] = []
    notes: List[str] = []
    vmid_bad = sorted({i.key for i in problem.inputs if any(f in i.flags for f in REJECT_RECORD_FLAGS)})
    if vmid_bad:
        notes.append("records with an invalid Vmid measurement (%s); the result cannot be ACCEPTED"
                     % ", ".join(vmid_bad))
    best, reports = _solve(problem, cfg, free, fixed, starts, bounds)
    if best is None:
        return FitResult(None, *origins, [STARTS_FAILED], float("nan"), float("nan"), problem.n, float("nan"), [],
                         starts=reports, initializer=init, thresholds=thresholds, k_cd_origin=k_origin(cfg))
    theta, cost, at_bound = best
    params = _params(theta, cfg)
    r = residuals(problem, params)
    lsb = float(np.mean([i.lsb_v for i in problem.inputs]))
    rms = float(np.sqrt(np.mean(r ** 2)))
    result = FitResult(params, *origins, status, rms, rms / lsb, problem.n, float("nan"), [], starts=reports,
                       initializer=init, thresholds=thresholds, notes=notes, k_cd_origin=k_origin(cfg),
                       solver={"method": "Levenberg-Marquardt, log capacitances and linear k, analytic Jacobian",
                               "dependency": "numpy", "max_iter": cfg.max_iter, "tol": cfg.tol,
                               "bounds_f": {"c_pz": list(cfg.c_pz_bounds_f), "c_d": list(cfg.c_d_bounds_f)},
                               "k_bounds_per_v": list(cfg.k_cd_bounds_per_v),
                               "n_starts": len(reports),
                               "failed_starts": sum(1 for s in reports if not s.converged),
                               "bound_starts": sum(1 for s in reports if s.at_bound)})
    _per_condition(problem, params, r, result, cfg)
    result.sensitivity = sensitivity_report(params, problem.t_l, problem.t_m, problem.v_t)
    if result.sensitivity.get("underflow_count"):
        notes.append("%d transitions underflow to a = 0 (no parameter sensitivity)"
                     % result.sensitivity["underflow_count"])

    # Identifiability: Jacobian rank/conditioning, covariance and correlation.
    if free:
        J = _jacobian(problem, params, free)
        norms = np.linalg.norm(J, axis=0)
        norms[norms == 0] = 1.0
        sv = np.linalg.svd(J / norms, compute_uv=False)
        result.condition_number = float(sv[0] / sv[-1]) if sv[-1] > 0 else float("inf")
        dof = max(problem.n - len(free), 1)
        s2 = cost / dof
        try:
            cov = np.linalg.inv(J.T @ J) * s2
            se = np.sqrt(np.maximum(np.diag(cov), 0))
            # log_se: relative SE of the capacitances; for k the absolute SE (1/V).
            result.log_se = {name: float(v) for name, v in zip(free, se)}
            if "c_pz" in free and "c_d" in free:
                i, j = free.index("c_pz"), free.index("c_d")
                if se[i] > 0 and se[j] > 0:
                    result.correlation = float(cov[i, j] / (se[i] * se[j]))
        except np.linalg.LinAlgError:
            result.log_se = {name: float("inf") for name in free}
    result.contrast = float(np.ptp(problem.t_m) / params.tau_connected_s) if problem.n else 0.0
    result.contrast_t_l = float(np.ptp(problem.t_l) / params.tau_leak_s) if problem.n else 0.0
    timings = {(round(float(np.mean(i.t_m)), 9), round(float(np.mean(i.t_l)), 9)) for i in problem.inputs}
    result.identifiability = {
        "basis": "complete model: Jacobian of both capacitances over all transitions (T_m and T_l), "
                 "covariance and bootstrap uncertainty",
        "n_timing_conditions": len(timings),
        "t_m_contrast": result.contrast, "t_l_contrast": result.contrast_t_l}
    if free:
        J = _jacobian(problem, params, free)
        # RMS prediction change for a 1 % change of each free capacitance (sensitivity).
        # RMS prediction change for a 1 % change of each free capacitance, or 0.01 /V of k.
        result.identifiability["rms_change_per_percent_v"] = {
            name: float(0.01 * np.linalg.norm(J[:, k]) / math.sqrt(problem.n)) for k, name in enumerate(free)}

    underdetermined = False
    if free:
        if not math.isfinite(result.condition_number) or result.condition_number > cfg.max_condition_number:
            underdetermined = True
            notes.append("Jacobian condition number %.3g" % result.condition_number)
        if any(not math.isfinite(v) or v > cfg.max_rel_se for name, v in result.log_se.items() if name != "k"):
            underdetermined = True
            notes.append("relative standard error above %.0f%%" % (100 * cfg.max_rel_se))
        k_se = result.log_se.get("k")
        if k_se is not None and (not math.isfinite(k_se) or k_se > cfg.max_k_se_per_v):
            underdetermined = True
            notes.append("standard error of the C_d slope k %.3g /V above %.3g /V" % (k_se, cfg.max_k_se_per_v))
    if at_bound:
        status.append(AT_BOUND)
        # Bound sensitivity: refit with bounds widened tenfold.
        wide, _ = _solve(problem, cfg, free, fixed, [_start_of(theta)], _bounds(cfg, 10.0))
        if wide is not None:
            result.bound_sensitivity = {"c_pz_change": math.exp(wide[0]["c_pz"] - theta["c_pz"]) - 1,
                                        "c_d_change": math.exp(wide[0]["c_d"] - theta["c_d"]) - 1,
                                        "k_change": wide[0]["k"] - theta["k"]}

    # Applied R_l sensitivity (R_l stays fixed in the result).
    for factor in cfg.rl_sensitivity_factors:
        if not free:
            break
        alt, _ = _solve(problem, cfg, free, fixed, [_start_of(theta)], bounds, r_l=cfg.r_l_ohm * factor)
        if alt is not None:
            result.rl_sensitivity["x%g" % factor] = {
                "c_pz_change": math.exp(alt[0]["c_pz"] - theta["c_pz"]) - 1,
                "c_d_change": math.exp(alt[0]["c_d"] - theta["c_d"]) - 1,
                "k_change": alt[0]["k"] - theta["k"]}

    if free:
        _bootstrap(problem, cfg, free, fixed, theta, bounds, result)
        for name in free:
            if result.bootstrap.get("%s_rel_sd" % name, 0.0) > cfg.max_rel_se:
                underdetermined = True
                notes.append("bootstrap spread of %s above %.0f%%" % (name, 100 * cfg.max_rel_se))
        _holdout(inputs, cfg, free, fixed, theta, bounds, result)

    # Model misfit: noise-relative RMS and residual trend against the deviation from V_inf.
    a = np.asarray(decay_factor(params, problem.t_l, problem.t_m, problem.v_t), float)
    # Per-sample noise: tail SD with the quantisation floor (LSB^2 / 12) added, so a noiseless
    # quantised trace is not called a misfit.
    noise = np.concatenate([np.full(i.n, math.sqrt((i.noise_v if math.isfinite(i.noise_v) else 0.0) ** 2
                                                   + i.lsb_v ** 2 / 12.0)) for i in problem.inputs])
    expected = float(np.sqrt(np.mean(noise ** 2 * (1 + a ** 2))))
    result.noise_expected_v = expected
    x = problem.v_t - problem.v_inf
    if problem.n > 30 and np.std(x) > 0 and np.std(r) > 0:
        result.trend_r = float(np.corrcoef(x, r)[0, 1])
    lag1 = []
    for k in range(len(problem.inputs)):
        rk = r[problem.group == k]
        if len(rk) > 3 and np.std(rk) > 0:
            lag1.append(np.corrcoef(rk[:-1], rk[1:])[0, 1])
    result.residual_lag1 = float(np.mean(lag1)) if lag1 else float("nan")
    misfit = rms > cfg.misfit_factor * expected or (math.isfinite(result.trend_r)
                                                    and abs(result.trend_r) > cfg.trend_r_limit)
    if misfit:
        notes.append("structured residuals: RMS %.3g V vs noise expectation %.3g V, trend r %.2f"
                     % (rms, expected, result.trend_r))
    if not free:
        status.insert(0, FIXED_ONLY)
    if underdetermined:
        status.append(UNDERDETERMINED)
    if misfit:
        status.append(MODEL_MISFIT)
    if vmid_bad:
        status.append(VMID_INVALID)
    if free and not underdetermined and not misfit and not vmid_bad and AT_BOUND not in status:
        status.insert(0, ACCEPTED)
    result.identifiability.update(underdetermined=underdetermined,
                                  condition_number=result.condition_number, log_se=dict(result.log_se))
    result.status = status
    return result


def _per_condition(problem: _Problem, params: ElectricalParams, r: np.ndarray, result: FitResult,
                   cfg: FitConfig) -> None:
    groups: Dict[str, List[int]] = {}
    for k, inp in enumerate(problem.inputs):
        groups.setdefault(inp.condition, []).append(k)
    estimates = {k: a for k, a, _tm, _te in _decay_estimates(problem, cfg)}
    # The model's counterpart of a_measured: the same through-origin ratio of its predictions.
    pred = problem.v_next - r
    model_ratio = {}
    for k, inp in enumerate(problem.inputs):
        sel = problem.group == k
        x = inp.v_t - inp.v_inf
        y = pred[sel] - inp.v_inf
        keep = np.abs(x) >= cfg.init_min_dev_lsb * inp.lsb_v
        if keep.sum() >= 2:
            model_ratio[k] = float(np.sum(x[keep] * y[keep]) / np.sum(x[keep] ** 2))
    rows = []
    for cond, members in groups.items():
        sel = np.isin(problem.group, members)
        rc = r[sel]
        inp = problem.inputs[members[0]]
        tm, tl = float(np.mean(problem.t_m[sel])), float(np.mean(problem.t_l[sel]))
        a_meas = [estimates[k] for k in members if k in estimates]
        a_mod = [model_ratio[k] for k in members if k in model_ratio]
        rms = float(np.sqrt(np.mean(rc ** 2))) if len(rc) else float("nan")
        rows.append(ConditionStats(cond, int(sel.sum()), rms, rms / inp.lsb_v, inp.spi_hz, inp.lag_m_us,
                                   inp.lag_l_us, tm, tl, float(np.mean(a_meas)) if a_meas else float("nan"),
                                   float(np.mean(a_mod)) if a_mod else float("nan")))
    result.per_condition = rows
    values = [c.rms_v for c in rows if math.isfinite(c.rms_v)]
    result.equal_condition_rms_v = float(np.mean(values)) if values else float("nan")


def _start_of(theta: Dict[str, float]) -> Tuple[float, float, float]:
    """A solver start (C_pz pF, C_d0 pF, k) at the given parameters."""
    return (math.exp(theta["c_pz"]) * 1e12, math.exp(theta["c_d"]) * 1e12, float(theta.get("k", 0.0)))


def _bootstrap(problem, cfg, free, fixed, theta, bounds, result) -> None:
    """Resample whole records (condition/repeat) with replacement and perturb each V_inf by its
    standard error (baseline-window uncertainty)."""
    rng = np.random.default_rng(cfg.seed)
    k = len(problem.inputs)
    if k < 2 or cfg.n_boot <= 0:
        return
    values = {name: [] for name in free}
    for _ in range(cfg.n_boot):
        pick = rng.integers(0, k, k)
        chosen = []
        for index in pick:
            inp = problem.inputs[index]
            shift = rng.normal(0.0, inp.v_inf_se) if inp.v_inf_se > 0 else 0.0
            chosen.append(replace(inp, v_inf=inp.v_inf + shift))
        sub = _Problem(chosen)
        best, _ = _solve(sub, cfg, free, fixed, [_start_of(theta)], bounds)
        if best is not None:
            for name in free:
                values[name].append(best[0][name])
    for name in free:
        arr = np.array(values[name])
        if name == "k":
            if len(arr) >= 3:
                result.bootstrap["k_sd_per_v"] = float(np.std(arr, ddof=1))
                result.bootstrap["k_p16_per_v"] = float(np.percentile(arr, 16))
                result.bootstrap["k_p84_per_v"] = float(np.percentile(arr, 84))
            continue
        if len(arr) >= 3:
            result.bootstrap["%s_rel_sd" % name] = float(np.std(np.exp(arr - theta[name]), ddof=1))
            result.bootstrap["%s_p16_f" % name] = float(np.exp(np.percentile(arr, 16)))
            result.bootstrap["%s_p84_f" % name] = float(np.exp(np.percentile(arr, 84)))
            result.bootstrap["n_%s" % name] = float(len(arr))
    result.bootstrap["n_boot"] = float(cfg.n_boot)


def _holdout(inputs, cfg, free, fixed, theta, bounds, result) -> None:
    """Hold out the last repeat of every condition that has at least two repeats."""
    by_cond: Dict[str, List[FitInput]] = {}
    for inp in inputs:
        if inp.n:
            by_cond.setdefault(inp.condition, []).append(inp)
    held = [max(group, key=lambda i: i.repeat) for group in by_cond.values() if len(group) >= 2]
    if not held:
        return
    held_keys = {i.key for i in held}
    train = _Problem([i for i in inputs if i.n and i.key not in held_keys])
    test = _Problem(held)
    if train.n == 0 or test.n == 0:
        return
    best, _ = _solve(train, cfg, free, fixed, [_start_of(theta)], bounds)
    if best is None:
        return
    p = _params(best[0], cfg)
    r = residuals(test, p)
    lsb = float(np.mean([i.lsb_v for i in held]))
    rms = float(np.sqrt(np.mean(r ** 2)))
    result.holdout = {"n_records": float(len(held)), "n_transitions": float(test.n), "rms_v": rms,
                      "rms_lsb": rms / lsb, "c_pz_f": p.c_pz_f, "c_d_f": p.c_d_f, "k_cd_per_v": p.k_cd_per_v}


# ------------------------------------------------------------------------- predictions

@dataclass
class TransientPrediction:
    """One-step and recursive predictions of one transient for plotting and export."""

    one_step_t: np.ndarray        # time of the predicted (next) sensor sample
    one_step_v: np.ndarray
    one_step_valid: np.ndarray    # linked transitions only
    residual_v: np.ndarray        # measured - one-step (NaN where not linked)
    recursive_t: np.ndarray
    recursive_v: np.ndarray       # seeded at the first sensor sample; stops where timing breaks
    rms_v: float                  # over the transient fit window
    rms_lsb: float
    n: int


def predict_transient(transient, params: ElectricalParams) -> TransientPrediction:
    a = transient.analysis
    sv, st = a.sensor_v, a.sensor_t
    n_tr = a.n_transitions
    one = np.full(n_tr, np.nan)
    linked = a.link_ok
    if n_tr:
        tl = np.where(a.timing_ok, a.t_l, 1e-9)
        tm = np.where(a.timing_ok, a.t_m, 1e-9)
        one = np.asarray(predict_next(params, sv[:-1], tl, tm, a.v_inf), float)
        one[~linked] = np.nan
    resid = sv[1:] - one if n_tr else np.zeros(0)
    # Recursive: seeded at the first sensor sample; it only needs the frame schedule, so it continues
    # through a bad sample value but stops at the first invalid timing.
    stop = int(np.argmin(a.timing_ok)) if n_tr and not np.all(a.timing_ok) else n_tr
    rec = predict_recursive(params, float(sv[0]), a.t_l[:stop], a.t_m[:stop], a.v_inf) if len(sv) else np.zeros(0)
    window = a.fit_mask & linked
    rw = resid[window]
    rms = float(np.sqrt(np.mean(rw ** 2))) if len(rw) else float("nan")
    return TransientPrediction(st[1:], one, linked, resid, st[:len(rec)], rec, rms, rms / a.lsb_v, int(len(rw)))


# ------------------------------------------------------------------------ C_d versus V

@dataclass
class CdPoints:
    """Per-transition C_d inverted from the measured one-step ratio, binned by V_t, for one condition."""

    condition: str
    v: np.ndarray            # bin median V_t
    c_d_f: np.ndarray        # bin median C_d
    c_d_sd_f: np.ndarray     # bin robust spread (1.4826 MAD / sqrt(n))
    n: np.ndarray


def invert_c_d(params: ElectricalParams, v_t, v_next, t_l, t_m, v_inf) -> np.ndarray:
    """C_d that makes the model reproduce each measured step exactly, with C_pz, R_l and R_m of
    ``params`` (k is not used: this is the per-step C_d the data asks for). Solves
    log(C_pz/C) - T_l/(R_l C_pz) - T_m/(R_eff C) = log(a_measured) for C = C_pz + C_d by bisection
    (monotone for T_m < R_eff C). NaN where no positive C_d reproduces the step."""
    v_t, v_next, t_l, t_m = (np.asarray(x, float) for x in (v_t, v_next, t_l, t_m))
    v_inf = np.broadcast_to(np.asarray(v_inf, float), v_t.shape)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = (v_next - v_inf) / (v_t - v_inf)
    cp, r_eff = params.c_pz_f, params.r_eff_ohm
    ok = np.isfinite(ratio) & (ratio > 0)
    target = np.where(ok, np.log(np.where(ok, ratio, 1.0)), 0.0) + t_l / (params.r_l_ohm * cp)

    def g(c):
        return np.log(cp / c) - t_m / (r_eff * c) - target

    lo = np.full(v_t.shape, cp * (1 + 1e-9))
    hi = np.full(v_t.shape, cp * 1e3)
    ok &= (g(lo) > 0) & (g(hi) < 0)
    for _ in range(80):
        mid = np.sqrt(lo * hi)
        positive = g(mid) > 0
        lo = np.where(positive, mid, lo)
        hi = np.where(positive, hi, mid)
    out = np.sqrt(lo * hi) - cp
    out[~ok] = np.nan
    return out


def cd_points(inputs: Sequence[FitInput], params: ElectricalParams, *, min_dev_lsb: float = 20.0,
              bin_v: float = 0.05) -> List[CdPoints]:
    """Binned C_d(V_t) of each condition from the fit-window transitions (only steps at least
    ``min_dev_lsb`` from V_inf: near the baseline the ratio is noise)."""
    groups: Dict[str, List[FitInput]] = {}
    for inp in inputs:
        if inp is not None and inp.n:
            groups.setdefault(inp.condition, []).append(inp)
    out = []
    for cond, members in groups.items():
        v_all, c_all = [], []
        for inp in members:
            keep = np.abs(inp.v_t - inp.v_inf) >= min_dev_lsb * inp.lsb_v
            if not keep.any():
                continue
            c = invert_c_d(params, inp.v_t[keep], inp.v_next[keep], inp.t_l[keep], inp.t_m[keep], inp.v_inf)
            v_all.append(inp.v_t[keep])
            c_all.append(c)
        if not v_all:
            continue
        v = np.concatenate(v_all)
        c = np.concatenate(c_all)
        good = np.isfinite(c)
        v, c = v[good], c[good]
        if not len(v):
            continue
        index = np.floor(v / bin_v).astype(int)
        vs, cs, sds, ns = [], [], [], []
        for b in np.unique(index):
            sel = index == b
            if sel.sum() < 3:
                continue
            cb = c[sel]
            med = float(np.median(cb))
            vs.append(float(np.median(v[sel])))
            cs.append(med)
            sds.append(float(1.4826 * np.median(np.abs(cb - med)) / math.sqrt(sel.sum())))
            ns.append(int(sel.sum()))
        if vs:
            out.append(CdPoints(cond, np.array(vs), np.array(cs), np.array(sds), np.array(ns)))
    return out


# ------------------------------------------------------------------- shared C_d per ADC

SHARED_CONSISTENT = "SHARED_CONSISTENT"
SHARED_REJECTED = "SHARED_REJECTED"


@dataclass
class SharedCdResult:
    """One C_d0 and slope k for all listed channels of one ADC, one C_pz per channel, against the
    individual fits of the same records."""

    adc: int
    routes: List[Tuple[int, int]]
    status: str
    c_d_f: float
    k_cd_per_v: float
    v_cd_ref_v: float
    c_pz_f: Dict[str, float]
    params: Dict[str, ElectricalParams]
    rms_lsb: Dict[str, float]                 # shared model, per route
    individual_rms_lsb: Dict[str, float]
    individual: Dict[str, Dict[str, float]]   # c_pz_f, c_d_f, k_cd_per_v, SEs of the individual fits
    se: Dict[str, float]                      # shared fit: log SE of C_d0, SE of k, log SE of each C_pz
    z: Dict[str, Dict[str, float]]            # individual vs shared, in combined standard errors
    f_statistic: float
    df: Tuple[int, int]
    n_transitions: int
    tolerance: Dict[str, float]
    notes: List[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = ["ADC %d shared C_d0 %.3f pF at %.3g V, k %.3f /V: %s" % (
            self.adc, self.c_d_f * 1e12, self.v_cd_ref_v, self.k_cd_per_v, self.status)]
        for key in sorted(self.rms_lsb):
            ind = self.individual.get(key, {})
            parts.append("A%s: C_pz %.2f pF, RMS %.3f LSB shared vs %.3f individual (individual C_d0 %.3f pF, "
                         "k %.3f /V)" % (key, self.c_pz_f[key] * 1e12, self.rms_lsb[key],
                                         self.individual_rms_lsb.get(key, float("nan")),
                                         ind.get("c_d_f", float("nan")) * 1e12, ind.get("k_cd_per_v", float("nan"))))
        return "\n".join(parts)

    def as_dict(self) -> dict:
        return {"adc": self.adc, "routes": [list(r) for r in self.routes], "status": self.status,
                "c_d_f": self.c_d_f, "k_cd_per_v": self.k_cd_per_v, "v_cd_ref_v": self.v_cd_ref_v,
                "c_pz_f": dict(self.c_pz_f), "params": {k: p.as_dict() for k, p in self.params.items()},
                "rms_lsb": dict(self.rms_lsb), "individual_rms_lsb": dict(self.individual_rms_lsb),
                "individual": {k: dict(v) for k, v in self.individual.items()}, "se": dict(self.se),
                "z": {k: dict(v) for k, v in self.z.items()}, "f_statistic": self.f_statistic,
                "df": list(self.df), "n_transitions": self.n_transitions, "tolerance": dict(self.tolerance),
                "notes": list(self.notes)}


def _lm_vector(fun, jac, x0: np.ndarray, lo: np.ndarray, hi: np.ndarray, max_iter: int = 200,
               tol: float = 1e-12):
    """Box-bounded Levenberg-Marquardt on a residual vector; returns (x, cost, converged)."""
    x = np.clip(np.asarray(x0, float), lo, hi)

    def cost_of(v):
        try:
            r = fun(v)
        except ModelError:
            return float("inf"), None
        if not np.all(np.isfinite(r)):
            return float("inf"), None
        return float(r @ r), r

    cost, r = cost_of(x)
    lam, converged = 1e-3, False
    for _ in range(max_iter):
        if r is None:
            break
        J = jac(x)
        H, g = J.T @ J, J.T @ r
        diag = np.diag(H).copy()
        diag[diag <= 0] = 1e-30
        improved = False
        for _ in range(30):
            try:
                step = _projected_step(H, g, lam * np.diag(diag), x, lo, hi)
            except np.linalg.LinAlgError:
                lam *= 10
                continue
            trial = np.clip(x + step, lo, hi)
            x_before = x
            new_cost, new_r = cost_of(trial)
            if new_cost <= cost:
                change = cost - new_cost
                x, r, lam, improved = trial, new_r, max(lam / 3.0, 1e-12), True
                if change <= tol * max(cost, 1e-30) or np.max(np.abs(trial - x_before)) < 1e-10:
                    converged = True
                cost = new_cost
                break
            lam *= 4.0
        if not improved or converged:
            converged = True
            break
    return x, cost, converged


def fit_shared_cd(groups: Dict[Tuple[int, int], Tuple[Sequence[FitInput], FitConfig]], *,
                  rel_tol: float = 0.05, abs_tol_lsb: float = 0.1,
                  individual: Optional[Dict[Tuple[int, int], FitResult]] = None) -> SharedCdResult:
    """Fit one C_d0 and one slope k for all routes (same ADC), with C_pz per route, and compare
    with each route's individual fit of the same records.

    SHARED_CONSISTENT when every route's RMS with the shared C_d stays within
    ``(1 + rel_tol) * individual RMS + abs_tol_lsb``; the F statistic of the nested models and the
    individual-vs-shared z values are reported, not used for the verdict (structured residuals make
    the F test over-sensitive)."""
    routes = sorted(tuple(r) for r in groups)
    if len(routes) < 2:
        raise ModelError("the shared C_d test needs at least two channels")
    adcs = {r[0] for r in routes}
    if len(adcs) != 1:
        raise ModelError("the shared C_d test compares channels of one ADC (got ADCs %s)" % sorted(adcs))
    cfgs = {r: groups[r][1] for r in routes}
    problems = {r: _Problem(groups[r][0]) for r in routes}
    for r in routes:
        if problems[r].n == 0:
            raise ModelError("A%d:%d has no fit-window transitions" % r)
    first = cfgs[routes[0]]
    if any(abs(c.v_cd_ref_v - first.v_cd_ref_v) > 1e-12 for c in cfgs.values()):
        raise ModelError("the channels use different C_d reference voltages")
    fit_k = first.cd_voltage_dependent and first.k_cd_per_v is None
    k_fixed = 0.0 if not first.cd_voltage_dependent else (first.k_cd_per_v or 0.0)
    notes = []
    if individual is None:
        individual = {}
    for r in routes:
        if r not in individual or individual[r].params is None:
            quick = replace(cfgs[r], c_d_mode=FIT, c_d_value_f=None, n_boot=0, rl_sensitivity_factors=())
            individual[r] = fit_channel(groups[r][0], quick)
        if individual[r].params is None:
            raise ModelError("the individual fit of A%d:%d failed (%s)" % (r + ("+".join(individual[r].status),)))
    free_pz = [r for r in routes if cfgs[r].c_pz_mode == FIT]
    names = ["c_pz:%d:%d" % r for r in free_pz] + ["c_d"] + (["k"] if fit_k else [])
    x0 = [math.log(individual[r].params.c_pz_f) for r in free_pz]
    x0.append(float(np.median([math.log(individual[r].params.c_d_f) for r in routes])))
    if fit_k:
        x0.append(float(np.median([individual[r].params.k_cd_per_v for r in routes])))
    lo = [math.log(cfgs[r].c_pz_bounds_f[0]) for r in free_pz] + [math.log(first.c_d_bounds_f[0])] + \
        ([first.k_cd_bounds_per_v[0]] if fit_k else [])
    hi = [math.log(cfgs[r].c_pz_bounds_f[1]) for r in free_pz] + [math.log(first.c_d_bounds_f[1])] + \
        ([first.k_cd_bounds_per_v[1]] if fit_k else [])

    def params_of(x) -> Dict[Tuple[int, int], ElectricalParams]:
        c_d = math.exp(x[len(free_pz)])
        k = float(x[len(free_pz) + 1]) if fit_k else k_fixed
        out = {}
        for r in routes:
            c = cfgs[r]
            c_pz = math.exp(x[free_pz.index(r)]) if r in free_pz else c.c_pz_value_f
            out[r] = ElectricalParams(c_pz, c_d, c.r_m_ohm, c.r_l_ohm, k, c.v_cd_ref_v)
        return out

    def fun(x):
        ps = params_of(x)
        return np.concatenate([residuals(problems[r], ps[r]) for r in routes])

    def jac(x):
        ps = params_of(x)
        blocks = []
        for r in routes:
            J = _jacobian(problems[r], ps[r], ["c_pz", "c_d"] + (["k"] if fit_k else []))
            full = np.zeros((problems[r].n, len(names)))
            if r in free_pz:
                full[:, free_pz.index(r)] = J[:, 0]
            full[:, len(free_pz)] = J[:, 1]
            if fit_k:
                full[:, len(free_pz) + 1] = J[:, 2]
            blocks.append(full)
        return np.vstack(blocks)

    best = None
    starts = [np.array(x0)]
    for r in routes:      # also start from each route's own C_d0 and k
        alt = np.array(x0)
        alt[len(free_pz)] = math.log(individual[r].params.c_d_f)
        if fit_k:
            alt[len(free_pz) + 1] = individual[r].params.k_cd_per_v
        starts.append(alt)
    for start in starts:
        x, cost, converged = _lm_vector(fun, jac, start, np.array(lo), np.array(hi), first.max_iter, first.tol)
        if math.isfinite(cost) and (best is None or cost < best[1]):
            best = (x, cost, converged)
    if best is None:
        raise ModelError("the shared C_d fit failed from every start")
    x, cost, converged = best
    if not converged:
        notes.append("the shared fit did not converge within %d iterations" % first.max_iter)
    ps = params_of(x)
    rms_lsb, ind_rms, ss_ind, n_total = {}, {}, 0.0, 0
    for r in routes:
        key = "%d:%d" % r
        res = residuals(problems[r], ps[r])
        lsb = float(np.mean([i.lsb_v for i in problems[r].inputs]))
        rms_lsb[key] = float(np.sqrt(np.mean(res ** 2))) / lsb
        res_i = residuals(problems[r], individual[r].params)
        ind_rms[key] = float(np.sqrt(np.mean(res_i ** 2))) / lsb
        ss_ind += float(res_i @ res_i)
        n_total += problems[r].n
    J = jac(x)
    se = {}
    try:
        cov = np.linalg.inv(J.T @ J) * cost / max(n_total - len(names), 1)
        diag = np.sqrt(np.maximum(np.diag(cov), 0))
        se = {name: float(v) for name, v in zip(names, diag)}
    except np.linalg.LinAlgError:
        notes.append("singular shared Jacobian")
    c_d = math.exp(x[len(free_pz)])
    k = float(x[len(free_pz) + 1]) if fit_k else k_fixed
    ind_info, z = {}, {}
    for r in routes:
        key = "%d:%d" % r
        f = individual[r]
        ind_info[key] = {"c_pz_f": f.params.c_pz_f, "c_d_f": f.params.c_d_f, "k_cd_per_v": f.params.k_cd_per_v,
                         "c_d_log_se": f.log_se.get("c_d", float("nan")), "k_se_per_v": f.log_se.get("k", float("nan"))}
        zz = {}
        s_cd = math.hypot(f.log_se.get("c_d", float("nan")), se.get("c_d", 0.0))
        zz["c_d"] = (math.log(f.params.c_d_f) - math.log(c_d)) / s_cd if s_cd > 0 else float("nan")
        if fit_k:
            s_k = math.hypot(f.log_se.get("k", float("nan")), se.get("k", 0.0))
            zz["k"] = (f.params.k_cd_per_v - k) / s_k if s_k > 0 else float("nan")
        z[key] = zz
    p_shared = len(names)
    p_ind = sum(len([n for n in ("c_pz", "c_d", "k") if n != "c_pz" or r in free_pz]) - (0 if fit_k else 1)
                for r in routes)
    df1 = max(p_ind - p_shared, 1)
    df2 = max(n_total - p_ind, 1)
    f_stat = ((cost - ss_ind) / df1) / (ss_ind / df2) if ss_ind > 0 else float("nan")
    ok = all(rms_lsb[key] <= (1 + rel_tol) * ind_rms[key] + abs_tol_lsb for key in rms_lsb)
    return SharedCdResult(routes[0][0], routes, SHARED_CONSISTENT if ok else SHARED_REJECTED, c_d, k,
                          first.v_cd_ref_v, {"%d:%d" % r: ps[r].c_pz_f for r in routes},
                          {"%d:%d" % r: ps[r] for r in routes}, rms_lsb, ind_rms, ind_info, se, z, float(f_stat),
                          (df1, df2), n_total, {"rel_tol": rel_tol, "abs_tol_lsb": abs_tol_lsb}, notes)
