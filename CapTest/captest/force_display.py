"""Read-only calibration snapshots and continuous relative force recording.

No calibration wizard, automatic rest fit, thresholding or re-zeroing. The same
force_model.accumulate path is used for live views, exports and saved replay.
"""
from __future__ import annotations

from . import array_labels as arrays

from pzt_force_engine.integration.captest_replay import DisplayFrame, ForceAccumulator, calculate_frame

import json
import copy
import csv
import hashlib
import math
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from . import capture, force_model as fm, force_zero, force_export as fx
from . import force_evidence as evidence
from . import force_sources
from .force_calibration import Capture
from pzt_force_engine.boards.testboard_7953.v2 import MODEL_REVISION, FORCE_MODEL_REVISION, TIMING_REVISION, SWITCH_DELAY_REVISION

FORMAT = "captest-force-display-2"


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
    method: str = 'V1'
    gate_threshold: int = 0
    startup: dict | None = None
    timing: dict | None = None
    baselines: dict = field(default_factory=dict)

    def backend(self):
        from .force_method import V1Backend,V2Backend
        factory=V2Backend if self.method=='V2' else V1Backend
        metadata={**self.provenance,'group_id':self.group_id}
        return factory(self.models,positions=self.positions,route_polarity=self.route_polarity,
            polarity=self.polarity,leakage=self.leakage,span_volts=self.provenance['span_volts'],
            gate_threshold=self.gate_threshold,baselines=self.baselines,scan_signature=self.scan.signature(),metadata=metadata)

    def to_json(self):
        return fx.sanitize({"group_id": self.group_id,
            "charge_conversion_model": fm.CHARGE_MODEL if self.method=="V1" else FORCE_MODEL_REVISION,
            "method":self.method,"gate_threshold":self.gate_threshold,"startup":self.startup,"timing":self.timing,
            "baselines":{"%d:%d"%r:v for r,v in self.baselines.items()},
            "basis_hash":self.backend().basis_hash(),
            "revisions":dict(model=MODEL_REVISION,force=FORCE_MODEL_REVISION,timing=TIMING_REVISION,switch_delay=SWITCH_DELAY_REVISION) if self.method=="V2" else {},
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
        method=data["method"]
        expected=fm.CHARGE_MODEL if method=="V1" else FORCE_MODEL_REVISION
        if method not in ("V1","V2") or data.get("charge_conversion_model") != expected:
            raise fm.ModelError("unsupported recorded force calculation model")
        if method=="V2" and data.get("revisions")!=dict(model=MODEL_REVISION,force=FORCE_MODEL_REVISION,timing=TIMING_REVISION,switch_delay=SWITCH_DELAY_REVISION):
            raise fm.ModelError("Obsolete V2 recording revisions; repeat the measurement")
        models = {}
        for key, row in data["models"].items():
            row = dict(row); row['ref']=_ref(key)
            if method=='V2':
                from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams,RouteForceModel
                row['params']=ElectricalParams.from_dict(row['params'])
                models[_ref(key)]=RouteForceModel(**row)
            else:
                for name in ('d_min','d_max'):
                    if row.get(name) is None:row[name]=float('nan')
                models[_ref(key)]=fm.RouteModel(**row)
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
            data["correction_status"], data.get("notes", []), data.get("provenance", {}),
            method,data["gate_threshold"],data.get("startup"),data.get("timing"),
            {_ref(k):v for k,v in data.get("baselines",{}).items()})


@dataclass
class V2DisplayParameters(DisplayParameters):
    method: str = 'V2'


def parameters_from_calibration(inputs, group_map, group_id, settings, *, controller=None,
                                current_d33=None, fallback_lag=1500):
    """Freeze a package's current settings without mutating calibration or input files.

    A qualified unloaded correction and the off-state predictor it used are one
    snapshot. Without that correction, both empirical drift and off leakage are
    off (the explicitly requested uncompensated display mode).
    """
    if inputs.data["array_labels"] != arrays.labels(settings.array_labels):
        raise fm.ModelError("Array labels differ from the selected electrical inputs")
    models = inputs.route_models(group_id)
    electrical_hash = inputs.electrical_hash(group_id)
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
        {"array_labels": inputs.data["array_labels"], **arrays.entry_identity(inputs.data["array_labels"], group.array),
         "electrical_manifest_sha256": electrical_hash, "layout_hash": group_map.layout_hash,
         "board": {k: inputs.data["provenance"].get(k) for k in ("board_type", "board_instance", "origin")},
         "source_file": str(inputs.source_path) if inputs.source_path else None,
         "calibration_signature": source_signature, "span_volts": settings.vref,
         **force_sources.measurement_provenance(inputs, group_id),
         "force_tested_at": state.get("tested_at")})








