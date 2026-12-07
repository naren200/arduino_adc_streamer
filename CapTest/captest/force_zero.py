"""Frozen unloaded residual-bias correction, separate from voltage-dependent leakage."""
from __future__ import annotations

import math
import hashlib
from pathlib import Path
import numpy as np

from . import force_model as fm
from .force_method import as_backend
from .force_startup import StartupSettings
from pzt_force_engine.boards.testboard_7953.v1.corrections import bias_values, drift_values

UNLOADED_SETTLE_S = StartupSettings.settle_s
UNLOADED_MIN_WINDOW_S = StartupSettings.fit_ladder_s[0] + StartupSettings.check_ladder_s[0]  # independent fit/check halves of at least 10 s
UNLOADED_MIN_DURATION_S = UNLOADED_SETTLE_S + UNLOADED_MIN_WINDOW_S






def verify_source(record, directory=None):
    if record and record.get("format") == "captest-unloaded-drift-1":
        raise fm.ModelError("Obsolete: unloaded drift was written by an earlier version. Repeat the measurement.")
    if not record or not record.get("capture_file"):
        return
    path = Path(record["capture_file"])
    if not path.exists() and directory is not None:
        path = Path(directory) / path.name
    with path.open("rb") as handle:
        if record.get("capture_prefix_sha256"):
            data = handle.read(record["capture_prefix_bytes"])
            expected = record["capture_prefix_sha256"]
        else:
            data = handle.read()
            expected = record.get("capture_sha256")
    if expected and hashlib.sha256(data).hexdigest() != expected:
        raise fm.ModelError("unloaded correction source recording hash changed")


def analyse_linear(models, samples, *, end_s=None, window_s=None, model_basis, signature,
                   max_rate_error_c_per_s, leakage=None, polarity=1., span_volts=2.5,
                   route_polarity=None, min_settle_s=2., backend=None, fit_start=None, fit_end=None, check_end=None):
    """Search caller's recent tail for a line, then check its frozen slope on a later half.

    No fit uses the startup transient or a prior trial's baseline subtraction.
    The charge-rate correction uses actual inter-visit times, not a display detrend.
    """
    explicit = any(x is not None for x in (fit_start, fit_end, check_end))
    if explicit:
        if any(x is None or not math.isfinite(x) for x in (fit_start, fit_end, check_end)) or not min_settle_s <= fit_start < fit_end < check_end:
            raise fm.ModelError("explicit drift windows must be finite, contiguous and after settling")
        end_s, window_s = check_end, check_end - fit_start
    if (not all(math.isfinite(x) for x in (window_s, end_s, max_rate_error_c_per_s, min_settle_s))
            or min_settle_s < 0 or window_s < 6 or end_s < window_s + min_settle_s or max_rate_error_c_per_s <= 0):
        raise fm.ModelError("linear drift test needs its settling interval plus the fit/check window")
    start, middle = (fit_start, fit_end) if explicit else (end_s - window_s, end_s - window_s / 2)
    if set(models) != set(samples):
        raise fm.ModelError("linear drift capture does not contain every selected route")
    backend = as_backend(models, backend, polarity=polarity, leakage=leakage, route_polarity=route_polarity, span_volts=span_volts)
    q = backend.accumulate(samples, polarity=polarity, leakage=leakage, route_polarity=route_polarity)
    routes, reasons = {}, []
    raw_rate = corrected_rate = bound_sum = 0.
    for ref, model in models.items():
        t, charge = q.per_route_q[ref]
        data = samples[ref]
        domain, inputs = fm.range_window(t, start, end_s)
        report = backend.headroom(ref, np.asarray(data["volts"])[inputs])
        bad_samples = "valid" in data and not np.all(np.asarray(data["valid"])[domain])
        timing = np.asarray(data["tc" if backend.method == "V1" else "t_m"])
        bad_tc = np.any(~np.isfinite(timing[domain])) or np.any(timing[domain] <= 0)
        if report["invalid_input"] or report["clipped"] or report["outside_fitted_range"] or bad_samples or bad_tc:
            reasons.append("%s: invalid samples, ADC headroom or electrical range exceeded" % (ref,))
        slopes = []
        for a, b in ((start, middle), (middle, end_s)):
            blocks = np.arange(a, b + 1e-8, .5)
            if len(blocks) < 5 or t[0] > a or t[-1] < b - .05:
                raise fm.ModelError("insufficient samples in the linear drift window")
            block_q = np.interp(blocks, t, charge)
            slope, intercept = np.polyfit(blocks - a, block_q, 1)
            deviations = block_q - (slope * (blocks - a) + intercept)
            slopes.append((float(slope), float(np.std(deviations)), blocks, block_q))
        fitted, checked = slopes[0][0], slopes[1][0]
        # Compare both halves of the training section as well as the held-out slope.
        mid_fit = (start + middle) / 2
        early = (np.interp(mid_fit, t, charge) - np.interp(start, t, charge)) / (mid_fit - start)
        late = (np.interp(middle, t, charge) - np.interp(mid_fit, t, charge)) / (middle - mid_fit)
        mid_check = (middle + end_s) / 2
        check_early = (np.interp(mid_check, t, charge) - np.interp(middle, t, charge)) / (mid_check - middle)
        check_late = (np.interp(end_s, t, charge) - np.interp(mid_check, t, charge)) / (end_s - mid_check)
        change = max(abs(checked - fitted), abs(late - early), abs(check_late - check_early))
        budget = max_rate_error_c_per_s
        stable = change <= budget
        if not stable:
            reasons.append("%s: drift slope is not stable enough; continue settling" % (ref,))
        bound_sum += change
        routes["%d:%d" % ref] = {"bias_v": 0., "q_rate_c_per_s": fitted,
            "check_q_rate_c_per_s": checked, "remaining_q_rate_c_per_s": checked - fitted,
            "slope_change_c_per_s": change, "rate_error_budget_c_per_s": budget,
            "fit_half_change_c_per_s": abs(late - early),
            "check_half_change_c_per_s": abs(check_late - check_early),
            "fit_line_rms_c": slopes[0][1], "check_line_rms_c": slopes[1][1],
            "fit_window_s": (start, middle), "check_window_s": (middle, end_s),
            "stable": stable, "frozen": True}
        raw_rate += checked
        corrected_rate += checked - fitted
    if bound_sum > max_rate_error_c_per_s:
        reasons.append("combined channel slope changes exceed the drift budget; continue settling")
    return {"format": "captest-startup-drift-1", "correction_kind": "charge_rate",
        "status": "qualified" if not reasons else "rejected", "reasons": reasons,
        "routes": routes, "model_basis": model_basis, "signature": signature,
        "settle_s": start, "fit_window_s": (start, middle), "check_window_s": (middle, end_s),
        "check_raw_q_rate_c_per_s": raw_rate, "check_corrected_q_rate_c_per_s": corrected_rate,
        "slope_change_bound_c_per_s": bound_sum, "rate_error_budget_c_per_s": max_rate_error_c_per_s,
        "note": "Frozen linear-section charge drift; independent later check, not physical Roff"}


