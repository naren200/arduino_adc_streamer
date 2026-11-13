"""Read-only calibration snapshots and continuous relative force recording.

No calibration wizard, automatic rest fit, thresholding or re-zeroing. The same
force_model.accumulate path is used for live views, exports and saved replay.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import math
import shutil
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from . import capture, force_model as fm, force_zero, force_export as fx
from . import force_evidence as evidence
from . import force_sources
from .force_calibration import Capture

FORMAT = "captest-force-display-1"


def _ref(value):
    return tuple(map(int, value.split(":")))


def _leakage_snapshot(snapshot, refs):
    if not snapshot:
        return {}
    if snapshot.get("kind") == "tau_off":
        return {_ref(key): fm.LeakageModel.from_tau_off(row["tau_off_s"], row.get("target_v", 0.),
                    row.get("revision", "")) if row.get("tau_off_s") else fm.NO_LEAKAGE
                for key, row in snapshot["channels"].items()}
    return fm.leakage_from_json(snapshot, refs)


def _saved_scan(state, full_routes, settings, fallback_lag):
    stored = state.get("scan_config")
    if stored:
        cfg = capture.ScanConfig(tuple(tuple(r) for r in stored["routes"]),
            stored["gap_ns"], stored["first_clock_delay_ns"], stored["lag_us"],
            stored["spi_clock_hz"], stored.get("vmid_frames", 1))
        if cfg.routes != full_routes:
            raise fm.ModelError("saved force scan differs from the current sensor mapping")
        return cfg
    # Older phase snapshots retain the complete physical scan signature.
    signature = state.get("capture_signature", "")
    part = next((p for p in signature.split("|") if p.startswith("capture=")), "")
    if part:
        values = dict(item.split("=", 1) for item in part.split(";") if "=" in item)
        cfg = capture.ScanConfig(full_routes, int(values["gap_ns"]), int(values["first_clock_delay_ns"]),
            int(values["lag_us"]), int(values["spi_clock_hz"]), int(values["vmid_frames"]))
        if cfg.signature() != part:
            raise fm.ModelError("saved force scan signature does not match the current mapping")
        return cfg
    return capture.ScanConfig.for_routes(full_routes, gap_ns=settings.gap_ns,
        first_clock_delay_ns=settings.first_clock_delay_ns, lag_us=int(fallback_lag),
        spi_clock_hz=settings.spi_clock_hz)


@dataclass
class DisplayParameters:
    group_id: str
    models: dict
    positions: dict
    route_polarity: dict
    polarity: float
    scan: capture.ScanConfig
    d33: float
    gain_status: str
    gain_source: str
    drift: dict | None
    leakage: dict
    correction_status: str
    notes: list
    provenance: dict

    def to_json(self):
        return fx.sanitize({"group_id": self.group_id,
            "charge_conversion_model": fm.CHARGE_MODEL,
            "models": {"%d:%d" % r: asdict(m) for r, m in self.models.items()},
            "positions": {"%d:%d" % r: p for r, p in self.positions.items()},
            "route_polarity": {"%d:%d" % r: int(s) for r, s in self.route_polarity.items()},
            "polarity": self.polarity, "scan": self.scan.to_json(),
            "d33_c_per_n": self.d33, "gain_status": self.gain_status, "gain_source": self.gain_source,
            "drift": copy.deepcopy(self.drift),
            "leakage": {"%d:%d" % r: m.to_json() for r, m in self.leakage.items()},
            "correction_status": self.correction_status, "notes": self.notes,
            "provenance": self.provenance})

    @classmethod
    def from_json(cls, data):
        if data.get("charge_conversion_model", fm.CHARGE_MODEL) != fm.CHARGE_MODEL:
            raise fm.ModelError("unsupported recorded force calculation model")
        models = {}
        for key, row in data["models"].items():
            row = dict(row); row["ref"] = _ref(key)
            for name in ("d_min", "d_max"):
                if row.get(name) is None:
                    row[name] = float("nan")
            models[_ref(key)] = fm.RouteModel(**row)
        cfg = data["scan"]
        scan = capture.ScanConfig(tuple(tuple(r) for r in cfg["routes"]), cfg["gap_ns"],
            cfg["first_clock_delay_ns"], cfg["lag_us"], cfg["spi_clock_hz"], cfg["vmid_frames"])
        d33 = data["d33_c_per_n"]
        if not math.isfinite(d33) or not d33:
            raise fm.ModelError("recorded d33 must be finite and nonzero")
        return cls(data["group_id"], models, {_ref(k): v for k, v in data["positions"].items()},
            {_ref(k): v for k, v in data["route_polarity"].items()}, data["polarity"], scan,
            d33, data["gain_status"], data["gain_source"], data.get("drift"),
            {_ref(k): fm.LeakageModel.from_json(v) for k, v in data.get("leakage", {}).items()},
            data["correction_status"], data.get("notes", []), data.get("provenance", {}))


def parameters_from_calibration(inputs, group_map, group_id, settings, *, controller=None,
                                current_d33=None, fallback_lag=1500):
    """Freeze a package's current settings without mutating calibration or input files.

    A qualified unloaded correction and the off-state predictor it used are one
    snapshot. Without that correction, both empirical drift and off leakage are
    off (the explicitly requested uncompensated display mode).
    """
    models = inputs.route_models(group_id)
    electrical_hash = inputs.electrical_hash()
    group = group_map.get(group_id)
    signs = inputs.route_polarity(group_id)
    full_routes = capture.ScanConfig.for_routes([r for g in group_map.ordered() for r in g.refs]).routes
    state = copy.deepcopy(inputs.data.get("sensor_params_state", {}).get(group_id, {}))
    notes = []
    active = (controller is not None and controller.group.group_id == group_id and
              controller.forces is inputs and controller._electrical_hash == electrical_hash
              and controller.route_polarity == signs
              and controller.off_leakage_pc_per_s == inputs.off_leakage_pc_per_s(group_id))
    drift, leaks, source_signature = None, {}, ""
    if active:
        scan = copy.deepcopy(controller.scan)
        if current_d33 is None:current_d33 = controller.d33_initial
        candidate = controller.unloaded_correction
        source_signature = controller.signature()
        valid_drift = (candidate and candidate.get("status") == "qualified"
            and candidate.get("signature") == source_signature
            and candidate.get("model_basis") == controller.base_model_revision())
        if valid_drift:
            drift = copy.deepcopy(candidate)
            leaks = copy.deepcopy(controller.leakage_models)
        elif candidate:
            notes.append("The package's unloaded correction is stale; corrections are off.")
    else:
        scan_compatible = True
        try:
            scan = _saved_scan(state, full_routes, settings, fallback_lag)
        except (KeyError, ValueError, TypeError):
            scan = _saved_scan({}, full_routes, settings, fallback_lag)
            scan_compatible = False
            notes.append("Saved scan context is incompatible; using the current scan without drift.")
        if current_d33 is None:current_d33 = state.get("initial_d33_c_per_n") or 600e-12
        source_signature = state.get("capture_signature", "")
        candidate = state.get("unloaded_correction")
        current = (scan_compatible and state.get("electrical_manifest_sha256") == electrical_hash
                   and state.get("route_polarity") == {"%d:%d" % r: v for r, v in signs.items()}
                   and state.get("off_leakage_pc_per_s", 0) == inputs.off_leakage_pc_per_s(group_id))
        if candidate and candidate.get("status") == "qualified" and current and candidate.get("signature") == source_signature:
            drift = copy.deepcopy(candidate)
            leaks = _leakage_snapshot(state.get("leakage"), models)
            if state.get("off_leakage_pc_per_s", 0) and not leaks:
                drift = None
                notes.append("Saved drift lacks the off-leakage model it used; corrections are off.")
        elif candidate:
            notes.append("Saved drift does not match this package's current calibration; corrections are off.")
    mismatch = capture.schedule_mismatches(inputs.data["acquisition"]["signature"], scan)
    if mismatch:
        raise fm.ModelError("force scan does not match electrical inputs: " + "; ".join(mismatch))
    if scan.spi_clock_hz != settings.spi_clock_hz or inputs.data["acquisition"]["voltage_span_v"] != settings.vref:
        raise fm.ModelError("restore the SPI clock and ADC span used in this package's calibration")
    if drift and set(force_zero.bias_values(drift) or {}) != set(models):
        drift = None; notes.append("The unloaded correction is incomplete; corrections are off.")
    if drift and leaks and set(leaks) != set(models):
        drift = None; notes.append("The saved off-leakage model is incomplete; corrections are off.")
    if not drift:
        leaks = {}
        notes.append("No valid unloaded drift: empirical drift and off-time leakage are disabled.")
    gain, gain_status, gain_source = current_d33, "initial", "current initial d33"
    if active and controller.fit is not None and controller._fit_basis == controller._basis():
        gain = controller.fit.d33_eff
        gain_status = "calibrated" if state.get("force_status") == "calibrated" else "provisional"
        gain_source = "current package force fit"
    else:
        entry = inputs.data["force_inputs"]["d33_eff_c_per_n"].get(group_id, {})
        if (entry.get("status") in ("validated", "fitted_provisional")
                and state.get("force_status") not in ("stale", "invalid")
                and fx._finite(entry.get("value")) and entry["value"] != 0
                and entry.get("electrical_manifest_sha256") == electrical_hash
                and entry.get("relative_polarity") == inputs.relative_polarity(group_id)
                and entry.get("off_leakage_pc_per_s", 0) == inputs.off_leakage_pc_per_s(group_id)):
            gain, gain_status, gain_source = entry["value"], ("calibrated" if entry["status"] == "validated" else "provisional"), "saved package force fit"
    if not math.isfinite(gain) or gain == 0:
        raise fm.ModelError("current d33 must be finite and nonzero")
    return DisplayParameters(group_id, copy.deepcopy(models), {r.ref: r.position for r in group.routes},
        copy.deepcopy(signs), -1. if group_map.reverse_polarity else 1., scan, gain, gain_status,
        gain_source, drift, leaks, "included" if drift else "none", notes,
        {"electrical_manifest_sha256": electrical_hash, "layout_hash": group_map.layout_hash,
         "board": {k: inputs.data["provenance"].get(k) for k in ("board_type", "board_instance", "origin")},
         "source_file": str(inputs.source_path) if inputs.source_path else None,
         "calibration_signature": source_signature, "span_volts": settings.vref,
         **force_sources.measurement_provenance(inputs, group_id),
         "force_tested_at": state.get("tested_at")})


@dataclass
class DisplayFrame:
    t: np.ndarray
    force: np.ndarray
    channels: dict
    warnings: list


class ForceAccumulator:
    """Incremental shared-model integration; keep full traces but thin live views."""
    def __init__(self, parameters):
        self.parameters = parameters
        self.previous = {}
        self.route_q = {r: 0. for r in parameters.models}
        self.group_q = 0.
        self.routes = {r: [] for r in parameters.models}
        self.group = []
        self.warnings = set()
        self.count = 0

    def append(self, samples):
        combined = {}
        carry = {}
        for ref,data in samples.items():
            carry[ref] = ref in self.previous
            combined[ref] = {key: np.concatenate((self.previous[ref][key], value))
                             if carry[ref] else np.asarray(value) for key,value in data.items()}
        p = self.parameters
        charge = fm.accumulate(p.models, combined, force_zero.bias_values(p.drift), p.polarity,
                               p.leakage, force_zero.drift_values(p.drift), p.route_polarity)
        times, increments = [], []
        for ref,(t,q) in charge.per_route_q.items():
            skip = 1 if carry[ref] else 0
            inc = np.diff(q, prepend=0.)[skip:]
            tt, qq = t[skip:].copy(), self.route_q[ref] + q[skip:]
            self.route_q[ref] = float(qq[-1])
            self.routes[ref].append((tt,qq))
            times.append(tt);increments.append(inc)
            self.previous[ref] = {key: np.asarray(value)[-1:].copy() for key,value in samples[ref].items()}
            report=fm.range_report(p.models[ref],samples[ref]["volts"],span_volts=p.provenance["span_volts"])
            name=p.positions[ref]
            if report["clipped"]:self.warnings.add(name+": ADC clipping/headroom; force may be incomplete")
            if report["outside_fitted_range"] or report["above_vd_count"]:self.warnings.add(name+": electrical model extrapolation")
        order=np.argsort(np.concatenate(times),kind="stable")
        tt=np.concatenate(times)[order]
        qq=self.group_q+np.cumsum(np.concatenate(increments)[order])
        self.group_q=float(qq[-1]);self.group.append((tt,qq))
        self.count+=1
        if self.count%64==0:
            self.group=self._merge_tail(self.group)
            self.routes={r:self._merge_tail(parts) for r,parts in self.routes.items()}

    @staticmethod
    def _merge_tail(parts):
        # Merge just the newest blocks; no repeated concatenation of all history.
        if len(parts)<64:return parts
        tail=parts[-64:]
        return parts[:-64]+[(np.concatenate([v[0] for v in tail]),np.concatenate([v[1] for v in tail]))]

    @staticmethod
    def _joined(parts,limit=None):
        if not parts:return np.zeros(0),np.zeros(0)
        count=sum(len(v[0]) for v in parts)
        step=max(1,math.ceil(count/limit)) if limit else 1
        times,values=[],[]
        offset=0
        for t,q in parts:
            start=(-offset)%step
            times.append(t[start::step]);values.append(q[start::step]);offset+=len(t)
        # Always retain the newest value in the live view.
        if limit and (count-1)%step:
            times.append(parts[-1][0][-1:]);values.append(parts[-1][1][-1:])
        return np.concatenate(times),np.concatenate(values)

    def frame(self,full=False):
        t,q=self._joined(self.group,None if full else 6000)
        channels={r:self._joined(parts,None if full else 3000) for r,parts in self.routes.items() if parts}
        return DisplayFrame(t,q/self.parameters.d33,
            {r:(tt,qq/self.parameters.d33) for r,(tt,qq) in channels.items()},sorted(self.warnings))


def calculate_frame(parameters, samples):
    if not samples or not any(len(d["t"]) for d in samples.values()):
        return DisplayFrame(np.zeros(0), np.zeros(0), {}, [])
    charge = fm.accumulate(parameters.models, samples, force_zero.bias_values(parameters.drift),
        parameters.polarity, parameters.leakage, force_zero.drift_values(parameters.drift), parameters.route_polarity)
    channels = {ref: (t.copy(), (q-q[0])/parameters.d33) for ref, (t, q) in charge.per_route_q.items()}
    warnings = []
    for ref, data in samples.items():
        report = fm.range_report(parameters.models[ref], data["volts"],
                                 span_volts=parameters.provenance["span_volts"])
        name = parameters.positions[ref]
        if report["clipped"]:
            warnings.append(name + ": ADC clipping/headroom; force may be incomplete")
        if report["outside_fitted_range"] or report["above_vd_count"]:
            warnings.append(name + ": electrical model extrapolation")
    return DisplayFrame(charge.t.copy(), charge.force(parameters.d33), channels, warnings)


class ForceDisplaySession:
    def __init__(self, parameters, client, directory, *, simulated=False):
        self.simulated = simulated
        self.parameters = copy.deepcopy(parameters)
        directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        self.stem = directory / (parameters.group_id + "_" + stamp + "_" + uuid.uuid4().hex[:6])
        self._pending_samples = []
        self.accumulator = ForceAccumulator(self.parameters)
        self.capture = capture.CaptureSession(client, parameters.scan, list(parameters.models),
            record_path=self.stem.with_suffix(".cap"), span_volts=parameters.provenance["span_volts"],
            meta={"purpose": "force_display", "parameters": self.parameters.to_json()},
            background_read=not simulated, prefer_filtered=True, on_samples=self._pending_samples.append,
            poll_timeout=.01, max_chunks_per_poll=32 if simulated else 512, poll_budget_s=.02)
        self.frame = DisplayFrame(np.zeros(0), np.zeros(0), {}, [])
        self.result = None
        self.error = ""
        self._last_view = 0.
        self.saved_path = None

    def start(self,max_sweeps=0):
        self.capture.start(max_sweeps=max_sweeps)

    def _consume(self):
        if not self._pending_samples:return
        batches=self._pending_samples
        combined={r:{key:np.concatenate([batch[r][key] for batch in batches]) for key in batches[0][r]}
                  for r in batches[0]}
        self.accumulator.append(combined)
        self._pending_samples.clear()  # capture owns this list's bound append callback

    def tick(self):
        self.capture.poll()
        self._consume()
        if self.capture.assembler.problems:
            self.error = "; ".join(str(p) for p in self.capture.assembler.problems)
            self.frame = self.accumulator.frame(full=True)
            return False  # freeze the last intact view; never integrate across a gap
        now = time.monotonic()
        if now-self._last_view >= .25 or not self.capture.running:
            self.frame = self.accumulator.frame()
            self._last_view = now
        return self.capture.running

    def finish(self):
        self.result = self.capture.stop()
        if not self.error:self._consume()
        self.frame = self.accumulator.frame(full=True)
        if not self.result.valid:
            self.error = "; ".join(self.result.reasons())
        self.saved_path = save_recording(self, self.stem.with_suffix(".force.json"))
        return self.result


def _file_entry(path):
    path = Path(path)
    return {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def save_recording(session, target):
    """Portable bundle: snapshot JSON, raw capture, raw NPZ, full-resolution CSV.

    The panel adds its PNG preview after this function completes. No calibration
    inputs, drift fit or gain are modified by displaying or saving a run.
    """
    if session.result is None:
        raise fm.ModelError("stop the force display before saving")
    target = Path(target)
    if not target.name.endswith(".force.json"):
        target = target.with_suffix(".force.json")
    if session.saved_path is not None and target.resolve() == Path(session.saved_path).resolve():
        evidence.read_json(target)  # the automatic bundle already exists; the panel can add its PNG
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    stem = target.with_name(target.name[:-len(".force.json")])
    raw = Path(session.result.raw_file) if session.result.raw_file else None
    raw_target = stem.with_name(stem.name + ".cap")
    if raw and raw.exists() and raw.resolve() != raw_target.resolve():
        if raw_target.exists():
            raise fm.ModelError("the destination raw capture already exists; choose a new name")
        shutil.copy2(raw, raw_target)
    elif raw:
        raw_target = raw
    arrays = stem.with_name(stem.name + ".npz")
    if arrays.exists():
        raise fm.ModelError("the destination samples already exist; choose a new recording name")
    Capture(session.result.samples, session.parameters.provenance["span_volts"], str(raw_target)).save(arrays)
    csv_path = stem.with_name(stem.name + ".csv")
    frame = session.frame
    names = list(session.parameters.models)
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["device_time_s", "total_force_n", *[session.parameters.positions[r]+"_force_n" for r in names]])
        if len(frame.t):
            values = []
            for ref in names:
                t, y = frame.channels[ref]
                ix = np.searchsorted(t, frame.t, side="right")-1
                values.append(np.where(ix >= 0, y[np.maximum(ix,0)], 0.))
            np.testing.assert_allclose(np.sum(values, axis=0), frame.force, atol=1e-10, rtol=1e-10)
            writer.writerows(zip(frame.t, frame.force, *values))
    body = {"format": FORMAT, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "parameters": session.parameters.to_json(), "capture_valid": session.result.valid,
        "force_valid": not bool(session.error),
        "capture_problems": session.result.reasons(), "error": session.error,
        "force_warnings": frame.warnings, "sweeps": session.result.sweeps,
        "duration_s": session.result.duration_s, "stream_config": session.result.config.to_json(),
        "relative_zero": "first sample of this recording; no automatic unloaded fit",
        "display_end_s": float(frame.t[-1]) if len(frame.t) else None,
        "raw_capture": _file_entry(raw_target) if raw_target.exists() else None,
        "samples": _file_entry(arrays), "csv": _file_entry(csv_path)}
    evidence.write_json(target, body)
    return target


def load_recording(path):
    path = Path(path)
    body = evidence.read_json(path)
    if body.get("format") != FORMAT:
        raise fm.ModelError("not a CapTest force-display recording")
    parameters = DisplayParameters.from_json(body["parameters"])
    entry = body["samples"]
    if Path(entry["file"]).name != entry["file"]:
        raise fm.ModelError("recording samples must be beside the recording JSON")
    samples = Capture.load(path.parent / entry["file"], entry["sha256"]).samples
    end = body.get("display_end_s")
    if not body.get("force_valid",body["capture_valid"]):
        # Reopen only the displayed intact prefix, not the tail across the fault.
        samples = {r: {k: np.asarray(v)[d["t"] <= end] for k,v in d.items()}
                   for r,d in samples.items()} if end is not None else {}
    frame = calculate_frame(parameters, samples)
    return parameters, frame, body
