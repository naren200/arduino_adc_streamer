"""Diagnostic fits in compensated sensor-voltage space, separate from qualification.

Both models have two fitted parameters and use the same median observations and
replicate weights. Voltage slope is primary; sensor charge loss is derived only
when a sensor-capacitance estimate with provenance is available.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np


FORMAT = "captest-offstate-comparison-3"
CHARGE_BASIS = "sensor_capacitance_estimate"


def sensor_capacitance_from_route(route):
    """Extract C_net from a compatible, unflagged measured board blank.

    This estimates the added sensor capacitance; it is not a measurement of all
    capacitance remaining on the floating node after the mux disconnects.
    """
    blank = route.get("baseline") or {}
    total, board_pf = route.get("c_total_f"), blank.get("c_board_pf")
    if (not isinstance(total, (float, int)) or not math.isfinite(total) or
            not isinstance(board_pf, (float, int)) or not math.isfinite(board_pf) or board_pf <= 0 or
            not route.get("method") or route["method"] != blank.get("method") or
            blank.get("flags") or blank.get("note")):
        return {}
    sensor = total - board_pf * 1e-12
    if sensor <= 0:
        return {}
    return {"value_f": sensor, "source": "C_net = C_total minus matching measured board baseline",
            "loaded_c_total_f": total, "board_baseline_f": board_pf * 1e-12,
            "method": route["method"], "parameter_source": route.get("provenance", "measured")}


def invert_probe(model, probe_v, tc_s, vd_v):
    """Invert the monotonic branch of the saved connected electrical read map."""
    E = math.exp(-tc_s / model.tau)
    x = (vd_v - probe_v) / E - model.qv
    a, b = 1.0 - model.c0, model.c1
    disc = a * a - 4.0 * b * x
    if disc < 0 or a <= 0:
        raise ValueError("electrical read map has no usable inverse")
    distance = x / a if abs(b) < 1e-12 else 2.0 * x / (a + math.sqrt(disc))
    if a - 2.0 * b * distance <= 0:
        raise ValueError("electrical read map is not monotonic on this branch")
    return vd_v - distance, distance


def compare(conditions, model, sensor_capacitance=None):
    """Fit an exponential toward zero and a straight line to compensated medians.

    Candidate values remain visible for a poor/rejected acquisition, but this
    function never qualifies or applies a model. Extrapolated points are retained
    in the evidence and excluded from both fits equally.
    """
    sensor_capacitance = sensor_capacitance or {}
    cs = sensor_capacitance.get("value_f")
    if not isinstance(cs, (int, float)) or not math.isfinite(cs) or cs <= 0:
        cs = None
    output = {"format": FORMAT, "status": "not_fitted", "reason": "", "best_model": None,
              "domain": "estimated_sensor_before_reconnection", "aggregation": "median_per_wait",
              "sensor_capacitance_f": cs, "sensor_capacitance_source": sensor_capacitance if cs else {},
              "loaded_capacitance_f": model.c_total,
              "charge_rate_basis": CHARGE_BASIS if cs else "unavailable_sensor_capacitance",
              "samples": [], "medians": [], "exponential": {}, "linear": {}}
    for condition in conditions:
        c = condition
        row = {"order": c.order, "requested_wait_s": c.wait_requested_s,
               "toff_s": c.toff_s, "raw_probe_v": c.v_probe_v,
               "estimated_sensor_v": None, "used": False, "reason": ""}
        output["samples"].append(row)
        if not c.usable:
            row["reason"] = "invalid condition: " + ", ".join(c.flags)
            continue
        try:
            stored, distance = invert_probe(model, c.v_probe_v, c.tc_s, c.v_d)
        except (ValueError, OverflowError, ZeroDivisionError) as exc:
            row["reason"] = str(exc)
            continue
        row["estimated_sensor_v"] = stored
        outside = (not math.isfinite(stored) or stored < 0 or
                   (math.isfinite(model.d_max) and distance > model.d_max * 1.05 + 1e-9) or
                   (math.isfinite(model.d_min) and distance < model.d_min - 0.05))
        if outside:
            row["reason"] = "outside electrical read-map coverage"
            continue
        row["used"] = True
    used = [row for row in output["samples"] if row["used"]]
    for wait in sorted({round(row["requested_wait_s"], 9) for row in used}):
        group = [row for row in used if round(row["requested_wait_s"], 9) == wait]
        output["medians"].append({"requested_wait_s": wait,
                                  "toff_s": float(np.median([row["toff_s"] for row in group])),
                                  "sensor_v": float(np.median([row["estimated_sensor_v"] for row in group])),
                                  "count": len(group)})
    output.update(n_used=len(used), n_excluded=len(output["samples"]) - len(used),
                  n_waits=len(output["medians"]))
    if len(output["medians"]) < 3:
        output["reason"] = "need at least three distinct valid waits for model comparison"
        return output
    t = np.array([row["toff_s"] for row in output["medians"]])
    y = np.array([row["sensor_v"] for row in output["medians"]])
    w = np.array([row["count"] for row in output["medians"]])
    if np.ptp(t) <= 0:
        output["reason"] = "no distinct measured off times"
        return output

    def exp_cost(log_tau):
        tau = math.exp(log_tau)
        x = np.exp(-t / tau)
        denominator = float(np.sum(w * x * x))
        if denominator <= 1e-280:
            return float("inf"), 0.0
        amplitude = max(0.0, float(np.sum(w * x * y) / denominator))
        return float(np.sum(w * (y - amplitude * x) ** 2)), amplitude

    grid = np.linspace(math.log(max(float(t.min()) * .02, 1e-7)),
                       math.log(float(t.max()) * 1e4), 250)
    index = int(np.argmin([exp_cost(value)[0] for value in grid]))
    at_bound = index in (0, len(grid) - 1)
    lo, hi = grid[max(0, index - 1)], grid[min(len(grid) - 1, index + 1)]
    for _ in range(65):
        first, second = lo + (hi - lo) / 3.0, hi - (hi - lo) / 3.0
        if exp_cost(first)[0] < exp_cost(second)[0]:
            hi = second
        else:
            lo = first
    log_tau = (lo + hi) / 2.0
    _, amplitude = exp_cost(log_tau)
    tau = math.exp(log_tau)
    exp_pred = amplitude * np.exp(-t / tau)
    matrix = np.column_stack((np.ones(len(t)), t))
    intercept, slope = np.linalg.lstsq(matrix * np.sqrt(w[:, None]), y * np.sqrt(w), rcond=None)[0]
    linear_pred = intercept + slope * t

    def metrics(pred):
        residual = y - pred
        return {"rms_v": float(np.sqrt(np.sum(w * residual ** 2) / np.sum(w))),
                "max_abs_residual_v": float(np.max(np.abs(residual))),
                "residuals_v": residual.tolist()}

    output["exponential"] = {"tau_off_s": tau, "amplitude_v": amplitude,
                              "asymptote_v": 0.0, "parameter_at_bound": at_bound, **metrics(exp_pred)}
    output["linear"] = {"intercept_v": float(intercept), "slope_v_per_s": float(slope),
                         "charge_loss_c_per_s": float(-cs * slope) if cs else None,
                         "dq_dt_c_per_s": float(cs * slope) if cs else None, **metrics(linear_pred)}
    exp_rms, lin_rms = output["exponential"]["rms_v"], output["linear"]["rms_v"]
    output["best_model"] = ("similar" if math.isclose(exp_rms, lin_rms, rel_tol=.01, abs_tol=1e-9)
                            else "exponential" if exp_rms < lin_rms else "linear")
    for row, er, lr in zip(output["medians"], y - exp_pred, y - linear_pred):
        row.update(exponential_residual_v=float(er), linear_residual_v=float(lr))
    output.update(status="fitted", comparison_rule="smaller weighted median RMS; within 1 percent is similar",
                  fit_domain_s=[float(t.min()), float(t.max())])
    return output


def export_csv(path, records, group_map, evidence):
    """One row per attempted channel, including rejected/partial diagnostic fits."""
    fields = ["connector", "array_label", "array_1_label", "array_2_label",
              "adc", "input", "package", "measured_at", "extra_preparation_ms", "acquisition_status",
              "qualification_status", "application_status", "comparison_status", "best_model",
              "exp_tau_off_ms_diagnostic", "exp_amplitude_v", "exp_rms_mv", "exp_parameter_at_bound",
              "linear_intercept_v", "linear_slope_v_per_s", "linear_charge_loss_c_per_s_estimate", "linear_rms_mv",
              "sensor_capacitance_f", "sensor_capacitance_source", "loaded_capacitance_f", "charge_rate_basis",
              "n_used", "n_excluded", "n_waits", "maximum_measured_toff_s", "adaptive_stop_reason", "evidence", "reason"]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for ref, record in records.items():
            fit = record.fit
            comparison = fit.comparison if fit else {}
            exp, lin = comparison.get("exponential", {}), comparison.get("linear", {})
            group = group_map.group_of(ref)
            decisions = record.settings.get("adaptive_decisions", [])
            from .array_labels import route_identity
            writer.writerow({**route_identity(record.array_labels, ref),
                "array_1_label": record.array_labels["1"], "array_2_label": record.array_labels["2"],
                "adc": ref[0], "input": ref[1], "package": group.group_id if group else "",
                "measured_at": record.measured_at, "extra_preparation_ms": record.settings.get("prep_hold_us", 0) / 1000,
                "acquisition_status": record.acquisition_status, "qualification_status": record.qualification_status,
                "application_status": record.application_status, "comparison_status": comparison.get("status"),
                "best_model": comparison.get("best_model"), "exp_tau_off_ms_diagnostic": exp.get("tau_off_s", 0) * 1000 if exp else None,
                "exp_amplitude_v": exp.get("amplitude_v"), "exp_rms_mv": exp.get("rms_v", 0) * 1000 if exp else None,
                "exp_parameter_at_bound": exp.get("parameter_at_bound"), "linear_intercept_v": lin.get("intercept_v"),
                "linear_slope_v_per_s": lin.get("slope_v_per_s"),
                "linear_charge_loss_c_per_s_estimate": lin.get("charge_loss_c_per_s"),
                "linear_rms_mv": lin.get("rms_v", 0) * 1000 if lin else None,
                "sensor_capacitance_f": comparison.get("sensor_capacitance_f"),
                "sensor_capacitance_source": comparison.get("sensor_capacitance_source", {}).get("source", ""),
                "loaded_capacitance_f": comparison.get("loaded_capacitance_f"), "charge_rate_basis": comparison.get("charge_rate_basis"),
                "n_used": comparison.get("n_used"), "n_excluded": comparison.get("n_excluded"), "n_waits": comparison.get("n_waits"),
                "maximum_measured_toff_s": max((c.toff_s for c in record.conditions), default=None),
                "adaptive_stop_reason": (decisions[-1]["reason"] if record.acquisition_complete
                                         else record.acquisition_problem()) if decisions else "",
                "evidence": (evidence.get(ref) or {}).get("file", ""), "reason": fit.reason if fit else ""})
    return path
