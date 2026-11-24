"""TestBoard_7953 v2 voltage model: charge redistribution plus RC decay between two
consecutive samples of one sensor that alternates with Vmid.

SI units throughout (s, ohm, F, V). The model is the one requested for the CapTest
``v2_test`` workflow (docs/plans/features/plan-captest-testboard7953-v2.md):

    Exp_Rl   = exp(-T_l / (R_l * C_pz))
    Exp_Reff = exp(-T_m / (R_eff * C_tot))
    a        = gamma * Exp_Rl * Exp_Reff
    V_next   = a * V_t + V_inf * (1 - a) = V_inf - a * (V_inf - V_t)

with C_tot = C_pz + C_d, gamma = C_pz / C_tot and R_eff = R_l || R_m. ``a`` is evaluated
as exp(log a), so extreme exponents never overflow; an exponent beyond the float64 range
underflows to a = 0 and is reported by :func:`sensitivity_report` because the parameters
no longer influence the prediction there.

This module is pure: no I/O, no force, no v1 corrections (charge injection, curvature,
leakage current). v1 (``..v1``) is not imported and not changed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Tuple, Union

import numpy as np

MODEL_REVISION = "testboard7953-v2-redistribution-rc-1"
DEFAULT_R_L_OHM = 10e9
# exp(-x) is 0.0 in float64 once x exceeds about 745.13; below it the factor is a
# subnormal or normal number and still carries (weak) parameter sensitivity.
UNDERFLOW_EXPONENT = 745.0

ArrayLike = Union[float, np.ndarray]


class ModelError(ValueError):
    """Invalid v2 model input (non-finite, non-positive or out-of-domain value)."""


def _positive(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.floating, np.integer)):
        raise ModelError("%s must be a number" % name)
    value = float(value)
    if not math.isfinite(value) or value <= 0.0:
        raise ModelError("%s must be finite and positive (got %r)" % (name, value))
    return value


@dataclass(frozen=True)
class ElectricalParams:
    """Validated electrical parameters of one physical route.

    ``c_pz_f``: sensor-side capacitance including MUX-input parasitics.
    ``c_d_f``: MUX drain capacitance including output-side parasitics.
    ``r_m_ohm``: bias resistance from the board configuration.
    ``r_l_ohm``: applied sensor leakage resistance (default 10 GOhm)."""

    c_pz_f: float
    c_d_f: float
    r_m_ohm: float
    r_l_ohm: float = DEFAULT_R_L_OHM

    def __post_init__(self) -> None:
        for name in ("c_pz_f", "c_d_f", "r_m_ohm", "r_l_ohm"):
            object.__setattr__(self, name, _positive(getattr(self, name), name))

    @property
    def c_tot_f(self) -> float:
        return self.c_pz_f + self.c_d_f

    @property
    def gamma(self) -> float:
        """Charge redistribution factor C_pz / C_tot (always strictly between 0 and 1)."""
        return self.c_pz_f / self.c_tot_f

    @property
    def r_eff_ohm(self) -> float:
        """R_l in parallel with R_m."""
        return self.r_l_ohm * self.r_m_ohm / (self.r_l_ohm + self.r_m_ohm)

    @property
    def tau_leak_s(self) -> float:
        """Disconnected time constant R_l * C_pz."""
        return self.r_l_ohm * self.c_pz_f

    @property
    def tau_connected_s(self) -> float:
        """Connected time constant R_eff * C_tot."""
        return self.r_eff_ohm * self.c_tot_f

    def as_dict(self) -> Dict[str, float]:
        return {"c_pz_f": self.c_pz_f, "c_d_f": self.c_d_f, "r_m_ohm": self.r_m_ohm,
                "r_l_ohm": self.r_l_ohm, "c_tot_f": self.c_tot_f, "gamma": self.gamma,
                "r_eff_ohm": self.r_eff_ohm}


def _times(t_l: ArrayLike, t_m: ArrayLike) -> Tuple[np.ndarray, np.ndarray]:
    tl = np.asarray(t_l, dtype=np.float64)
    tm = np.asarray(t_m, dtype=np.float64)
    if not (np.all(np.isfinite(tl)) and np.all(np.isfinite(tm))):
        raise ModelError("T_l and T_m must be finite")
    if np.any(tl < 0.0):
        raise ModelError("T_l must be nonnegative")
    if np.any(tm <= 0.0):
        raise ModelError("T_m must be positive")
    return tl, tm


def _volts(value: ArrayLike, name: str) -> np.ndarray:
    array = np.asarray(value, dtype=np.float64)
    if not np.all(np.isfinite(array)):
        raise ModelError("%s must be finite" % name)
    return array


def _out(array: np.ndarray, *inputs) -> ArrayLike:
    """Return a Python float when every input was a scalar."""
    if all(np.ndim(x) == 0 for x in inputs):
        return float(array)
    return array


def exponents(params: ElectricalParams, t_l: ArrayLike, t_m: ArrayLike) -> Tuple[np.ndarray, np.ndarray]:
    """(x_l, x_m) = (T_l / (R_l * C_pz), T_m / (R_eff * C_tot)), both nonnegative."""
    tl, tm = _times(t_l, t_m)
    return tl / (params.r_l_ohm * params.c_pz_f), tm / (params.r_eff_ohm * params.c_tot_f)


def log_decay(params: ElectricalParams, t_l: ArrayLike, t_m: ArrayLike) -> ArrayLike:
    """log(a) = log(gamma) - T_l/(R_l*C_pz) - T_m/(R_eff*C_tot)."""
    x_l, x_m = exponents(params, t_l, t_m)
    return _out(math.log(params.gamma) - x_l - x_m, t_l, t_m)


def decay_factor(params: ElectricalParams, t_l: ArrayLike, t_m: ArrayLike) -> ArrayLike:
    """a = gamma * exp(-T_l/(R_l*C_pz)) * exp(-T_m/(R_eff*C_tot)), in (0, 1) for valid inputs
    (0.0 only through float64 underflow)."""
    x_l, x_m = exponents(params, t_l, t_m)
    with np.errstate(under="ignore"):
        a = np.exp(math.log(params.gamma) - x_l - x_m)
    return _out(a, t_l, t_m)


def predict_next(params: ElectricalParams, v_t: ArrayLike, t_l: ArrayLike, t_m: ArrayLike,
                 v_inf: ArrayLike) -> ArrayLike:
    """One-step prediction of the next sample of the same sensor (the intervening Vmid sample
    is skipped): V_next = V_inf - a * (V_inf - V_t). Inputs broadcast."""
    vt = _volts(v_t, "V_t")
    vi = _volts(v_inf, "V_inf")
    a = np.asarray(decay_factor(params, t_l, t_m), dtype=np.float64)
    return _out(vi - a * (vi - vt), v_t, t_l, t_m, v_inf)


def predict_recursive(params: ElectricalParams, v0: float, t_l: ArrayLike, t_m: ArrayLike,
                      v_inf: float) -> np.ndarray:
    """Recursive prediction seeded at the measured first sample ``v0``: element 0 is v0 and
    element k+1 uses only element k (never a measurement), with the k-th (T_l, T_m) pair.
    Returns len(t_l) + 1 values, so accumulated model error stays visible."""
    tl, tm = _times(np.atleast_1d(t_l), np.atleast_1d(t_m))
    if tl.shape != tm.shape or tl.ndim != 1:
        raise ModelError("T_l and T_m must be 1-D arrays of the same length")
    seed = float(_volts(v0, "V_0"))
    vi = float(_volts(v_inf, "V_inf"))
    a = np.asarray(decay_factor(params, tl, tm), dtype=np.float64)
    # V_k - V_inf = (V_0 - V_inf) * prod(a_0..a_{k-1}); the product is exact and stable.
    with np.errstate(under="ignore"):
        cumulative = np.concatenate(([1.0], np.cumprod(a)))
    return vi + (seed - vi) * cumulative


def sensitivity_report(params: ElectricalParams, t_l: ArrayLike, t_m: ArrayLike) -> Dict[str, float]:
    """Exponent ranges and how many evaluations lost parameter sensitivity through underflow.
    ``leak_term_max`` is the largest T_l/(R_l*C_pz): near 0 means R_l barely matters."""
    x_l, x_m = exponents(params, t_l, t_m)
    total = math.log(1.0 / params.gamma) + np.atleast_1d(x_l + x_m)
    return {
        "n": int(total.size),
        "leak_term_min": float(np.min(x_l)) if np.size(x_l) else 0.0,
        "leak_term_max": float(np.max(x_l)) if np.size(x_l) else 0.0,
        "connected_term_min": float(np.min(x_m)) if np.size(x_m) else 0.0,
        "connected_term_max": float(np.max(x_m)) if np.size(x_m) else 0.0,
        "underflow_count": int(np.count_nonzero(total > UNDERFLOW_EXPONENT)),
    }
