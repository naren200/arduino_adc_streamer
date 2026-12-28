"""Explicit V2 charge-equivalent force inversion, without registry routing.

All electrical inputs are SI. The disconnected force response uses T_l/C_pz;
callers enforce the recorded leak-approximation limit before starting capture.
"""
from dataclasses import dataclass
import numpy as np

from .forward import ElectricalParams, ModelError, decay_factor, predict_next
from ..v1.forward import GroupCharge

FORCE_MODEL_REVISION = "testboard7953-v2-force-1"
MAX_LEAK_RATIO = 0.02
MAX_AUTOCOV_LAG = 50
ROBUST_CLIP_SIGMA = 5.
MAD_TO_SD = 1.4826


def _inputs(t_l, t_m, v_t):
    tl, tm, v = np.broadcast_arrays(np.asarray(t_l, float), np.asarray(t_m, float), np.asarray(v_t, float))
    if not all(np.all(np.isfinite(x)) for x in (tl, tm, v)) or np.any(tl < 0) or np.any(tm <= 0):
        raise ModelError("force inversion needs finite voltages, T_l >= 0 and T_m > 0")
    return tl, tm, v


def force_gain(params, t_l, t_m, v_t):
    tl, tm, v = _inputs(t_l, t_m, v_t)
    total = params.c_tot_at(v)
    exponent = -tm / (params.r_eff_ohm * total)
    connected = np.exp(exponent)
    gain = -np.expm1(exponent) * params.r_eff_ohm + (params.c_pz_f / total) * (tl / params.c_pz_f) * connected
    if np.any(~np.isfinite(gain)) or np.any(gain <= 0):
        raise ModelError("invalid residual-to-charge gain")
    return gain


def charge_factor(params, t_l, t_m, v_t):
    tl, tm, _ = _inputs(t_l, t_m, v_t)
    return (tl + tm) / force_gain(params, tl, tm, v_t)


def retained_fraction(params, t_l, t_m, v_t):
    tl, tm, v = _inputs(t_l, t_m, v_t)
    return decay_factor(params, tl, tm, v)


def residual(params, v_t, v_meas, t_l, t_m, v_inf):
    _inputs(t_l, t_m, v_t)
    if not np.all(np.isfinite(v_meas)):
        raise ModelError("measured voltage must be finite")
    return np.asarray(v_meas) - predict_next(params, v_t, t_l, t_m, v_inf)


def charge_increment(params, v_t, v_meas, t_l, t_m, v_inf, polarity=1.):
    if polarity not in (-1, 1):
        raise ModelError("polarity must be +1 or -1")
    return polarity * charge_factor(params, t_l, t_m, v_t) * residual(params, v_t, v_meas, t_l, t_m, v_inf)


def leak_approx_ratio(params, t_l):
    tl = np.asarray(t_l, float)
    if np.any(~np.isfinite(tl)) or np.any(tl < 0):
        raise ModelError("T_l must be finite and nonnegative")
    return tl / (params.r_l_ohm * params.c_pz_f)


def validate_span(params, span_volts):
    if not np.isfinite(span_volts) or span_volts <= 0:
        raise ModelError("ADC span must be positive")
    try:
        params.c_d_at(np.array([0., span_volts]))
    except ModelError as exc:
        raise ModelError("C_d(V) not positive over the ADC span") from exc


def range_report(params, volts, *, span_volts=2.5, v_fit_range_v=None,
                 t_l=None, t_m=None, t_l_range_s=None, t_m_range_s=None):
    v = np.asarray(volts, float)
    finite = np.isfinite(v)
    lsb = span_volts / 4096
    clipped = (v <= 0) | (v >= span_volts - lsb)
    outside = np.zeros(v.shape, bool) if v_fit_range_v is None else ((v < v_fit_range_v[0]) | (v > v_fit_range_v[1]))
    cd = params.c_d_f * (1 + params.k_cd_per_v * (params.v_cd_ref_v - v))
    timing_extrapolation = False
    for times, bounds in ((t_l, t_l_range_s), (t_m, t_m_range_s)):
        if times is not None and bounds is not None:
            a = np.asarray(times)
            timing_extrapolation |= bool(np.any((a < bounds[0]) | (a > bounds[1])))
    return {"invalid_input": bool(np.any(~finite) or np.any(cd <= 0)),
            "invalid_cd_count": int(np.sum(cd <= 0)), "clipped": bool(np.any(clipped)),
            "saturated": bool(np.any(clipped)), "outside_fitted_range": False,
            "voltage_extrapolation": bool(np.any(outside)), "timing_extrapolation": timing_extrapolation,
            "above_vd_count": 0, "below_fit_count": int(np.sum(outside)),
            "extrapolated_low": False, "coverage_known": v_fit_range_v is not None,
            "v_min": float(np.min(v)) if len(v) else None, "v_max": float(np.max(v)) if len(v) else None}


