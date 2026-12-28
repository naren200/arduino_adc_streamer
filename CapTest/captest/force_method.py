"""Charge-domain interface shared by calibration, drift, polarity and display.

V1 delegates to the pinned engine operations without changing their arithmetic.
Noise methods return standard deviations in coulombs; V1 retains its historical
independent-visit approximation for window noise.
"""
from __future__ import annotations

from dataclasses import asdict
import copy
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
                 scan_signature="", gate_threshold=0, baselines=None, metadata=None,
                 center_gate_threshold=None):
        self.models = models
        self.routes = tuple(models)
        self.positions = positions or {}
        self.polarity = polarity
        self.route_polarity = route_polarity or {}
        self.leakage = leakage or {}
        self.span_volts = span_volts
        self.inputs, self.group_id = inputs, group_id
        self.scan_signature, self.gate_threshold = scan_signature, gate_threshold
        # The center sensor (position C) may use its own gate; None means the same as the others.
        self.center_gate_threshold = center_gate_threshold
        self.baselines = dict(baselines or {})
        self.metadata = metadata or {}

    def basis_hash(self):
        electrical = (self.inputs.package_fingerprint(self.group_id) if self.inputs is not None else
                      {str(ref): {k: v for k, v in asdict(model).items()
                                  if not isinstance(v, float) or np.isfinite(v)}
                       for ref, model in self.models.items()})
        basis = {"method": self.method, "electrical": electrical,
                            "polarity": self.polarity,
                            "relative_polarity": {str(r): self.route_polarity.get(r, 1) for r in self.routes},
                            "leakage": {str(r): m.to_json() for r, m in self.leakage.items()},
                            "scan_signature": self.scan_signature, "gate_threshold": self.gate_threshold}
        if self.split_gates:
            basis["center_gate_threshold"] = self.center_gate_threshold
        if self.metadata:
            from .array_labels import connector_for_adc
            c=connector_for_adc(self.routes[0][0])
            basis['context']={k:self.metadata.get(k) for k in ('board','board_instance','origin','layout_hash','group_id')}
            basis['context']['array_label']=(self.metadata.get('array_labels') or {}).get(str(c))
            basis['context']['mapping']={str(r):self.positions.get(r) for r in self.routes}
        return fingerprint(basis)

    CENTER_POSITION = "C"

    @property
    def split_gates(self):
        """True when the center gate differs from the outer gate."""
        return (self.center_gate_threshold is not None
                and self.center_gate_threshold != self.gate_threshold)

    def gate_for(self, ref):
        if self.split_gates and self.positions.get(ref) == self.CENTER_POSITION:
            return self.center_gate_threshold
        return self.gate_threshold

    def route_gates(self):
        return {ref: self.gate_for(ref) for ref in self.routes}

    @property
    def any_gate(self):
        return any(self.route_gates().values())

    def gate_text(self):
        """'4 LSB' for one gate, 'outer 4 / center 2 LSB' when they differ."""
        if self.split_gates:
            return 'outer %d / center %d LSB' % (self.gate_threshold, self.center_gate_threshold)
        return '%d LSB' % self.gate_threshold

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
        return V1Backend(self.models, leakage=self.leakage, span_volts=self.span_volts,
                         gate_threshold=self.gate_threshold, baselines=self.baselines,
                         positions=self.positions, center_gate_threshold=self.center_gate_threshold)

    def accumulate(self, samples, bias=None, polarity=None, leakage=None, drift_rate=None,
                   route_polarity=None):
        charge = fm.accumulate(self.models, samples, bias,
                             self.polarity if polarity is None else polarity,
                             self.leakage if leakage is None else leakage, drift_rate,
                             self.route_polarity if route_polarity is None else route_polarity)
        return self._gate_charge(charge, samples)

    def increments(self, ref, data, baseline=None, drift=None, gate=None):
        r, _ = self.residual(ref, data)
        t = np.asarray(data["t"])
        dq = np.nan_to_num(fm.charge_increment(
            self.models[ref].c_total, fm.apply_bias(r, baseline or 0.),
            float(self.polarity) * self.route_polarity.get(ref, 1.),
            rate_c_per_s=0. if drift is None else drift,
            dt_s=np.diff(t, prepend=t[0]) if len(t) else t), nan=0.)
        if gate is None and self.gate_for(ref):
            gate = self.gate_mask(ref, data)
        return dq if gate is None else np.where(gate, dq, 0.)

    def readiness(self, group_id=None):
        return [] if self.inputs is None else self.inputs.quality_issues(group_id or self.group_id)

    def gate_mask(self, ref, data):
        from pzt_force_engine.integration.force_gate import gate_mask
        return gate_mask(data['volts'], self.baselines.get(ref), self.gate_for(ref),
                         span_volts=self.span_volts)

    def _gate_charge(self, charge, samples):
        from pzt_force_engine.integration.force_gate import apply_gate
        return apply_gate(charge, samples, self.baselines, self.route_gates(), self.span_volts)

    def accumulate_ungated(self, *args, **kwargs):
        backend = copy.copy(self)
        backend.gate_threshold = 0
        backend.center_gate_threshold = None
        return backend.accumulate(*args, **kwargs)

    def gate_report(self, samples):
        report = {}
        for ref, data in samples.items():
            mask = self.gate_mask(ref, data)[1:]
            n = len(mask)
            report['%d:%d' % ref] = dict(zeroed=int(np.count_nonzero(~mask)), transitions=n,
                zeroed_fraction=float(np.mean(~mask)) if n else 0.)
        return report

    def equivalent_rates(self, samples, gain):
        from pzt_force_engine.integration.force_gate import equivalent_1ch_rate
        report = {}
        for ref, data in samples.items():
            if len(data['t']) < 2:
                continue
            baseline = self.baselines[ref]
            dt = np.diff(data['t'])
            if self.method == 'V2':
                from pzt_force_engine.boards.testboard_7953.v2.force import charge_factor, retained_fraction
                p = self.models[ref].params
                tl, tm = np.asarray(data['t_l'])[1:], np.asarray(data['t_m'])[1:]
                a, c = retained_fraction(p, tl, tm, baseline), charge_factor(p, tl, tm, baseline)
            else:
                a = self.retained_fraction(ref, baseline, np.asarray(data['tc'])[1:])
                c = self.models[ref].c_total
            report['%d:%d' % ref] = float(np.median(equivalent_1ch_rate(
                self.gate_for(ref), self.span_volts/4096, a, c, gain, dt)))
        return report

    def drift_increments(self,ref,data,record):
        from .force_startup import drift_increments
        return drift_increments(self,ref,data,record)

    def startup(self, mode, **kwargs):
        from .force_startup import ForceStartup
        return ForceStartup(self, mode, **kwargs)


