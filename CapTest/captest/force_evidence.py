"""Atomic trial evidence and stable model identities, independent of Qt."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from .force_export import sanitize
from .array_labels import check_format, labels, reject_obsolete_tree


def digest(value) -> str:
    return hashlib.sha256(json.dumps(sanitize(value), sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def write_json(path, value) -> Path:
    path = Path(path)
    from .array_labels import protect_obsolete
    if value.get("format"):
        protect_obsolete(path, value["format"])
    path.parent.mkdir(parents=True, exist_ok=True)
    body = sanitize(value)
    body.pop("content_sha256", None)
    body["content_sha256"] = digest(body)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(body, handle, indent=2, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return path


def read_json(path) -> dict:
    def refuse(value):
        raise ValueError("non-finite JSON value: " + value)
    with open(path, encoding="utf-8") as handle:
        body = json.load(handle, parse_constant=refuse)
    reject_obsolete_tree(body, Path(path).name)
    expected = body.pop("content_sha256", None)
    if expected != digest(body):
        raise ValueError("trial evidence hash mismatch")
    return body


def replay_trial(path, analysis_index=-1):
    """Replay an original decision offline, using saved marks/models and raw hashes.

    Incomplete/cancelled captures return diagnostic samples and no force trial.
    The original recording and sidecar are never modified.
    """
    from . import capture, force_model as fm, force_calibration as fc, force_zero
    body = read_json(path)
    check_format(body, "captest-force-trial-2", Path(path).name)
    labels(body.get("array_labels"))
    raw = Path(body["raw_file"])
    if not raw.exists():
        raw = Path(path).parent / raw.name
    if body.get("raw_sha256") and hashlib.sha256(raw.read_bytes()).hexdigest() != body["raw_sha256"]:
        raise ValueError("raw capture hash mismatch")
    models = {}
    for m in body["models"].values():
        m = dict(m)
        m["ref"] = tuple(m["ref"])
        if body.get('method','V1')=='V2':
            from pzt_force_engine.boards.testboard_7953.v2 import RouteForceModel,ElectricalParams
            m['params']=ElectricalParams.from_dict(m['params'])
            models[m['ref']]=RouteForceModel(**m)
        else:
            for name in ("d_min", "d_max"):
                if m.get(name) is None:m[name] = float("nan")
            models[m["ref"]] = fm.RouteModel(**m)
    result = capture.replay_file(raw, keep_routes=list(models), span_volts=body["span_volts"])
    if body.get('method','V1')=='V2':
        from .force_timing import V2CaptureTiming
        timing=V2CaptureTiming(result.config,body['timing']['per_adc'])
        result.samples=timing.apply(result.samples,strict=False)
    analyses = body.get("analyses", [])
    if not result.valid or not analyses:
        return body, result, None, models
    saved = analyses[analysis_index]
    force_zero.verify_source(saved.get("unloaded_correction"), Path(path).parent)
    trial_data = saved["trial"]
    marks_data = trial_data.get("marks_s")
    if marks_data is None:
        return body, result, None, models
    marks = fc.Marks(**marks_data)
    applied = saved.get("applied_correction")
    leaks = fm.leakage_from_json(applied, models)
    limits = saved.get("limits", body["limits"])
    backend=backend_from_evidence(body,models,leaks,saved)
    trial = fc.analyze_trial(fc.Capture(result.samples, body["span_volts"]), models, marks,
        trial_data["mass_g"], trial_data["repeat"], polarity=body["polarity"],
        leakage=leaks, window_s=saved.get("window_s", body["window_s"]),
        guard_s=saved.get("guard_s", body["guard_s"]), g=body["g"],
        load_removal_tol=limits["load_removal_fraction"], hold_drift_tol=limits["hold_drift_fraction"],
        position=body.get("contact_position", ""),
        fixed_bias=force_zero.bias_values(saved.get("unloaded_correction")),
        fixed_drift=force_zero.drift_values(saved.get("unloaded_correction")),
        route_polarity=fm.route_signs_from_json(saved.get("route_polarity", body.get("route_polarity"))),
        range_policy=saved.get("range_policy", fc.LEGACY_RANGE_POLICY),backend=backend,
        bias_source=digest(saved["unloaded_correction"]) if saved.get("unloaded_correction") else "")
    guard = body.get("excursion_guard_v")
    if guard is not None and any(v["max_above_vd_v"] > guard for v in trial.ranges.values()):
        trial.accepted = False
        trial.supports_mass = False
        trial.reasons.append("EXCURSION_GUARD: user voltage guard exceeded (not a physical calibration limit)")
    for adc, stats in result.vd_by_adc.items():
        model = next((m for ref, m in models.items() if ref[0] == adc), None)
        if model:
            shift = stats["mean_v"] - (model.v_d if body.get("method","V1")=="V1" else stats["mean_v"])
            if abs(shift) > .003:
                trial.flags.append("VD_SHIFT_ADC%d_%+.1fmV" % (adc, shift * 1e3))
            if stats["std_v"] > .002:
                trial.flags.append("VD_NOISY_ADC%d" % adc)
    trial.reference_kind = trial_data.get("reference_kind", "known_mass")
    trial.model_revision = saved["model_revision"]
    return body, result, trial, models


def _positions(body):
    """Route positions of the recorded package; the center gate applies to position C."""
    routes=(body.get('electrical_package') or {}).get('routes') or []
    return {tuple(r['ref']):r['position'] for r in routes}


def backend_from_evidence(body,models,leaks=None,saved=None):
    from . import force_model as fm
    from .force_method import V1Backend,V2Backend
    saved=saved if saved is not None else (body.get('analyses') or [{}])[-1]
    baselines={tuple(map(int,k.split(':'))):v for k,v in saved.get('baselines',{}).items()}
    if not baselines:
        startup=saved.get('startup') or body.get('startup') or body.get('unloaded_measurement') or {}
        baselines={tuple(map(int,k.split(':'))):v['value'] for k,v in startup.get('baselines',{}).items()}
    return (V2Backend if body.get('method','V1')=='V2' else V1Backend)(models,
        baselines=baselines,gate_threshold=body.get('gate_threshold',0),
        center_gate_threshold=body.get('center_gate_threshold'),positions=_positions(body),span_volts=body['span_volts'],
        polarity=body['polarity'],route_polarity=fm.route_signs_from_json(saved.get('route_polarity',body.get('route_polarity'))),leakage=leaks)


def display_frame(body,models,samples,gain=None):
    from .force_display import DisplayParameters,calculate_frame
    saved=(body.get('analyses') or [{}])[-1]
    startup=saved.get('startup') or body.get('startup')
    if not startup or startup.get('state')!='completed':return None
    from . import capture,force_model as fm
    schedule=body['schedule']
    scan=capture.ScanConfig(tuple(tuple(r) for r in schedule['routes']),schedule['gap_ns'],
        schedule['first_clock_delay_ns'],schedule['lag_us'],schedule['spi_clock_hz'],schedule['vmid_frames'])
    correction=saved.get('applied_correction',body.get('applied_leakage'))
    leaks=fm.leakage_from_json(correction,models)
    backend=backend_from_evidence(body,models,leaks,saved)
    positions={tuple(r['ref']):r['position'] for r in body['electrical_package']['routes']}
    parameters=DisplayParameters(body['group'],models,positions,backend.route_polarity,body['polarity'],
        scan,gain or body['initial_d33_c_per_n'],'initial','saved calibration',saved.get('unloaded_correction'),
        leaks,'included',[],{'span_volts':body['span_volts'],'array_labels':body['array_labels']},
        method=body.get('method','V1'),gate_threshold=body.get('gate_threshold',0),startup=startup,baselines=backend.baselines,
        center_gate_threshold=body.get('center_gate_threshold'))
    return calculate_frame(parameters,samples)
