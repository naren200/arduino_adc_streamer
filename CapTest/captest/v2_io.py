"""v2_test storage: raw records, the session file, analysis revisions, parameter files and exports.

Layout under the board results root (``CapTest/Results/<board>/v2_test/``)::

    <date>/<time>_session/session.json          captest-7953-v2-session-2
    <date>/<time>_session/records/<name>.json   captest-7953-v2-record-2 (lossless raw chunks)
    <date>/<time>_session/export/...            CSV and plot exports

A record file keeps the exact CV chunks (hex), the info line, the firmware's switch-timing
characterisation (``switch_timing``, capv2timing) and the firmware version, so every analysis can
be reproduced offline with the same timing information. Earlier formats, old interval
names and earlier model/timing revisions are obsolete and refused without modifying the files.
Parameter files use the engine's schema 2 and are written atomically.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import tempfile
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from pzt_force_engine.boards.testboard_7953.v2 import sensor_params as v2params
from pzt_force_engine.boards.testboard_7953.v2.forward import MODEL_REVISION, ElectricalParams
from pzt_force_engine.boards.testboard_7953.v2.switch_delay import SWITCH_DELAY_REVISION
from pzt_force_engine.boards.testboard_7953.v2.timing import SWITCH_EDGE_CONVENTION, TIMING_REVISION

from . import array_labels as arrays
from . import v2_protocol
from . import v2_test as vt
from . import v2_metadata

SESSION_FORMAT = "captest-7953-v2-session-2"
RECORD_FORMAT = "captest-7953-v2-record-2"
SCHEMA_VERSION = 2


class V2IoError(Exception):
    pass


def _clean(value):
    """JSON-safe copy (NaN/inf -> None, numpy -> Python)."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_clean(v) for v in value.tolist()]
    if isinstance(value, (np.floating, float)):
        value = float(value)
        return value if math.isfinite(value) else None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    return value


def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    if path.exists() and path.suffix == ".json":
        doc = json.loads(text)
        if doc.get("format"):
            arrays.protect_obsolete(path, doc["format"])
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def session_folder(board_id: str, when: datetime) -> Path:
    folder = vt.output_root(board_id) / when.strftime("%Y-%m-%d") / (when.strftime("%H%M%S") + "_session")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# ------------------------------------------------------------------------------- records

def record_name(t: "vt.V2Transient") -> str:
    return vt.safe_name("A%dCH%d_%s_r%d_a%d_%s" % (t.route[0], t.route[1], t.condition.ident, t.repeat + 1,
                                                   t.attempt, t.purpose))