def as_backend(models, backend=None, **context):
    return backend if backend is not None else V1Backend(models, **context)


class V2Backend(V1Backend):
    """Run baselines are separate from the immutable electrical/calibration basis."""
    method = "V2"

    def __init__(self, models, *, baselines=None, metadata=None, **context):
        super().__init__(models, **context)
        self.baselines = dict(baselines or {})
        self.metadata = metadata or {}
        self.leakage = None
        self._data = {}
        for model in models.values():
            model.validate_span()

    def basis_hash(self):
        from pzt_force_engine.boards.testboard_7953.v2 import MODEL_REVISION, FORCE_MODEL_REVISION, TIMING_REVISION, SWITCH_DELAY_REVISION
        from .array_labels import connector_for_adc
        connector = connector_for_adc(self.routes[0][0])
        metadata = {key: self.metadata.get(key) for key in
                    ("board_instance", "origin", "layout_hash", "voltage_span_v", "group_id")}
        metadata["connector"] = connector
        metadata["array_label"] = (self.metadata.get("array_labels") or {}).get(str(connector))
        metadata["mapping"] = {str(r): self.positions.get(r) for r in self.routes}
        models = {str(r): {"params": m.params.as_dict(), "v_fit_range_v": m.v_fit_range_v,
                           "t_l_range_s": m.t_l_range_s, "t_m_range_s": m.t_m_range_s}
                  for r, m in self.models.items()}
        return fingerprint({"method": self.method, "models": models,
                            "metadata": metadata, "model_revision": MODEL_REVISION,
                            "force_model_revision": FORCE_MODEL_REVISION, "timing_revision": TIMING_REVISION,
                            "switch_delay_revision": SWITCH_DELAY_REVISION, "timing_equivalence": "assumed",
                            "polarity": self.polarity, "route_polarity": {str(r): self.route_polarity.get(r, 1) for r in self.routes},
                            "scan": self.scan_signature, "gate": self.gate_threshold,
                            **({"center_gate": self.center_gate_threshold} if self.split_gates else {})})

    def _visit(self, ref, data, baseline=None):
        from pzt_force_engine.boards.testboard_7953.v2 import force
        if baseline is None:
            baseline = self.baselines.get(ref)
        if baseline is None:
            raise fm.ModelError("V2 requires a frozen per-run baseline")
        self._data[ref] = data
        try:
            return force.route_increments(self.models[ref], data, baseline)
        except ValueError as exc:
            raise fm.ModelError(str(exc)) from exc

    def residual(self, ref, data, baseline=None):
        _, r, _ = self._visit(ref, data, baseline)
        return r, np.isfinite(r)

    def charge_factor(self, ref, data):
        return self._visit(ref, data)[2]

    def charge_scale(self, ref, data=None):
        values = self.charge_factor(ref, data if data is not None else self._data[ref])
        return float(np.nanmean(values))

    def retained_fraction(self, ref, baseline, tc=None, *, t_l=None, t_m=None):
        from pzt_force_engine.boards.testboard_7953.v2.force import retained_fraction
        if t_l is None or t_m is None:
            data = self._data[ref]
            t_l, t_m = np.nanmedian(data["t_l"]), np.nanmedian(data["t_m"])
        return retained_fraction(self.models[ref].params, t_l, t_m, baseline)

    def reference_voltage(self, ref):
        return self.baselines[ref]

    def mean_charge_factor(self, samples):
        return float(np.mean([self.charge_scale(ref, data) for ref, data in samples.items()]))

    def headroom(self, ref, volts):
        from pzt_force_engine.boards.testboard_7953.v2.force import range_report
        model = self.models[ref]
        return range_report(model.params, volts, span_volts=self.span_volts, v_fit_range_v=model.v_fit_range_v)

    def increments(self, ref, data, baseline=None, drift=None, gate=None):
        dq, _, _ = self._visit(ref, data, baseline)
        dq = dq * self.polarity * self.route_polarity.get(ref, 1)
        if drift is not None:
            _, valid = self.residual(ref, data, baseline)
            dt = np.diff(data["t"], prepend=data["t"][0])
            dq -= np.where(valid, drift * dt, 0.)
        if gate is None and self.gate_for(ref):
            gate = self.gate_mask(ref, data)
        return dq if gate is None else np.where(gate, dq, 0.)

    def accumulate(self, samples, bias=None, polarity=None, leakage=None, drift_rate=None, route_polarity=None):
        from pzt_force_engine.boards.testboard_7953.v2.force import accumulate
        charge = accumulate(self.models, samples, self.baselines,
                          polarity=self.polarity if polarity is None else polarity,
                          route_polarity=self.route_polarity if route_polarity is None else route_polarity,
                          drift_rate=drift_rate)
        return self._gate_charge(charge, samples)

    def visit_charge_sd(self, ref, data, window):
        r, valid = self.residual(ref, data)
        products = self.charge_factor(ref, data) * r
        t = np.asarray(data["t"])
        values = products[valid & (t >= window[0]) & (t < window[1])]
        return float(1.4826 * np.median(abs(values - np.median(values))))

    def window_charge_sd(self, ref, data, window, n):
        from pzt_force_engine.boards.testboard_7953.v2.force import window_charge_sd
        r, valid = self.residual(ref, data)
        products = self.charge_factor(ref, data) * r
        t = np.asarray(data["t"])
        return window_charge_sd(products[valid & (t >= window[0]) & (t < window[1])], n)

    def charge_sum(self, ref, residual, data=None, select=None):
        c = self.charge_factor(ref, data)
        return float(np.nansum(c[select] * residual))

    def polarity_noise_bound(self, ref, noise_v, n, n_baseline, span_volts):
        return self.charge_scale(ref) * max(5 * noise_v * np.sqrt(n),
                                           5 * noise_v * n / np.sqrt(max(1, n_baseline)), 3 * span_volts / 4096)

    def unsigned(self):
        return V2Backend(self.models, baselines=self.baselines, metadata=self.metadata, span_volts=self.span_volts,
                         gate_threshold=self.gate_threshold, positions=self.positions,
                         center_gate_threshold=self.center_gate_threshold)


def configure_simulated_capture(client,method):
    """Select opt-in physical simulation; hardware clients are unaffected."""
    device=getattr(getattr(client,'link',None),'device',None)
    scan=getattr(device,'scan',None)
    if scan is not None:scan.force_method=method
