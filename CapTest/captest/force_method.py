"""Charge-domain interface shared by calibration, drift, polarity and display.

V1 delegates to the pinned engine operations without changing their arithmetic.
Noise methods return standard deviations in coulombs; V1 retains its historical
independent-visit approximation for window noise.
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import numpy as np

from . import force_model as fm


def fingerprint(value):
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


class V1Backend:
    method = "V1"

    def __init__(self, models, *, positions=None, polarity=1., route_polarity=None,
                 leakage=None, span_volts=2.5, inputs=None, group_id=None,
                 scan_signature="", gate_threshold=0):
        self.models = models
        self.routes = tuple(models)
        self.positions = positions or {}
        self.polarity = polarity
        self.route_polarity = route_polarity or {}
        self.leakage = leakage or {}
        self.span_volts = span_volts
        self.inputs, self.group_id = inputs, group_id
        self.scan_signature, self.gate_threshold = scan_signature, gate_threshold

    def basis_hash(self):
        electrical = (self.inputs.package_fingerprint(self.group_id) if self.inputs is not None else
                      {str(ref): {k: v for k, v in asdict(model).items()
                                  if not isinstance(v, float) or np.isfinite(v)}
                       for ref, model in self.models.items()})
        return fingerprint({"method": self.method, "electrical": electrical,
                            "polarity": self.polarity,
                            "relative_polarity": {str(r): self.route_polarity.get(r, 1) for r in self.routes},
                            "leakage": {str(r): m.to_json() for r, m in self.leakage.items()},
                            "scan_signature": self.scan_signature, "gate_threshold": self.gate_threshold})

    def residual(self, ref, data, baseline=None):
        result = fm.residuals(self.models[ref], data["volts"], data["tc"],
                              data.get("valid"), data.get("generation"),
                              self.leakage.get(ref, fm.NO_LEAKAGE), data.get("toff"))
        return result, np.isfinite(result)

    def charge_factor(self, ref, data):
        return np.full(len(data["t"]), self.models[ref].c_total, dtype=float)

    def charge_scale(self, ref, data=None):
        return self.models[ref].c_total

    def retained_fraction(self, ref, baseline, tc=0.):
        model = self.models[ref]
        d = model.v_d - baseline
        return np.exp(-np.asarray(tc) / model.tau) * (1 - model.c0 - 2 * model.c1 * d)

    def estimate_bias(self, ref, t, residual, window):
        return fm.estimate_bias(ref, t, residual, window)

    def residual_noise_v(self, ref, data, window):
        residual, valid = self.residual(ref, data)
        t = np.asarray(data["t"])
        values = residual[valid & (t >= window[0]) & (t < window[1])]
        return float(1.4826 * np.median(np.abs(values - np.median(values))))

    def visit_charge_sd(self, ref, data, window):
        return self.models[ref].c_total * self.residual_noise_v(ref, data, window)

    def window_charge_sd(self, ref, data, window, n):
        return self.models[ref].c_total * self.residual_noise_v(ref, data, window) * np.sqrt(n)

    def headroom(self, ref, volts):
        return fm.range_report(self.models[ref], volts, span_volts=self.span_volts)

    def reference_voltage(self, ref):
        return self.models[ref].v_d

    def mean_charge_factor(self, samples):
        return float(np.mean([self.models[r].c_total for r in self.models]))

    def charge_sum(self, ref, residual, data=None, select=None):
        return float(np.nansum(residual) * self.models[ref].c_total)

    def polarity_noise_bound(self, ref, noise_v, n, n_baseline, span_volts):
        return self.models[ref].c_total * max(5 * noise_v * np.sqrt(n),
            5 * noise_v * n / np.sqrt(max(1, n_baseline)), 3 * span_volts / 4096)

    def unsigned(self):
        return V1Backend(self.models, leakage=self.leakage, span_volts=self.span_volts)

    def accumulate(self, samples, bias=None, polarity=None, leakage=None, drift_rate=None,
                   route_polarity=None):
        return fm.accumulate(self.models, samples, bias,
                             self.polarity if polarity is None else polarity,
                             self.leakage if leakage is None else leakage, drift_rate,
                             self.route_polarity if route_polarity is None else route_polarity)

    def increments(self, ref, data, baseline=None, drift=None, gate=None):
        r, _ = self.residual(ref, data)
        t = np.asarray(data["t"])
        dq = np.nan_to_num(fm.charge_increment(
            self.models[ref].c_total, fm.apply_bias(r, baseline or 0.),
            float(self.polarity) * self.route_polarity.get(ref, 1.),
            rate_c_per_s=0. if drift is None else drift,
            dt_s=np.diff(t, prepend=t[0]) if len(t) else t), nan=0.)
        return dq if gate is None else np.where(gate, dq, 0.)

    def readiness(self, group_id=None):
        return [] if self.inputs is None else self.inputs.quality_issues(group_id or self.group_id)


def as_backend(models, backend=None, **context):
    return backend if backend is not None else V1Backend(models, **context)
