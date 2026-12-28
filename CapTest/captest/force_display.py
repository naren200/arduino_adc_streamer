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
from . import force_sources, force_display_timing as rate_timing
from .force_calibration import Capture
from pzt_force_engine.boards.testboard_7953.v2 import MODEL_REVISION, FORCE_MODEL_REVISION, TIMING_REVISION, SWITCH_DELAY_REVISION

FORMAT = "captest-force-display-3"
LIVE_FRAME_INTERVAL_S = .05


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
    center_gate_threshold: int | None = None
    sampling: dict | None = None
    r_l: dict = field(default_factory=dict)
    vinf: dict = field(default_factory=dict)
    measured: dict = field(default_factory=dict)

    def backend(self):
        from .force_method import V1Backend,V2Backend
        factory=V2Backend if self.method=='V2' else V1Backend
        metadata={**self.provenance,'group_id':self.group_id}
        return factory(self.models,positions=self.positions,route_polarity=self.route_polarity,
            polarity=self.polarity,leakage=self.leakage,span_volts=self.provenance['span_volts'],
            gate_threshold=self.gate_threshold,center_gate_threshold=self.center_gate_threshold,
            baselines=self.baselines,scan_signature=self.scan.signature(),metadata=metadata)

    def to_json(self):
        return fx.sanitize({"group_id": self.group_id,
            "charge_conversion_model": fm.CHARGE_MODEL if self.method=="V1" else FORCE_MODEL_REVISION,
            "method":self.method,"gate_threshold":self.gate_threshold,
            "center_gate_threshold":self.center_gate_threshold,"startup":self.startup,"timing":self.timing,
            "sampling":self.sampling,"r_l":self.r_l,"vinf":self.vinf,"measured":self.measured,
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
            {_ref(k):v for k,v in data.get("baselines",{}).items()},data.get("center_gate_threshold"),data["sampling"],data.get("r_l",{}),data.get("vinf",{}),data.get("measured",{}))


@dataclass
class V2DisplayParameters(DisplayParameters):
    method: str = 'V2'


def parameters_from_calibration(inputs, group_map, group_id, settings, *, controller=None,
                                current_d33=None, sampling_rate_hz=rate_timing.DEFAULT_RATE_HZ,
                                spi_clock_hz=20_000_000, gap_ns=200, first_clock_delay_ns=25, partial=False, voltage_only=False):
    """Freeze electrical/gain/off-state parameters; session drift is attached at Start."""
    if inputs.data["array_labels"] != arrays.labels(settings.array_labels):
        raise fm.ModelError("Array labels differ from the selected electrical inputs")
    excluded={}
    if partial:
        from .display_package import models_and_reasons
        models,excluded=models_and_reasons(inputs,group_id)
    else:models = inputs.route_models(group_id)
    electrical_hash = inputs.electrical_hash(group_id)
    group = group_map.get(group_id)
    signs = inputs.route_polarity(group_id)
    state = copy.deepcopy(inputs.data.get("sensor_params_state", {}).get(group_id, {}))
    notes = []
    active = (controller is not None and controller.group.group_id == group_id and
              controller.forces is inputs and controller._electrical_hash == electrical_hash
              and controller.route_polarity == signs
              and controller.off_leakage_pc_per_s == inputs.off_leakage_pc_per_s(group_id))
    drift, leaks, source_signature = None, {}, ""
    method = getattr(inputs, 'method', 'V1')
    if active:
        if current_d33 is None:current_d33 = controller.d33_initial
        source_signature = controller.signature()
        if method == 'V1':leaks = copy.deepcopy(controller.leakage_models)
    else:
        if current_d33 is None:current_d33 = state.get("initial_d33_c_per_n") or 600e-12
        source_signature = state.get("capture_signature", "")
        current = (state.get("electrical_manifest_sha256") == electrical_hash
                   and state.get("route_polarity") == {"%d:%d" % r: v for r, v in signs.items()})
        if method == 'V1' and current:leaks = _leakage_snapshot(state.get("leakage"), models)
        if method == 'V1' and inputs.off_leakage_pc_per_s(group_id) and not leaks:
            from .offstate_compare import sensor_capacitance_from_route
            rows={tuple(r['ref']):r for r in inputs.latest(group_id)['routes']}
            leaks={ref:fm.LeakageModel(kind='constant_current',
                current_c_per_s=inputs.off_leakage_pc_per_s(group_id)*1e-12,
                capacitance_f=sensor_capacitance_from_route(rows[ref]).get('value_f',m.c_total),
                capacitance_source='electrical source') for ref,m in models.items()}
    positions = {r.ref: r.position for r in group.routes}
    schedule = rate_timing.package_timing(inputs, method, spi_clock_hz=spi_clock_hz,
        gap_ns=gap_ns, first_clock_delay_ns=first_clock_delay_ns)
    scan = rate_timing.scan_for_rate(group.refs, sampling_rate_hz, **schedule)
    sampling = rate_timing.prediction(scan, method, sampling_rate_hz)
    if method == 'V2':
        notes.extend(rate_timing.spi_warnings(inputs, models, scan.spi_clock_hz, positions))
        if not voltage_only:notes.extend(rate_timing.validate_v2(scan, models, positions, sampling))
    if method == 'V1':
        mismatch = capture.schedule_mismatches(inputs.data["acquisition"]["signature"], scan)
        if mismatch:raise fm.ModelError("force scan does not match electrical inputs: " + "; ".join(mismatch))
    if inputs.data["acquisition"]["voltage_span_v"] != settings.vref:
        raise fm.ModelError("restore the ADC span used in this package's calibration")
    notes.append("Display drift uses a matching validated display Fit drift measurement.")
    if method == 'V2':notes.extend(inputs.data.get('polarity_warnings',{}).get(group_id, '').splitlines())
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
    factory = V2DisplayParameters if method=='V2' else DisplayParameters
    return factory(group_id, copy.deepcopy(models), {r.ref: r.position for r in group.routes},
        copy.deepcopy(signs), -1. if group_map.reverse_polarity else 1., scan, gain, gain_status,
        gain_source, drift, leaks, "included" if drift else "none", notes,
        {"array_labels": inputs.data["array_labels"], **arrays.entry_identity(inputs.data["array_labels"], group.array),
         "electrical_manifest_sha256": electrical_hash, "layout_hash": group_map.layout_hash,
         "board": {k: inputs.data["provenance"].get(k) for k in ("board_type", "board_instance", "origin")},
         "source_file": str(inputs.source_path) if inputs.source_path else None,
         "calibration_signature": source_signature, "span_volts": settings.vref,
         **force_sources.measurement_provenance(inputs, group_id),
         "force_tested_at": state.get("tested_at"),
         "board_instance":inputs.data["provenance"]["board_instance"],
         "origin":inputs.data["provenance"]["origin"],"voltage_span_v":settings.vref,
         **({'record_metadata':{'%d:%d'%r:copy.deepcopy(inputs._entries['%d:%d'%r]) for r in models}}
            if method=='V2' else {})}, sampling=sampling,
        measured={'%d:%d'%r.ref:dict(measured=r.ref in models,reason=excluded.get('%d:%d'%r.ref,'')) for r in group.routes})








class ForceDisplaySession:
    def __init__(self,parameters,client,directory,*,simulated=False,mode='display_start',startup_settings=None,drift_fit=None,settling_settings=None,baseline_records=None):
        from .force_startup import StartupSettings
        self.simulated,self.mode=simulated,mode
        self.parameters=copy.deepcopy(parameters)
        self.parameters.startup=None;self.parameters.baselines={}
        if mode!='display_start':self.parameters.vinf={}
        if self.parameters.sampling is None:
            period = rate_timing.base_sweep_s(parameters.scan) + parameters.scan.lag_us * 1e-6
            self.parameters.sampling = rate_timing.prediction(parameters.scan, parameters.method, 1 / period)
        self.parameters.sampling['measured_median'] = {}
        if self.parameters.method == 'V2' and mode!='calc_vinf':
            rate_timing.validate_v2(self.parameters.scan, self.parameters.models,
                self.parameters.positions, self.parameters.sampling)
        self.parameters.drift=copy.deepcopy(drift_fit)
        self.parameters.correction_status='included' if drift_fit else 'none'
        self.backend=self.parameters.backend()
        self.startup_settings=startup_settings or StartupSettings()
        self.startup=self.backend.startup('display_start' if mode=='calc_vinf' else mode,gain=parameters.d33,gain_source=parameters.gain_source,settings=self.startup_settings)
        self.timing=None
        self.settler=None
        if mode=='calc_vinf' or settling_settings is not None:
            from .display_baseline import BaselineAcquisition
            if mode=='display_start' and not baseline_records:raise ValueError('Calculate V_inf first')
            self.settler=BaselineAcquisition(self.parameters,settling_settings,
                baseline_records if mode=='display_start' else None)
            self.startup.record['mode']=mode
        directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
        self.stem=directory/(parameters.group_id+'_'+time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'_'+uuid.uuid4().hex[:6])
        self._pending_samples=[];self.accumulator=ForceAccumulator(self.parameters)
        self.capture=capture.CaptureSession(client,parameters.scan,list(parameters.models),record_path=self.stem.with_suffix('.cap'),
            span_volts=parameters.provenance['span_volts'],meta={'purpose':mode,'array_labels':parameters.provenance['array_labels'],
                'parameters':self.parameters.to_json()},background_read=not simulated,prefer_filtered=True,
            include_sweep_boundary=True,on_samples=self._pending_samples.append,poll_timeout=.01,
            max_chunks_per_poll=32 if simulated else 512,poll_budget_s=.02,
            assembly_batch_chunks=1 if simulated else 64)
        self.frame=DisplayFrame(np.zeros(0),np.zeros(0),{},[])
        self.result=None;self.error='';self._last_view=0.;self.saved_path=None;self.status='Settling — do not touch the sensors'
        self.force_started=False
        self.drift_fit_age_s=None

    def start(self,max_sweeps=0):
        if self.simulated:
            from .force_method import configure_simulated_capture
            configure_simulated_capture(self.capture.client,self.parameters.method)
        if self.parameters.drift and self.parameters.drift.get('completed_wall_time_s'):
            self.drift_fit_age_s=max(0.,time.time()-self.parameters.drift['completed_wall_time_s'])
        if self.parameters.method=='V2':
            from .force_timing import V2CaptureTiming
            self.timing=V2CaptureTiming.measure(self.capture.client,self.parameters.scan,self.parameters.models)
            self.parameters.timing=self.timing.block
            self.parameters.sampling=rate_timing.prediction(self.parameters.scan, 'V2',
                self.parameters.sampling['sampling_rate_requested_hz'], self.timing.per_adc)
            for warning in ([] if self.mode=='calc_vinf' else rate_timing.validate_v2(self.parameters.scan, self.parameters.models,
                    self.parameters.positions, self.parameters.sampling)):
                if warning not in self.parameters.notes:self.parameters.notes.append(warning)
            self.capture._record_meta['parameters']=self.parameters.to_json()
        self.capture.start(max_sweeps=max_sweeps)

    def _consume(self, *, finalize=False):
        if finalize and self.mode=='drift_fit':
            self._pending_samples.clear()
            if self.startup.record.get('status')!='ready_to_fit':return
            # Use the assembler's complete arrays once, after the wire is closed.
            record=self.startup.update({r:d for r,d in self.result.samples.items() if r in self.parameters.models})
        else:
            if not self._pending_samples:return
            batches=self._pending_samples;combined={r:{k:np.concatenate([b[r][k] for b in batches]) for k in batches[0][r]} for r in batches[0]}
            self._pending_samples.clear()
            if self.timing:
                combined=self.timing.apply(combined)
                for warning in ([] if self.mode=='calc_vinf' else self.timing.validate(self.parameters.models,combined)):
                    if warning not in self.parameters.notes:self.parameters.notes.append(warning)
            if self.settler is not None and 't0' not in self.startup.record:
                if not self.settler.feed(combined):
                    progress=[]
                    for ref in self.parameters.models:
                        row=self.settler.rows.get('%d:%d'%ref,{})
                        phase=('averaging' if 'settle_s' in row and row.get('status')!='settled' else row.get('status','waiting for windows'))
                        slope=row.get('check',{}).get('slope_lsb_per_s')
                        progress.append(self.parameters.positions[ref]+': '+phase+(' (slope %.3g LSB/s)'%slope if slope is not None else ''))
                    self.status='V_inf %.1f / %g s: %s. Keep sensors unloaded.'%(getattr(self.settler,'last_time_s',0),self.settler.settings.timeout_s,'; '.join(progress))
                    self.startup.record.update(status='settling V_inf',duration_s=getattr(self.settler,'last_time_s',0))
                    self.parameters.startup=copy.deepcopy(self.startup.record);return
                rows=self.settler.rows
                if self.mode!='display_start':
                    from .display_baseline import key_fields
                    for ref in self.parameters.models:
                        rows['%d:%d'%ref].update(key_fields=key_fields(self.parameters,ref),
                            measured_wall_time_s=time.time(),source_kind=self.mode)
                self.parameters.vinf=copy.deepcopy(rows)
                if self.mode=='calc_vinf':
                    self.startup.record.update(state='completed',mode='calc_vinf',status='completed',vinf=copy.deepcopy(rows))
                    self.parameters.startup=copy.deepcopy(self.startup.record);self.status='V_inf measurement complete';return
                failed=[key for key,row in rows.items() if row.get('status')!='settled']
                if self.mode=='display_start' and failed:
                    self.error='V_inf consistency check failed for '+', '.join(failed)+'; Recalc V_inf before Start'
                    self.startup.record.update(state='consistency_failed',status='Recalc V_inf',reason=self.error,vinf=copy.deepcopy(rows))
                    self.parameters.startup=copy.deepcopy(self.startup.record);return
                selected={r:m for r,m in self.parameters.models.items() if rows['%d:%d'%r].get('status')=='settled'}
                if not selected:
                    self.error='No sensor settled; calculate V_inf again'
                    self.startup.record.update(state='timed_out',status='not settled',reason=self.error);return
                for key in failed:self.parameters.measured[key]=dict(measured=False,reason='not settled')
                self.parameters.models=selected;self.backend=self.parameters.backend()
                self.startup=self.backend.startup(self.mode,gain=self.parameters.d33,
                    gain_source=self.parameters.gain_source,settings=self.startup_settings)
                all_samples,_=self.capture.assembler.live_snapshot()
                if self.timing:all_samples=self.timing.apply(all_samples)
                self.startup.samples={r:d for r,d in all_samples.items() if r in selected}
                ends=self.startup._ends();index=int(np.searchsorted(ends,self.settler.checked_end))
                if index>=len(ends):index=len(ends)-1
                baselines={r:rows['%d:%d'%r]['value_v'] for r in selected}
                estimates={'%d:%d'%r:dict(value=baselines[r],se=rows['%d:%d'%r]['se_v'],dropped_fraction=0.) for r in selected}
                if not self.startup._freeze(float(ends[index]),index,baselines,estimates):
                    self.error='Settled V_inf has no valid final-sweep seeds';return
                self.startup.record.update(vinf=copy.deepcopy(rows),hidden_span_s=[0.,float(ends[index])],
                    stored_vinf_used=self.mode=='display_start',baseline_window_s=[self.settler.checked_end-self.settler.settings.window_s,self.settler.checked_end])
                self.parameters.baselines=baselines
                if self.mode=='display_start':self.startup.record.update(state='completed',status='completed')
                record=self.startup.record;self.parameters.startup=copy.deepcopy(record)
                if self.mode=='display_start':
                    self.accumulator=ForceAccumulator(self.parameters);self.accumulator.append(self.startup.samples)
                    self.force_started=True;self.status='Force from checked V_inf; t0 %.6f s'%record['t0'];return
                self.parameters.startup=copy.deepcopy(record);return
            if self.force_started:
                self.accumulator.append(combined);return
            if self.mode=='drift_fit' and 't0' in self.startup.record:
                # Baselines are frozen. The assembler already keeps every raw
                # sample; repeatedly copying the growing history here is wasteful.
                latest=max(float(d.get('sweep_end_s',d['t'])[-1]) for d in combined.values())
                record=self.startup.record
                target=record['t0']+self.startup_settings.fit_duration_s
                record.update(duration_s=latest,
                    status='ready_to_fit' if latest>=target else 'fitting drift')
            else:
                record=self.startup.feed(combined, defer_drift_fit=self.mode=='drift_fit')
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
        elif record.get('status')=='ready_to_fit':
            self.status='Drift data acquired; stopping the capture before calculating the fit'
        else:self.status=('Acquiring drift data' if 't0' in record else 'Settling — do not touch the sensors')

    def tick(self):
        self.capture.poll();self._consume()
        if self.capture.assembler.problems:
            self.error='; '.join(str(p) for p in self.capture.assembler.problems)
            self.frame=self.accumulator.frame(full=True);return False
        now=time.monotonic()
        if now-self._last_view>=LIVE_FRAME_INTERVAL_S or not self.capture.running:
            self.frame=self.accumulator.frame();self._last_view=now
        return self.capture.running and not self.error and not(self.mode=='calc_vinf' and self.settler.done) and not(self.mode=='drift_fit' and self.startup.record.get('status')=='ready_to_fit')

    def finish(self):
        if self.mode=='drift_fit':
            # The fit reads the complete final result, not per-packet tail copies.
            self.capture.assembler.on_samples=None
        self.result=self.capture.stop()
        if self.timing:self.result.samples=self.timing.apply(self.result.samples,strict=False)
        self.parameters.sampling['measured_median']=rate_timing.measured_medians(self.result.samples, self.parameters.method)
        if not self.result.valid:self.error='; '.join(self.result.reasons())
        if not self.error:
            self.status='Calculating drift fit from the stopped capture' if self.mode=='drift_fit' else self.status
            self._consume(finalize=True)
        if self.startup.record['state']=='running':
            self.startup.cancel()
            if self.error:self.startup.record.update(status='capture_error', reason=self.error)
        if self.mode=='drift_fit' and self.startup.record['state']=='completed':
            self.startup.record.setdefault('completed_wall_time_s',time.time())
        self.parameters.startup=copy.deepcopy(self.startup.record)
        self.parameters.startup.update(raw_reference=self.result.raw_file,raw_sha256=self.result.raw_sha256)
        if not self.result.valid:self.error='; '.join(self.result.reasons())
        self.frame=self.accumulator.frame(full=True)
        self.saved_path=save_recording(self,self.stem.with_suffix('.force.json'))
        return self.result


class SettledForceDisplaySession(ForceDisplaySession):
    """Product workflow: every fresh Start requires a stored, physically matching V_inf."""
    def __init__(self,parameters,*args,settling_settings=None,baseline_records=None,**kwargs):
        from .display_baseline import SettlingSettings,key_fields
        if kwargs.get('mode','display_start')=='display_start' and baseline_records is None:
            baseline_records=parameters.vinf
        if kwargs.get('mode','display_start')=='display_start':
            if not baseline_records:raise fm.ModelError('Calculate V_inf first')
            selected={}
            for ref in parameters.models:
                name='%d:%d'%ref;row=baseline_records.get(name,{})
                if row.get('status')!='settled' or row.get('key_fields')!=key_fields(parameters,ref):
                    raise fm.ModelError('Calculate V_inf first: acquisition key differs for '+name)
                if not all(isinstance(row.get(n),(int,float)) and math.isfinite(row[n]) for n in ('value_v','se_v','settle_s','reference_v')):
                    raise fm.ModelError('Invalid V_inf statistics for '+name)
                selected[name]=row
            baseline_records=selected
        requested=(parameters.sampling or {}).get('sampling_rate_requested_hz',
            1/(rate_timing.base_sweep_s(parameters.scan)+parameters.scan.lag_us*1e-6))
        rate_timing.scan_for_rate(parameters.scan.routes,requested,spi_clock_hz=parameters.scan.spi_clock_hz,
            gap_ns=parameters.scan.gap_ns,first_clock_delay_ns=parameters.scan.first_clock_delay_ns)
        super().__init__(parameters,*args,settling_settings=settling_settings or SettlingSettings(),
            baseline_records=baseline_records,**kwargs)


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
    if session.parameters.sampling is None:
        scan = session.parameters.scan
        period = rate_timing.base_sweep_s(scan) + scan.lag_us * 1e-6
        session.parameters.sampling = rate_timing.prediction(scan, session.parameters.method, 1 / period)
    session.parameters.sampling['measured_median'] = rate_timing.measured_medians(session.result.samples, session.parameters.method)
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
    names = list(session.parameters.positions)
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        handle.write("# array_labels: " + json.dumps(session.parameters.provenance["array_labels"], sort_keys=True) + "\n")
        writer = csv.writer(handle)
        writer.writerow(["device_time_s", ('total_force_n_partial' if any(not r.get('measured',True) for r in session.parameters.measured.values()) else 'total_force_n'), *[session.parameters.positions[r]+"_force_n" for r in names],
                         "total_drift_n",*[session.parameters.positions[r]+"_drift_n" for r in names]])
        if len(frame.t):
            values = []
            for ref in names:
                if ref not in frame.channels:
                    values.append(np.full(len(frame.t),np.nan));continue
                t, y = frame.channels[ref]
                ix = np.searchsorted(t, frame.t, side="right")-1
                values.append(np.where(ix >= 0, y[np.maximum(ix,0)], 0.))
            np.testing.assert_allclose(np.nansum(values, axis=0), frame.force, atol=1e-10, rtol=1e-10)
            drift_values=[]
            for ref in names:
                if ref not in frame.drift_channels:
                    drift_values.append(np.full(len(frame.t),np.nan));continue
                t,y=frame.drift_channels[ref];ix=np.searchsorted(t,frame.t,side='right')-1
                drift_values.append(np.where(ix>=0,y[np.maximum(ix,0)],0.))
            for row in zip(frame.t,frame.force,*values,frame.drift_force,*drift_values):
                writer.writerow(['' if isinstance(v,(float,np.floating)) and not np.isfinite(v) else v for v in row])
    body = {"format": FORMAT, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "parameters": session.parameters.to_json(), "capture_valid": session.result.valid,
        "method":session.parameters.method,"gate_threshold":session.parameters.gate_threshold,
        "center_gate_threshold":session.parameters.center_gate_threshold,
        "display_start":session.parameters.startup,"drift_fit":session.parameters.drift,
        "drift_fit_age_s":session.drift_fit_age_s,
        "drift_fit_source":copy.deepcopy((session.parameters.drift or {}).get("source")),
        "timing":session.parameters.timing,"sampling":session.parameters.sampling,"zeroed_counts":frame.zeroed_counts,
        "equivalent_1ch_rate_n_per_s":session.backend.equivalent_rates(session.startup.samples,session.parameters.d33)
            if session.parameters.baselines else {},
        "rebase_delta_v":{'%d:%d'%r:session.parameters.baselines[r]-row['baseline_v']
            for r in session.parameters.models for row in [session.parameters.drift['routes']['%d:%d'%r]]}
            if session.parameters.method=='V2' and session.parameters.drift else {},
        "force_valid": not bool(session.error),
        "capture_problems": session.result.reasons(), "error": session.error,
        "capture_stop": getattr(getattr(session, "capture", None), "stop_diagnostics", {}),
        "force_warnings": frame.warnings, "sweeps": session.result.sweeps,
        "duration_s": session.result.duration_s, "stream_config": session.result.config.to_json(),
        "relative_zero": "saved final-sweep seeds; first seed-to-after-t0 transition counted in full",
        "display_end_s": float(frame.t[-1]) if len(frame.t) else None,
        "raw_capture": _file_entry(raw_target) if raw_target.exists() else None,
        "samples": _file_entry(samples_path), "csv": _file_entry(csv_path)}
    arrays.stamp(body, session.parameters.provenance["array_labels"], int(session.parameters.group_id[1]))
    evidence.write_json(target, body)
    return target


def load_recording(path, *, r_l_values=None):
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
    if r_l_values is not None:
        from .display_rl import apply
        original = parameters
        parameters = apply(parameters, r_l_values)
        if parameters.backend().basis_hash() != original.backend().basis_hash():
            body = copy.deepcopy(body)
            body['replay'] = dict(r_l=parameters.r_l, differs_from_recording=True,
                                  source_unchanged=True, drift_correction='invalidated by R_l change')
    frame = calculate_frame(parameters, samples)
    return parameters, frame, body


def save_replay(source_path,target_path,*,r_l_values=None):
    """Save an explicitly requested replay variant under a new name, preserving its source."""
    from types import SimpleNamespace
    source_path=Path(source_path);target_path=Path(target_path)
    if not target_path.name.endswith('.force.json'):target_path=target_path.with_suffix('.force.json')
    if target_path.exists():raise fm.ModelError('Choose a new name for the replay; source recordings are immutable')
    parameters,frame,body=load_recording(source_path,r_l_values=r_l_values)
    entry=body['samples'];samples=Capture.load(source_path.parent/entry['file'],entry['sha256']).samples
    raw=body.get('raw_capture');raw_path=source_path.parent/raw['file'] if raw else None
    if raw and (Path(raw['file']).name!=raw['file'] or hashlib.sha256(raw_path.read_bytes()).hexdigest()!=raw['sha256']):
        raise fm.ModelError('Recorded raw capture hash mismatch')
    parameters.provenance['replay_source']=dict(file=source_path.name,recording_id=evidence.digest(evidence.read_json(source_path)))
    result=SimpleNamespace(samples=samples,raw_file=str(raw_path) if raw_path else '',valid=body['capture_valid'],
        reasons=lambda:body.get('capture_problems',[]),sweeps=body['sweeps'],duration_s=body['duration_s'],config=parameters.scan)
    session=SimpleNamespace(parameters=parameters,frame=frame,error=body.get('error',''),saved_path=None,
        backend=parameters.backend(),startup=SimpleNamespace(samples=samples),result=result,
        drift_fit_age_s=body.get('drift_fit_age_s') if parameters.drift else None)
    target=save_recording(session,target_path)
    saved=evidence.read_json(target)
    saved['replay']=dict(body.get('replay') or {},source=parameters.provenance['replay_source'],r_l=parameters.r_l)
    evidence.write_json(target,saved)
    return target