def window_charge_sd(products, n):
    """Robust autocovariance estimate of summed charge, returning SD in coulombs."""
    x = np.asarray(products, float)
    x = x[np.isfinite(x)]
    if n < 1 or len(x) < 2:
        raise ModelError("window noise requires at least two products and a positive visit count")
    center = np.median(x)
    spread = MAD_TO_SD * np.median(abs(x - center))
    if spread > 0:
        x = np.clip(x, center - ROBUST_CLIP_SIGMA * spread, center + ROBUST_CLIP_SIGMA * spread)
    x = x - x.mean()
    covariance0 = float(x @ x / len(x))
    variance = n * covariance0
    for lag in range(1, min(n - 1, MAX_AUTOCOV_LAG, len(x) - 1) + 1):
        variance += 2 * (n - lag) * float(x[:-lag] @ x[lag:] / len(x))
    return float(np.sqrt(max(0., variance)))


@dataclass(frozen=True)
class RouteForceModel:
    ref: tuple
    params: ElectricalParams
    v_fit_range_v: tuple | None = None
    t_l_range_s: tuple | None = None
    t_m_range_s: tuple | None = None
    span_volts: float = 2.5

    supports_force = True

    def validate_span(self):
        validate_span(self.params, self.span_volts)

    def force(self, v_t, v_meas, t_l, t_m, v_inf, d33_eff, polarity=1.):
        if not np.isfinite(d33_eff) or d33_eff == 0:
            raise ModelError("d33_eff must be finite and nonzero")
        return charge_increment(self.params, v_t, v_meas, t_l, t_m, v_inf, polarity) / d33_eff


def route_increments(model, data, baseline, *, polarity=1., drift_rate=0.):
    t, v = np.asarray(data["t"], float), np.asarray(data["volts"], float)
    if len(t) != len(v) or np.any(~np.isfinite(t)) or np.any(np.diff(t) <= 0):
        raise ModelError("route timestamps must be finite, increasing and match voltages")
    n = len(t)
    r = np.full(n, np.nan)
    c = np.full(n, np.nan)
    good = np.asarray(data.get("valid", np.ones(n)), bool) & np.isfinite(v)
    tm, tl = np.broadcast_arrays(np.asarray(data["t_m"], float), np.asarray(data["t_l"], float))
    linked = good[1:] & good[:-1] & np.isfinite(tm[1:]) & (tm[1:] > 0) & np.isfinite(tl[1:]) & (tl[1:] >= 0)
    if "generation" in data:
        g = np.asarray(data["generation"])
        linked &= g[1:] == g[:-1]
    indices = np.flatnonzero(linked) + 1
    if len(indices):
        p = model.params
        r[indices] = residual(p, v[indices - 1], v[indices], tl[indices], tm[indices], baseline)
        c[indices] = charge_factor(p, tl[indices], tm[indices], v[indices - 1])
    dt = np.diff(t, prepend=t[0]) if n else t
    dq = np.nan_to_num(polarity * c * r - drift_rate * dt, nan=0.)
    return dq, r, c


def accumulate(models, samples, baselines, *, polarity=1., route_polarity=None, drift_rate=None):
    if polarity not in (-1, 1):
        raise ModelError("polarity must be +1 or -1")
    times, increments, indices, per_route = [], [], [], {}
    for k, (ref, data) in enumerate(samples.items()):
        sign = polarity * (route_polarity or {}).get(ref, 1)
        if sign not in (-1, 1):
            raise ModelError("route polarity must be +1 or -1")
        dq, _, _ = route_increments(models[ref], data, baselines[ref], polarity=sign,
                                    drift_rate=(drift_rate or {}).get(ref, 0.))
        t = np.asarray(data["t"])
        times.append(t); increments.append(dq); indices.append(np.full(len(t), k))
        per_route[ref] = t, np.cumsum(dq)
    if not times:
        z = np.zeros(0)
        return GroupCharge(z, z, z, np.zeros(0, int), per_route)
    t = np.concatenate(times)
    order = np.argsort(t, kind="stable")
    dq = np.concatenate(increments)[order]
    return GroupCharge(t[order], np.cumsum(dq), dq, np.concatenate(indices)[order], per_route)