def record_document(t: "vt.V2Transient") -> dict:
    r = t.record
    a = t.analysis
    cond = t.condition
    sclk = {"spi_hz_requested": cond.spi_hz, "spi_hz_command": cond.command_spi_hz,
            "spi_hz_set_on_board": r.spi_clock_hz, "spi_hz_actual": cond.actual_spi_hz,
            "spi_divider": vt.protocol.spi_divider(cond.spi_hz),
            "first_clock_delay_ns_sent": r.first_clock_delay_ns,
            "cs_to_first_rising_s": a.switch.cs_to_first_rising_s if a and a.switch else None,
            "sclk_high_fraction": t.sclk_high_fraction, "delta_mux_s": a.delta_mux_s if a else None,
            "switch_edge": SWITCH_EDGE_CONVENTION, "spi_mode": 0, "timing_revision": TIMING_REVISION,
            "switch_delay_revision": SWITCH_DELAY_REVISION,
            "timing_method": a.switch.method if a and a.switch else None,
            "timestamp_to_cs_offset_s": vt.TIMESTAMP_TO_CS_OFFSET_S,
            "timestamp_note": "cycle counter read a constant few tens of ns after the CS fall; cancels in periods"}
    doc = {
        "format": RECORD_FORMAT, "schema_version": SCHEMA_VERSION, "analysis_revision": vt.ANALYSIS_REVISION,
        "acquired_at_range": v2_metadata.acquisition_range(t), "board_backend_version": "v2",
        "voltage_model_revision": MODEL_REVISION,
        "array_labels": arrays.labels(t.array_labels), **arrays.route_identity(t.array_labels, t.route),
        "route": list(t.route), "condition": asdict(cond),
        "purpose": t.purpose, "repeat": t.repeat, "attempt": t.attempt, "superseded": t.superseded,
        "started": t.started.isoformat(timespec="milliseconds"), "vref_v": t.vref,
        "adc_code_denominator": vt.CODE_DENOMINATOR,
        "r_m_ohm": t.r_m_ohm, "r_m_source": t.r_m_source, "rest_s": t.rest_s, "history": t.history,
        "lags": {"lag_m_requested_us": cond.lag_m_us, "lag_l_requested_us": cond.lag_l_us,
                 "lag_m_applied_ns": r.lag_m_ns, "lag_l_applied_ns": r.lag_l_ns, "guard_ns": r.guard_ns,
                 "scenario": cond.scenario},
        "sclk": sclk,
        "firmware": dict(t.firmware),
        "switch_timing": t.switch_timing,
        "timing": vt.timing_report(t) if a is not None else None,
        "header": {"run_id": "0x%08X" % r.run_id, "adc": r.adc, "channel": r.channel, "flags": r.flag_names(),
                   "cpu_hz": r.cpu_hz, "boot_id": "0x%08X" % r.boot_id, "park_frames": r.park_frames,
                   "pattern_frames": r.pattern_frames, "frames": r.n_frames, "tag_errors": r.tag_errors,
                   "timeout_errors": r.timeout_errors, "l_min_cycles": r.l_min_cycles,
                   "l_max_cycles": r.l_max_cycles, "m_min_cycles": r.m_min_cycles,
                   "m_max_cycles": r.m_max_cycles, "max_pause_cycles": r.max_pause_cycles,
                   "block_us": r.block_us, "long_wait_frames": r.long_wait_frames, "layout": r.layout},
        "info_line": t.info_line,
        "chunks_hex": [c.hex() for c in t.chunks],
    }
    if a is not None:
        doc["analysis"] = {
            "flags": a.flags, "lsb_v": a.lsb_v, "v_vmid": a.vmid.as_dict(), "v_vmid_alternation": a.vmid_alternation.as_dict(),
            "v_inf": a.vinf.as_dict(), "settling": a.settling.as_dict(), "startup_span_lsb": a.startup_span_lsb,
            "first_selection_s": a.first_selection_s, "delta_mux_s": a.delta_mux_s,
            "n_sensor_samples": int(len(a.sensor_index)), "n_transitions": a.n_transitions,
            "n_fit_transitions": int(a.fit_mask.sum()), "fit_exclusion": t.exclusion_reason(),
            "fit_window": a.fit_window, "batch_check": a.batch,
            "transitions": {"t_cs_l_s": a.t_cs_l, "t_cs_m_s": a.t_cs_m, "t_l_s": a.t_l, "t_m_s": a.t_m,
                            "timing_ok": a.timing_ok, "link_ok": a.link_ok, "link_reason": a.link_reason,
                            "fit_mask": a.fit_mask, "fit_reason": a.fit_reason},
        }
    return _clean(doc)


def save_record(t: "vt.V2Transient", folder: Path) -> str:
    path = Path(folder) / "records" / (record_name(t) + ".json")
    doc = record_document(t)
    text = json.dumps(doc, indent=None, separators=(",", ":"))
    atomic_write_text(path, text)
    t.path = str(path)
    t.fingerprint = fingerprint(text)
    return str(path)


