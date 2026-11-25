"""v2_test storage: raw records, the session file, analysis revisions, parameter files and exports.

Layout under the board results root (``CapTest/Results/<board>/v2_test/``)::

    <date>/<time>_session/session.json          captest-7953-v2-session-1
    <date>/<time>_session/records/<name>.json   captest-7953-v2-record-1 (lossless raw chunks)
    <date>/<time>_session/export/...            CSV and plot exports

A record file keeps the exact CV chunks (hex), the info line, the firmware's switch-timing
characterisation (``switch_timing``, capv2timing) and the firmware version, so every analysis can
be reproduced offline with the same timing information: ``load_session`` decodes the chunks again
and re-analyses them with the saved setup. A record saved before the current timing revision keeps
its original timing as an identifiable legacy estimate (``V2Transient.legacy_timing``) and is
re-analysed with the current switch-delay estimate; the record file and earlier analysis revisions
are never rewritten. Files written before the T_e -> T_l rename load unchanged. Parameter files use
the engine's v2 schema (``captest-7953-v2-params-1``) and are written atomically.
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

from . import v2_protocol
from . import v2_test as vt

SESSION_FORMAT = "captest-7953-v2-session-1"
RECORD_FORMAT = "captest-7953-v2-record-1"
SCHEMA_VERSION = 1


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
        "format": RECORD_FORMAT, "schema_version": SCHEMA_VERSION, "board_backend_version": "v2",
        "voltage_model_revision": MODEL_REVISION,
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
    if doc.get("format") != RECORD_FORMAT:
        raise V2IoError("%s is not a v2 record" % path.name)
    chunks = [bytes.fromhex(h) for h in doc["chunks_hex"]]
    record = v2_protocol.decode_record(chunks)
    cond = vt.Condition.from_dict(doc["condition"])
    t = vt.make_transient(record, chunks, doc["info_line"], cond, tuple(doc["route"]), doc["purpose"],
                          doc["repeat"], doc["attempt"], datetime.fromisoformat(doc["started"]), doc["vref_v"],
                          doc["r_m_ohm"], doc["r_m_source"], setup, doc.get("rest_s", 0.0), doc.get("history"),
                          switch_timing=doc.get("switch_timing"), firmware=doc.get("firmware"),
                          legacy_timing=legacy_timing(doc))
    t.superseded = bool(doc.get("superseded"))
    t.path = str(path)
    t.fingerprint = fingerprint(path.read_text(encoding="utf-8"))
    return t


def legacy_timing(doc: dict) -> Optional[dict]:
    """The saved timing of a record written before the current timing revision (None when current).
    Kept for provenance; the analysis is recalculated with the current switch-delay estimate."""
    sclk = doc.get("sclk") or {}
    if sclk.get("timing_revision") == TIMING_REVISION:
        return None
    saved = doc.get("analysis") or {}
    fcd = sclk.get("cs_to_first_rising_ns", sclk.get("first_clock_delay_ns_sent"))
    return {"method": "legacy_first_clock_delay", "timing_revision": sclk.get("timing_revision"),
            "cs_to_first_rising_ns": fcd, "delta_mux_s": sclk.get("delta_mux_s", saved.get("delta_mux_s")),
            "sclk_high_fraction": sclk.get("sclk_high_fraction"),
            "saved_analysis_flags": saved.get("flags"), "saved_n_fit_transitions": saved.get("n_fit_transitions"),
            "note": "timing as saved; the analysis was recalculated with the current switch-delay estimate"}


# ------------------------------------------------------------------------------- session

def session_document(session: "vt.V2Session") -> dict:
    return _clean({
        "format": SESSION_FORMAT, "schema_version": SCHEMA_VERSION, "board_backend_version": "v2",
        "voltage_model_revision": MODEL_REVISION, "timing_revision": TIMING_REVISION,
        "switch_delay_revision": SWITCH_DELAY_REVISION,
        "created": session.created.isoformat(timespec="seconds"),
        "board": {"board_id": session.board_id, "board_instance": session.board_instance,
                  "firmware": session.firmware, "capability": session.capability,
                  "boot_ids": sorted({"0x%08X" % t.record.boot_id for t in session.transients})},
        "adc": {"bits": 12, "code_denominator": vt.CODE_DENOMINATOR, "vref_v": session.vref},
        "setup": session.setup.to_dict(),
        "routes": session.routes_info,
        "records": [{"file": os.path.relpath(t.path, session.folder) if t.path else "", "fingerprint": t.fingerprint,
                     "route": list(t.route), "condition": t.condition.ident, "repeat": t.repeat,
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
    atomic_write_text(path, json.dumps(session_document(session), indent=1))
    return str(path)


def load_session(path) -> "vt.V2Session":
    """Offline replay: decode every saved record again and restore revisions and snapshots."""
    path = Path(path)
    if path.is_dir():
        path = path / "session.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("format") != SESSION_FORMAT or doc.get("schema_version") != SCHEMA_VERSION:
        raise V2IoError("%s is not a v2_test session (format %r)" % (path.name, doc.get("format")))
    if doc.get("board_backend_version") != "v2":
        raise V2IoError("session is not a v2 backend session")
    setup = vt.V2TestSetup.from_dict(doc["setup"])
    board = doc.get("board", {})
    session = vt.V2Session(board.get("board_id", "TestBoard_7953"), float(doc["adc"]["vref_v"]), setup,
                           created=datetime.fromisoformat(doc["created"]), folder=path.parent,
                           board_instance=board.get("board_instance", ""), firmware=board.get("firmware", {}),
                           capability=board.get("capability", {}))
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
    if doc.get("timing_revision") != TIMING_REVISION:
        session.notes.append("session saved with timing revision %s; records re-analysed with %s (saved analysis "
                             "revisions kept)" % (doc.get("timing_revision"), TIMING_REVISION))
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

def save_parameters(path, snapshots: List["vt.ParamSnapshot"], *, board_instance: str = "", vref: float = 2.5,
                    notes: str = "") -> v2params.V2SensorParams:
    """Write the selected snapshots as a v2 parameter file (validated, atomic)."""
    routes = {}
    for snap in snapshots:
        name = "%d:%d" % snap.route
        routes[name] = v2params.build_route_entry(
            snap.route[0], snap.route[1], snap.params, r_m_source=snap.r_m_source, c_pz_origin=snap.c_pz_origin,
            c_d_origin=snap.c_d_origin, status="+".join(snap.status) or "UNKNOWN",
            t_m_range_s=snap.t_m_range_s, t_l_range_s=snap.t_l_range_s,
            spi_hz_range=(min(snap.spi_hz_values), max(snap.spi_hz_values)) if snap.spi_hz_values else None,
            uncertainty={k: v for k, v in snap.uncertainty.items() if v is not None and math.isfinite(v)},
            extra={"snapshot_id": snap.id, "source": snap.source, "timing_revision": TIMING_REVISION})
    record = v2params.build_v2_params_record(routes, board_instance=board_instance, voltage_span_v=vref,
                                             revision=fingerprint(json.dumps(sorted(routes))),
                                             created=datetime.now().isoformat(timespec="seconds"), notes=notes)
    return v2params.save_v2_params(path, record)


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
                     "t_l_s", "t_m_s", "in_fit_window", "excluded_reason", "fit_sample"])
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
        writer.writerow(row + extra)
    return out.getvalue()


def summary_csv_text(session: "vt.V2Session") -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["route", "purpose", "condition", "scenario", "spi_hz_actual", "lag_m_us", "lag_l_us", "repeat",
                     "attempt", "superseded", "v_vmid_v", "v_inf_v", "v_inf_sd_v", "settling", "startup_span_lsb",
                     "t_cs_l_mean_s", "t_cs_m_mean_s", "delta_mux_s", "delta_mux_uncertainty_s", "timing_method",
                     "t_l_mean_s", "t_m_mean_s", "batch_check", "n_fit_transitions", "flags", "fit_exclusion"])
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
                         t.exclusion_reason()])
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