def _blocks(t, e, window, block_s=.25):
    means = []
    for start in np.arange(window[0], window[1] - block_s + 1e-8, block_s):
        values = e[(t >= start) & (t < start + block_s) & np.isfinite(e)]
        if len(values) >= 8:
            means.append(float(values.mean()))
    if len(means) < 4:
        raise fm.ModelError("unloaded drift measurement needs at least four populated blocks per window")
    return np.asarray(means)


def analyse(models, samples, *, duration_s, model_basis, signature, leakage=None,
            polarity=1., span_volts=2.5, skip_s=2., route_polarity=None, backend=None):
    """Legacy residual-bias estimate; new controller training uses analyse_linear.

    A constant voltage residual per visit produces dQ = Ctotal*e. Subtracting
    the frozen residual bias corrects charge increments, not just the plot.
    Block means reduce overconfidence from correlated samples. The holdout
    tests stationarity, not force accuracy or a physical off-state resistor.
    """
    if not math.isfinite(duration_s) or duration_s < 6:
        raise fm.ModelError("unloaded drift measurement must last at least 6 seconds")
    backend = as_backend(models, backend, polarity=polarity, leakage=leakage, route_polarity=route_polarity, span_volts=span_volts)
    middle = (skip_s + duration_s) / 2
    fit_window, check_window = (skip_s, middle), (middle, duration_s)
    routes, reasons = {}, []
    leak = leakage or {}
    if set(models) != set(samples):
        raise fm.ModelError("unloaded capture does not contain every selected route")
    raw_rate = corrected_rate = 0.
    for ref, model in models.items():
        data = samples[ref]
        t, v = np.asarray(data["t"]), np.asarray(data["volts"])
        if (not np.all(np.isfinite(t)) or np.any(np.diff(t) <= 0)
                or not np.all(np.isfinite(v)) or not np.all(data.get("valid", True))):
            raise fm.ModelError("invalid unloaded samples/timestamps on %s" % (ref,))
        _, inputs = fm.range_window(t, skip_s, duration_s)
        report = backend.headroom(ref, v[inputs])
        if report["clipped"]:
            reasons.append("%s: ADC headroom exceeded" % (ref,))
        if report["outside_fitted_range"]:
            reasons.append("%s: voltage fell below the electrical model's fitted range" % (ref,))
        e, _ = backend.residual(ref, data)
        train = _blocks(t, e, fit_window)
        check = _blocks(t, e, check_window)
        bias, check_bias = float(train.mean()), float(check.mean())
        uncertainty = float(np.sqrt(train.var(ddof=1) / len(train) + check.var(ddof=1) / len(check)))
        tolerance = max(5 * uncertainty, span_volts / (1 << fm.ADC_BITS_7953) / 20)
        stable = abs(check_bias - bias) <= tolerance
        if not stable:
            reasons.append("%s: unloaded residual is still changing; wait for settling and repeat" % (ref,))
        key = "%d:%d" % ref
        routes[key] = {"bias_v": bias, "std_v": float(train.std(ddof=1)),
                       "n": len(train), "fit_window_s": fit_window, "check_window_s": check_window,
                       "check_bias_v": check_bias, "remaining_bias_v": check_bias - bias,
                       "stability_tolerance_v": tolerance, "stable": stable, "frozen": True}
        sel = (t >= check_window[0]) & (t <= check_window[1]) & np.isfinite(e)
        rate = sel.sum() / (check_window[1] - check_window[0])
        sign = (route_polarity or {}).get(ref, 1)
        raw_rate += polarity * sign * model.c_total * check_bias * rate
        corrected_rate += polarity * sign * model.c_total * (check_bias - bias) * rate
    return {"format": "captest-startup-drift-1", "status": "qualified" if not reasons else "rejected",
            "reasons": reasons, "routes": routes, "model_basis": model_basis, "signature": signature,
            "settle_s": skip_s, "fit_window_s": fit_window, "check_window_s": check_window,
            "check_raw_q_rate_c_per_s": raw_rate, "check_corrected_q_rate_c_per_s": corrected_rate,
            "note": "Frozen unloaded residual bias per visit; does not identify voltage-dependent leakage"}


def analyse_deployed(*args, **kwargs):
    """Threshold zero retains the extended linear calculation exactly."""
    from .force_drift import analyse_deployed as deployed
    return deployed(*args, **kwargs)