def load_record(path, setup: "vt.V2TestSetup") -> "vt.V2Transient":
    path = Path(path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    arrays.check_format(doc, RECORD_FORMAT, path.name, error=V2IoError)
    arrays.labels(doc.get("array_labels"))
    if doc.get("analysis_revision") != vt.ANALYSIS_REVISION:
        raise V2IoError("Obsolete: earlier V2 baseline analysis. Repeat the measurement.")
    if doc.get("voltage_model_revision") != MODEL_REVISION or (doc.get("sclk") or {}).get("timing_revision") != TIMING_REVISION:
        raise V2IoError("Obsolete: %s uses an earlier model/timing revision. Repeat the measurement." % path.name)
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise V2IoError("unsupported v2 record schema")
    chunks = [bytes.fromhex(h) for h in doc["chunks_hex"]]
    record = v2_protocol.decode_record(chunks)
    cond = vt.Condition.from_dict(doc["condition"])
    t = vt.make_transient(record, chunks, doc["info_line"], cond, tuple(doc["route"]), doc["purpose"],
                          doc["repeat"], doc["attempt"], datetime.fromisoformat(doc["started"]), doc["vref_v"],
                          doc["r_m_ohm"], doc["r_m_source"], setup, doc.get("rest_s", 0.0), doc.get("history"),
                          switch_timing=doc.get("switch_timing"), firmware=doc.get("firmware"), acquired_at_range=doc["acquired_at_range"],
                          )
    t.array_labels = arrays.labels(doc["array_labels"])
    arrays.check_entry(doc, t.array_labels, arrays.connector_for_adc(t.route[0]))
    t.superseded = bool(doc.get("superseded"))
    t.path = str(path)
    t.fingerprint = fingerprint(path.read_text(encoding="utf-8"))
    return t


# ------------------------------------------------------------------------------- session

def session_document(session: "vt.V2Session") -> dict:
    return _clean({
        "format": SESSION_FORMAT, "schema_version": SCHEMA_VERSION, "analysis_revision": vt.ANALYSIS_REVISION,
        "session_id": session.session_id, "origin": session.origin, "layout_hash": session.layout_hash, "mapping": session.mapping, "board_backend_version": "v2",
        "voltage_model_revision": MODEL_REVISION, "timing_revision": TIMING_REVISION,
        "switch_delay_revision": SWITCH_DELAY_REVISION,
        "created": session.created.isoformat(timespec="seconds"),
        "board": {"board_id": session.board_id, "board_instance": session.board_instance,
                  "firmware": session.firmware, "capability": session.capability,
                  "boot_ids": sorted({"0x%08X" % t.record.boot_id for t in session.transients})},
        "adc": {"bits": 12, "code_denominator": vt.CODE_DENOMINATOR, "vref_v": session.vref},
        "array_labels": arrays.labels(session.array_labels),
        "setup": session.setup.to_dict(),
        "routes": session.routes_info,
        "records": [{"file": os.path.relpath(t.path, session.folder) if t.path else "", "fingerprint": t.fingerprint,
                     "route": list(t.route), **arrays.route_identity(session.array_labels, t.route), "condition": t.condition.ident, "repeat": t.repeat,
                     "attempt": t.attempt, "purpose": t.purpose, "superseded": t.superseded,
                     "flags": t.flags, "fit_exclusion": t.exclusion_reason()} for t in session.transients],
        "analyses": session.analyses,
        "snapshots": [s.as_dict() for s in session.snapshots.values()],
        "loaded": {route: snap.id for route, snap in session.loaded.items()},
        "comparisons": [c.as_dict(session.folder) for c in session.comparisons],
        "notes": session.notes,
    })


def save_session(session: "vt.V2Session") -> str:
    if session.folder is None:
        session.folder = session_folder(session.board_id, session.created)
    path = Path(session.folder) / "session.json"
    atomic_write_text(path, json.dumps(arrays.stamp(session_document(session), session.array_labels), indent=1))
    return str(path)


LATEST_FORMAT = "captest-7953-v2-latest-1"


LATEST_HISTORY_LIMIT = 20


def latest_path(board_instance="", simulated=False):
    suffix = '_sim' if simulated else ''
    return vt.output_root('TestBoard_7953') / ('v2_params_%s_latest%s.json' % (vt.safe_name(board_instance) or 'board',suffix))


def route_document(snap):
    metadata = {k:v for k,v in snap.metadata.items() if k not in ("origin","board_instance","layout_hash","mapping","voltage_span_v")}
    metadata.setdefault('snapshot_id',snap.id)
    return v2params.build_route_entry(*snap.route,snap.params,r_m_source=snap.r_m_source,
        c_pz_origin=snap.c_pz_origin,c_d_origin=snap.c_d_origin,status='+'.join(snap.status) or 'UNKNOWN',
        t_m_range_s=snap.t_m_range_s,t_l_range_s=snap.t_l_range_s,
        spi_hz_range=(min(snap.spi_hz_values),max(snap.spi_hz_values)) if snap.spi_hz_values else None,
        uncertainty={k:v for k,v in snap.uncertainty.items() if v is not None and math.isfinite(v)},extra=metadata)


def _latest_context(board_instance,layout_hash,simulated,span=2.5,mapping=None):
    return dict(board_type='TestBoard_7953',board_instance=board_instance,origin='simulated' if simulated else 'hardware',
                voltage_span_v=span,layout_hash=layout_hash,model_revision_family=MODEL_REVISION,
                mapping=mapping or v2_metadata.context()[1])


def save_latest(session,layout_hash,*,simulated=False):
    path=latest_path(session.board_instance,simulated)
    context=_latest_context(session.board_instance,layout_hash,simulated,session.vref,session.mapping)
    now=v2_metadata.utc();doc=None
    if path.exists():
        doc=json.loads(path.read_text(encoding='utf-8'))
        arrays.check_format(doc,LATEST_FORMAT,path.name,error=V2IoError)
        if any(doc.get(k)!=v for k,v in context.items()):
            archived=path.with_name(path.stem+'_'+datetime.now().strftime('%Y%m%dT%H%M%S%f')+'_archived.json')
            path.rename(archived)
            session.latest_notice='Archived incompatible latest parameters: '+str(archived)
            doc=None
    if doc is None:
        doc=dict(format=LATEST_FORMAT,**context,created=now,updated=now,branches={})
    doc.update(updated=now,array_labels=arrays.labels(session.array_labels),history_limit=LATEST_HISTORY_LIMIT)
    latest={tuple(r['route']):r for r in session.analyses if 'route' in r}
    for connector,label in session.array_labels.items():
        if label is None:continue
        key='%s/%s'%(connector,label)
        branch=doc['branches'].setdefault(key,dict(**arrays.entry_identity(session.array_labels,connector),created=now,last_active=now,routes={}))
        changed=False
        for route,revision in latest.items():
            if arrays.connector_for_adc(route[0])!=int(connector):continue
            name='%d:%d'%route;snap=session.snapshots.get(revision.get('snapshot_id'))
            acquired=(snap.metadata.get('acquired_at_range') if snap else None)
            if acquired is None:
                periods=[v2_metadata.acquisition_range(t) for t in session.route_transients(route)]
                acquired=[min(p[0] for p in periods),max(p[1] for p in periods)] if periods else None
            ident=dict(analysis_id=revision.get('id','unidentified'),session=session.session_id,acquired_at_range=acquired)
            status=(revision.get('fit') or {}).get('status',snap.status if snap else ['FAILED'])
            status=[status] if isinstance(status,str) else list(status)
            try:
                if snap is None or snap.status!=['ACCEPTED'] or snap.mapped_from:
                    raise ValueError('fit is not ACCEPTED' if not snap or not snap.mapped_from else 'mapped parameters require a new fit')
                arrays.check_entry(snap.metadata,session.array_labels,int(connector))
                for field in ("origin","board_instance","layout_hash","voltage_span_v"):
                    if snap.metadata.get(field) != context[field]:
                        raise ValueError("snapshot %s differs from current context" % field)
                record=route_document(snap)
                one=v2params.build_v2_params_record({name:record},board_instance=session.board_instance,
                    voltage_span_v=session.vref,array_labels=session.array_labels,origin=context['origin'],
                    layout_hash=layout_hash,mapping=session.mapping)
                v2params.parse_v2_params(one)
                from pzt_force_engine.boards.testboard_7953.v2.force import validate_span
                validate_span(snap.params,session.vref)
                entry=dict(availability='usable',record=one['routes'][name],status='ACCEPTED',
                           fitted_at=snap.metadata['fitted_at'],**ident)
            except (ValueError,KeyError) as exc:
                entry=dict(availability='failed',reason=str(exc),status_flags=status,
                    failed_at=revision.get('created',v2_metadata.utc(session.created)),**ident)
            holder=branch['routes'].setdefault(name,dict(current=None,history=[]))
            if holder['current']==entry:continue
            if holder['current'] is not None:
                holder['history']=(holder['history']+[holder['current']])[-LATEST_HISTORY_LIMIT:]
            holder['current']=entry;changed=True
        if changed:branch['last_active']=now
    atomic_write_text(path,json.dumps(_clean(doc),indent=1))
    session.latest_error=''
    return path


def load_latest(array_labels,board_instance,layout_hash,*,simulated=False,voltage_span_v=2.5,mapping=None):
    path=latest_path(board_instance,simulated)
    if not path.exists():return {}
    doc=json.loads(path.read_text(encoding='utf-8'))
    arrays.check_format(doc,LATEST_FORMAT,path.name,error=V2IoError)
    context=_latest_context(board_instance,layout_hash,simulated,voltage_span_v,mapping)
    if any(doc.get(k)!=v for k,v in context.items()):return {}
    result={}
    for connector,label in arrays.labels(array_labels).items():
        branch=doc['branches'].get('%s/%s'%(connector,label),{})
        for name,holder in branch.get('routes',{}).items():
            result[name]=holder['current']
    return result


def load_session(path) -> "vt.V2Session":
    """Offline replay: decode every saved record again and restore revisions and snapshots."""
    path = Path(path)
    if path.is_dir():
        path = path / "session.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    arrays.check_format(doc, SESSION_FORMAT, path.name, error=V2IoError)
    arrays.labels(doc.get("array_labels"))
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise V2IoError("%s is not a v2_test session (format %r)" % (path.name, doc.get("format")))
    if doc.get("board_backend_version") != "v2":
        raise V2IoError("session is not a v2 backend session")
    if doc.get("voltage_model_revision") != MODEL_REVISION or doc.get("timing_revision") != TIMING_REVISION:
        raise V2IoError("Obsolete: %s uses an earlier model/timing revision. Repeat the measurement." % path.name)
    if doc.get("analysis_revision") != vt.ANALYSIS_REVISION:
        raise V2IoError("Obsolete: earlier V2 baseline analysis. Repeat the measurement.")
    setup = vt.V2TestSetup.from_dict(doc["setup"])
    board = doc.get("board", {})
    session = vt.V2Session(board.get("board_id", "TestBoard_7953"), float(doc["adc"]["vref_v"]), setup,
                           created=datetime.fromisoformat(doc["created"]), folder=path.parent,
                           board_instance=board.get("board_instance", ""), firmware=board.get("firmware", {}),
                           capability=board.get("capability", {}), array_labels=doc["array_labels"],
                           origin=doc["origin"],layout_hash=doc["layout_hash"],mapping=doc["mapping"])
    session.session_id=doc["session_id"]
    session.routes_info = doc.get("routes", {})
    for entry in doc.get("records", []):
        file = path.parent / entry["file"]
        t = load_record(file, setup)
        if entry.get("fingerprint") and t.fingerprint != entry["fingerprint"]:
            session.notes.append("record %s changed since it was saved (fingerprint)" % entry["file"])
        session.transients.append(t)
    session.analyses = list(doc.get("analyses", []))
    for item in doc.get("snapshots", []):
        snap = vt.ParamSnapshot.from_dict(item)
        session.snapshots[snap.id] = snap
    for revision in session.analyses:
        if revision.get("kind") == "shared_cd" and revision.get("shared"):
            session.shared_cd[int(revision["adc"])] = revision["shared"]
    for route_key, snap_id in (doc.get("loaded") or {}).items():
        snap = session.snapshots.get(snap_id)
        if snap is not None and "%d:%d" % tuple(snap.route) == route_key:
            session.loaded[route_key] = snap
    by_path = {os.path.normcase(os.path.abspath(t.path)): t for t in session.transients}
    for item in doc.get("comparisons", []):
        t = by_path.get(os.path.normcase(os.path.abspath(path.parent / item["record"])))
        snap = session.snapshots.get(item["snapshot_id"])
        if t is not None and snap is not None:
            session.comparisons.append(vt.compare_transient(t, snap, item_id=item["id"],
                                                            created=item.get("created", "")))
    session.notes.extend(doc.get("notes", []))
    return session


# ------------------------------------------------------------------------- parameters

def save_parameters(path,snapshots,*,board_instance='',vref=2.5,notes='',array_labels=None,
                    origin=None,layout_hash=None,mapping=None):
    if not snapshots:raise V2IoError('No parameter snapshots selected')
    metadata=snapshots[0].metadata
    array_labels=arrays.labels(array_labels or metadata.get('array_labels') or {'1':None,'2':None})
    default_layout,default_mapping=v2_metadata.context()
    layout_hash=layout_hash or metadata.get('layout_hash') or default_layout
    mapping=mapping or metadata.get('mapping') or default_mapping
    routes={}
    for snap in snapshots:
        if snap.metadata.get('array_label') is not None:
            arrays.check_entry(snap.metadata,array_labels,arrays.connector_for_adc(snap.route[0]))
        routes['%d:%d'%snap.route]=route_document(snap)
    record=v2params.build_v2_params_record(routes,board_instance=board_instance or metadata.get('board_instance',''),
        voltage_span_v=vref,revision=fingerprint(json.dumps(sorted(routes))),array_labels=array_labels,
        created=v2_metadata.utc(),notes=notes,origin=origin or metadata.get('origin','hardware'),
        layout_hash=layout_hash,mapping=mapping)
    return v2params.save_v2_params(path,record)


def load_parameters(path) -> v2params.V2SensorParams:
    return v2params.load_v2_params(path)


# ----------------------------------------------------------------------------- exports

def samples_csv_text(t: "vt.V2Transient", params: Optional[ElectricalParams] = None) -> str:
    """Every recorded frame with its role, plus predictions when parameters are given."""
    from . import v2_fit

    a = t.analysis
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["frame", "t_s", "role", "tag", "code", "volts", "one_step_v", "recursive_v", "residual_v",
                     "t_l_s", "t_m_s", "in_fit_window", "excluded_reason", "fit_sample",
                     "connector", "array_label", "array_1_label", "array_2_label"])
    roles = np.full(len(a.times_s), "", dtype=object)
    roles[:t.record.park_frames] = "vmid_pre_switch"
    roles[t.record.park_frames:t.record.park_frames + vt.LEAD] = "pipeline_vmid"
    roles[a.sensor_index] = "sensor"
    roles[a.vmid_index] = "vmid"
    pred = v2_fit.predict_transient(t, params) if params is not None else None
    position = {int(frame): k for k, frame in enumerate(a.sensor_index)}
    fit_samples = set(int(k) for k in a.fit_sample_index)
    for i in range(len(a.times_s)):
        row = [i, "%.9f" % a.times_s[i], roles[i], int(a.tags[i]), int(t.record.codes[i]), "%.6f" % a.volts[i]]
        k = position.get(i)
        extra = ["", "", "", "", "", "", "", ""]
        if k is not None:
            if pred is not None and k < len(pred.recursive_v):
                extra[1] = "%.6f" % pred.recursive_v[k]
            if k >= 1:
                j = k - 1
                if pred is not None and math.isfinite(pred.one_step_v[j]):
                    extra[0] = "%.6f" % pred.one_step_v[j]
                    extra[2] = "%.6f" % pred.residual_v[j]
                extra[3] = "%.9g" % a.t_l[j]
                extra[4] = "%.9g" % a.t_m[j]
                extra[5] = int(bool(a.fit_mask[j]))
                extra[6] = a.fit_reason[j]
            extra[7] = int(k in fit_samples)
        identity = arrays.route_identity(t.array_labels, t.route)
        writer.writerow(row + extra + [identity["connector"], identity["array_label"],
                                      t.array_labels["1"], t.array_labels["2"]])
    return out.getvalue()