class ForceDisplaySession:
    def __init__(self,parameters,client,directory,*,simulated=False,mode='display_start',startup_settings=None,drift_fit=None):
        from .force_startup import StartupSettings
        self.simulated,self.mode=simulated,mode
        self.parameters=copy.deepcopy(parameters)
        self.parameters.startup=None;self.parameters.baselines={}
        self.parameters.drift=copy.deepcopy(drift_fit)
        self.parameters.correction_status='included' if drift_fit else 'none'
        self.backend=self.parameters.backend()
        self.startup_settings=startup_settings or StartupSettings()
        self.startup=self.backend.startup(mode,gain=parameters.d33,gain_source=parameters.gain_source,settings=self.startup_settings)
        self.timing=None
        directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
        self.stem=directory/(parameters.group_id+'_'+time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'_'+uuid.uuid4().hex[:6])
        self._pending_samples=[];self.accumulator=ForceAccumulator(self.parameters)
        self.capture=capture.CaptureSession(client,parameters.scan,list(parameters.models),record_path=self.stem.with_suffix('.cap'),
            span_volts=parameters.provenance['span_volts'],meta={'purpose':mode,'array_labels':parameters.provenance['array_labels'],
                'parameters':self.parameters.to_json()},background_read=not simulated,prefer_filtered=True,
            include_sweep_boundary=True,on_samples=self._pending_samples.append,poll_timeout=.01,
            max_chunks_per_poll=32 if simulated else 512,poll_budget_s=.02)
        self.frame=DisplayFrame(np.zeros(0),np.zeros(0),{},[])
        self.result=None;self.error='';self._last_view=0.;self.saved_path=None;self.status='Settling — do not touch the sensors'
        self.force_started=False
        self.drift_fit_age_s=None

    def start(self,max_sweeps=0):
        if self.parameters.drift and self.parameters.drift.get('completed_wall_time_s'):
            self.drift_fit_age_s=max(0.,time.time()-self.parameters.drift['completed_wall_time_s'])
        if self.parameters.method=='V2':
            from .force_timing import V2CaptureTiming
            self.timing=V2CaptureTiming.measure(self.capture.client,self.parameters.scan,self.parameters.models)
            self.parameters.timing=self.timing.block
            self.capture._record_meta['parameters']=self.parameters.to_json()
        self.capture.start(max_sweeps=max_sweeps)

    def _consume(self):
        if not self._pending_samples:return
        batches=self._pending_samples;combined={r:{k:np.concatenate([b[r][k] for b in batches]) for k in batches[0][r]} for r in batches[0]}
        self._pending_samples.clear()
        if self.timing:
            combined=self.timing.apply(combined)
            for warning in self.timing.validate(self.parameters.models,combined):
                if warning not in self.parameters.notes:self.parameters.notes.append(warning)
        if self.force_started:
            self.accumulator.append(combined);return
        record=self.startup.feed(combined)
        self.parameters.startup=copy.deepcopy(record)
        if record.get('state')=='completed':
            self.parameters.baselines=dict(self.startup.baselines)
            self.parameters.timing=self.timing.block if self.timing else None
            if self.parameters.drift:
                from .force_startup import drift_key
                if self.parameters.drift.get('drift_key')!=drift_key(self.backend,self.parameters.d33,self.parameters.gain_source):
                    self.parameters.drift=None;self.parameters.correction_status='none'
                    self.parameters.notes.append('Session drift fit does not match the current basis, gain or scan')
            if self.mode=='display_start':
                self.accumulator=ForceAccumulator(self.parameters)
                self.accumulator.append(self.startup.samples)
                self.force_started=True
                self.status='Force from t0 %.6f s'%record['t0']
            else:self.status='Drift fit complete'
        elif record.get('state')!='running':
            self.error=record.get('reason','Start-up failed')
        else:self.status=('Fitting drift' if 't0' in record else 'Settling — do not touch the sensors')

    def tick(self):
        self.capture.poll();self._consume()
        if self.capture.assembler.problems:
            self.error='; '.join(str(p) for p in self.capture.assembler.problems)
            self.frame=self.accumulator.frame(full=True);return False
        now=time.monotonic()
        if now-self._last_view>=.25 or not self.capture.running:
            self.frame=self.accumulator.frame();self._last_view=now
        return self.capture.running and not self.error and not(self.mode=='drift_fit' and self.startup.record['state']=='completed')

    def finish(self):
        self.result=self.capture.stop()
        if self.timing:self.result.samples=self.timing.apply(self.result.samples,strict=False)
        if not self.error:self._consume()
        if self.startup.record['state']=='running':self.startup.cancel()
        if self.mode=='drift_fit' and self.startup.record['state']=='completed':
            self.startup.record.setdefault('completed_wall_time_s',time.time())
        self.parameters.startup=copy.deepcopy(self.startup.record)
        self.parameters.startup.update(raw_reference=self.result.raw_file,raw_sha256=self.result.raw_sha256)
        if not self.result.valid:self.error='; '.join(self.result.reasons())
        self.frame=self.accumulator.frame(full=True)
        self.saved_path=save_recording(self,self.stem.with_suffix('.force.json'))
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
    samples_path = stem.with_name(stem.name + ".npz")
    if samples_path.exists():
        raise fm.ModelError("the destination samples already exist; choose a new recording name")
    Capture(session.result.samples, session.parameters.provenance["span_volts"], str(raw_target),
            session.parameters.provenance["array_labels"]).save(samples_path)
    csv_path = stem.with_name(stem.name + ".csv")
    frame = session.frame
    names = list(session.parameters.models)
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        handle.write("# array_labels: " + json.dumps(session.parameters.provenance["array_labels"], sort_keys=True) + "\n")
        writer = csv.writer(handle)
        writer.writerow(["device_time_s", "total_force_n", *[session.parameters.positions[r]+"_force_n" for r in names],
                         "total_drift_n",*[session.parameters.positions[r]+"_drift_n" for r in names]])
        if len(frame.t):
            values = []
            for ref in names:
                t, y = frame.channels[ref]
                ix = np.searchsorted(t, frame.t, side="right")-1
                values.append(np.where(ix >= 0, y[np.maximum(ix,0)], 0.))
            np.testing.assert_allclose(np.sum(values, axis=0), frame.force, atol=1e-10, rtol=1e-10)
            drift_values=[]
            for ref in names:
                t,y=frame.drift_channels[ref];ix=np.searchsorted(t,frame.t,side='right')-1
                drift_values.append(np.where(ix>=0,y[np.maximum(ix,0)],0.))
            writer.writerows(zip(frame.t,frame.force,*values,frame.drift_force,*drift_values))
    body = {"format": FORMAT, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "parameters": session.parameters.to_json(), "capture_valid": session.result.valid,
        "method":session.parameters.method,"gate_threshold":session.parameters.gate_threshold,
        "display_start":session.parameters.startup,"drift_fit":session.parameters.drift,
        "drift_fit_age_s":session.drift_fit_age_s,
        "timing":session.parameters.timing,"zeroed_counts":frame.zeroed_counts,
        "equivalent_1ch_rate_n_per_s":session.backend.equivalent_rates(session.startup.samples,session.parameters.d33)
            if session.parameters.baselines else {},
        "rebase_delta_v":{'%d:%d'%r:session.parameters.baselines[r]-row['baseline_v']
            for r in session.parameters.models for row in [session.parameters.drift['routes']['%d:%d'%r]]}
            if session.parameters.method=='V2' and session.parameters.drift else {},
        "force_valid": not bool(session.error),
        "capture_problems": session.result.reasons(), "error": session.error,
        "force_warnings": frame.warnings, "sweeps": session.result.sweeps,
        "duration_s": session.result.duration_s, "stream_config": session.result.config.to_json(),
        "relative_zero": "saved final-sweep seeds; first seed-to-after-t0 transition counted in full",
        "display_end_s": float(frame.t[-1]) if len(frame.t) else None,
        "raw_capture": _file_entry(raw_target) if raw_target.exists() else None,
        "samples": _file_entry(samples_path), "csv": _file_entry(csv_path)}
    arrays.stamp(body, session.parameters.provenance["array_labels"], int(session.parameters.group_id[1]))
    evidence.write_json(target, body)
    return target


def load_recording(path):
    path = Path(path)
    body = evidence.read_json(path)
    arrays.reject_obsolete_tree(body, path.name, error=fm.ModelError)
    arrays.check_format(body, FORMAT, path.name, error=fm.ModelError)
    arrays.labels(body.get("array_labels"))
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