def summary_csv_text(session: "vt.V2Session") -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["route", "purpose", "condition", "scenario", "spi_hz_actual", "lag_m_us", "lag_l_us", "repeat",
                     "attempt", "superseded", "v_vmid_v", "v_inf_v", "v_inf_sd_v", "settling", "startup_span_lsb",
                     "t_cs_l_mean_s", "t_cs_m_mean_s", "delta_mux_s", "delta_mux_uncertainty_s", "timing_method",
                     "t_l_mean_s", "t_m_mean_s", "batch_check", "n_fit_transitions", "flags", "fit_exclusion",
                     "connector", "array_label", "array_1_label", "array_2_label"])
    for t in session.transients:
        a = t.analysis
        writer.writerow(["%d:%d" % t.route, t.purpose, t.condition.ident, t.condition.scenario,
                         "%.3f" % t.condition.actual_spi_hz, t.condition.lag_m_us, t.condition.lag_l_us,
                         t.repeat + 1, t.attempt, int(t.superseded), "%.6f" % a.v_vmid, "%.6f" % a.v_inf,
                         "%.6g" % a.vinf.sd_v, a.settling.status, "%.1f" % a.startup_span_lsb,
                         "%.9g" % (float(np.mean(a.t_cs_l)) if a.n_transitions else float("nan")),
                         "%.9g" % (float(np.mean(a.t_cs_m)) if a.n_transitions else float("nan")),
                         "%.6g" % a.delta_mux_s, "%.3g" % (a.switch.uncertainty_s if a.switch else float("nan")),
                         a.switch.method if a.switch else "",
                         "%.9g" % (float(np.mean(a.t_l)) if a.n_transitions else float("nan")),
                         "%.9g" % (float(np.mean(a.t_m)) if a.n_transitions else float("nan")),
                         (a.batch or {}).get("status", ""), int(a.fit_mask.sum()), "+".join(a.flags),
                         t.exclusion_reason(), arrays.connector_for_adc(t.route[0]),
                         session.array_labels[str(arrays.connector_for_adc(t.route[0]))],
                         session.array_labels["1"], session.array_labels["2"]])
    return out.getvalue()


def export_session(session: "vt.V2Session", folder: Optional[Path] = None) -> Dict[str, str]:
    """CSV of every record (with the latest parameters of its route) and the session summary."""
    folder = Path(folder) if folder else Path(session.folder) / "export"
    folder.mkdir(parents=True, exist_ok=True)
    paths = {"summary": str(folder / "summary.csv")}
    atomic_write_text(folder / "summary.csv", summary_csv_text(session))
    for t in session.transients:
        snap = session.latest_snapshot(t.route)
        name = record_name(t) + ".csv"
        atomic_write_text(folder / name, samples_csv_text(t, snap.params if snap else None))
        paths[name] = str(folder / name)
    return paths
