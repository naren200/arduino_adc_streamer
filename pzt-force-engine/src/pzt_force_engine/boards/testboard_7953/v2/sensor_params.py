"""Versioned, owned v2 parameter records (``captest-7953-v2-params-2``).

A v2 record holds, per physical route (``"adc:input"``), the physical capacitances C_pz and
C_d of the v2 voltage model, the applied R_l and the board-configured R_m, with where each
value came from. It is unrelated to the v1 compact SensorParams (``captest-sensor-params-2``,
capacitance-proxy model): loading either kind as the other fails with a clear ModelError,
and no field is ever relabelled between them.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Tuple

from .forward import DEFAULT_V_CD_REF_V, MODEL_REVISION, SUPPORTED_MODEL_REVISIONS, ElectricalParams, ModelError
from .timing import TIMING_REVISION
from ..identity import check_format, labels, route_identity, check_entry, connector_for_adc

FORMAT = "captest-7953-v2-params-2"
SCHEMA_VERSION = 2
BACKEND_VERSION = "v2"
BOARD_TYPES = ("TestBoard_7953", "PCB_TestBoard_7953")
ORIGINS = ("fit", "entered", "loaded")
V1_FORMAT = "captest-sensor-params-2"
# Routed sensor inputs per ADC (input 15 is Vmid and never a sensor).
ROUTED_INPUTS = {1: range(0, 10), 2: range(0, 15), 3: range(0, 10), 4: range(0, 15)}


def _number(value, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ModelError("%s must be a number" % name)
    value = float(value)
    if not math.isfinite(value) or (positive and value <= 0):
        raise ModelError("%s must be finite%s" % (name, " and positive" if positive else ""))
    return value


def _range(value, name: str) -> Optional[Tuple[float, float]]:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ModelError("invalid %s" % name)
    low, high = (_number(v, name) for v in value)
    if low > high:
        raise ModelError("reversed %s" % name)
    return low, high


@dataclass(frozen=True)
class V2RouteParams:
    adc: int
    input: int
    electrical: ElectricalParams
    r_m_source: str
    c_pz_origin: str
    c_d_origin: str
    status: str = "UNKNOWN"
    t_m_range_s: Optional[Tuple[float, float]] = None
    t_l_range_s: Optional[Tuple[float, float]] = None
    spi_hz_range: Optional[Tuple[float, float]] = None
    uncertainty: Dict[str, float] = field(default_factory=dict)

    @property
    def route(self) -> str:
        return "%d:%d" % (self.adc, self.input)


@dataclass(frozen=True)
class V2SensorParams:
    snapshot_json: str
    sha256: str
    source_path: Optional[str]
    board_type: str
    board_instance: str
    revision: str
    routes: Tuple[V2RouteParams, ...]
    voltage_span_v: float
    board_backend_version: str = BACKEND_VERSION
    model_revision: str = MODEL_REVISION

    @property
    def fingerprint(self) -> str:
        return self.sha256[:16]

    def route(self, adc: int, input_: int, *, mapped_from: Optional[str] = None) -> V2RouteParams:
        """Parameters of one route. A different route is returned only when the caller names it
        explicitly with ``mapped_from`` (an explicit, recorded parameter mapping)."""
        wanted = mapped_from or "%d:%d" % (adc, input_)
        for route in self.routes:
            if route.route == wanted:
                return route
        raise ModelError("the v2 parameter record has no route %s" % wanted)


def parse_v2_params(record, *, source_path=None) -> V2SensorParams:
    """Validate a v2 record and return an owned, immutable snapshot."""
    if not isinstance(record, dict):
        raise ModelError("v2 parameter record must be a JSON object")
    try:
        data = json.loads(json.dumps(record, allow_nan=False))
    except ValueError as error:
        raise ModelError("v2 parameter record holds non-finite numbers") from error
    fmt = data.get("format")
    if isinstance(fmt, str) and fmt.startswith("captest-sensor-params-"):
        check_format(data, V1_FORMAT, source_path or "SensorParams", error=ModelError)
    elif fmt != V1_FORMAT:
        check_format(data, FORMAT, source_path or "V2 parameters", error=ModelError)
    if fmt == V1_FORMAT:
        raise ModelError("this is a v1 SensorParams record (capacitance-proxy model); "
                         "it cannot be loaded as v2 calibration")
    if fmt != FORMAT or data.get("schema_version") != SCHEMA_VERSION or \
            type(data.get("schema_version")) is not int:
        raise ModelError("unsupported v2 parameter format/schema (%r)" % (fmt,))
    if data.get("board_backend_version") != BACKEND_VERSION:
        raise ModelError("v2 parameters require board_backend_version 'v2'")
    if data.get("voltage_model_revision") == "testboard7953-v2-redistribution-rc-1":
        raise ModelError("Obsolete voltage model; repeat the measurement")
    if data.get("voltage_model_revision") not in SUPPORTED_MODEL_REVISIONS:
        raise ModelError("unsupported voltage model revision %r" % data.get("voltage_model_revision"))
    if data.get("timing_revision") != TIMING_REVISION:
        raise ModelError("Obsolete: earlier timing revision. Repeat the measurement.")
    array_labels = labels(data.get("array_labels"))
    board = data.get("board") or {}
    if board.get("board_type") not in BOARD_TYPES:
        raise ModelError("v2 parameters are not for TestBoard_7953")
    if data.get("adc_bits") != 12:
        raise ModelError("TestBoard_7953 requires 12-bit ADC data")
    span = _number(data.get("voltage_span_v"), "voltage span", positive=True)
    routes = []
    raw_routes = data.get("routes")
    if not isinstance(raw_routes, dict) or not raw_routes:
        raise ModelError("v2 parameter record has no routes")
    for name, item in sorted(raw_routes.items()):
        adc, inp = item.get("adc"), item.get("input")
        if type(adc) is not int or type(inp) is not int or adc not in ROUTED_INPUTS \
                or inp not in ROUTED_INPUTS[adc] or name != "%d:%d" % (adc, inp):
            raise ModelError("route %r is not a routed TestBoard_7953 sensor input" % name)
        check_entry(item, array_labels, connector_for_adc(adc))
        if "t_e_range_s" in item:
            raise ModelError("Obsolete parameter timing names; repeat the measurement")
        origins = (item.get("c_pz_origin"), item.get("c_d_origin"))
        if any(o not in ORIGINS for o in origins):
            raise ModelError("route %s: capacitance origin must be one of %s" % (name, ORIGINS))
        try:
            electrical = ElectricalParams(
                _number(item.get("c_pz_f"), "C_pz", positive=True),
                _number(item.get("c_d_f"), "C_d", positive=True),
                _number(item.get("r_m_ohm"), "R_m", positive=True),
                _number(item.get("r_l_ohm"), "R_l", positive=True),
                _number(item.get("k_cd_per_v"), "k_cd"),
                _number(item.get("v_cd_ref_v"), "V_ref of C_d"))
        except ModelError as error:
            raise ModelError("route %s: %s" % (name, error)) from error
        uncertainty = {str(k): _number(v, "uncertainty " + k) for k, v in (item.get("uncertainty") or {}).items()
                       if v is not None}
        routes.append(V2RouteParams(
            adc, inp, electrical, str(item.get("r_m_source") or "unknown"), origins[0], origins[1],
            str(item.get("status") or "UNKNOWN"), _range(item.get("t_m_range_s"), "T_m range"),
            _range(item.get("t_l_range_s"), "T_l range"),
            _range(item.get("spi_hz_range"), "SPI range"), uncertainty))
    snapshot = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(snapshot.encode()).hexdigest()
    return V2SensorParams(snapshot, digest, str(source_path) if source_path else None,
                          board["board_type"], str(board.get("board_instance") or ""),
                          str(data.get("revision") or digest[:16]), tuple(routes), span)


def build_route_entry(adc: int, input_: int, electrical: ElectricalParams, *, r_m_source: str,
                      c_pz_origin: str, c_d_origin: str, status: str = "UNKNOWN",
                      t_m_range_s=None, t_l_range_s=None, spi_hz_range=None,
                      uncertainty: Optional[Dict[str, float]] = None, extra: Optional[dict] = None) -> dict:
    entry = {"adc": int(adc), "input": int(input_), "c_pz_f": electrical.c_pz_f, "c_d_f": electrical.c_d_f,
             "r_l_ohm": electrical.r_l_ohm, "r_m_ohm": electrical.r_m_ohm,
             "k_cd_per_v": electrical.k_cd_per_v, "v_cd_ref_v": electrical.v_cd_ref_v, "r_m_source": r_m_source,
             "c_pz_origin": c_pz_origin, "c_d_origin": c_d_origin, "status": status,
             "t_m_range_s": list(t_m_range_s) if t_m_range_s else None,
             "t_l_range_s": list(t_l_range_s) if t_l_range_s else None,
             "spi_hz_range": list(spi_hz_range) if spi_hz_range else None,
             "uncertainty": dict(uncertainty or {})}
    entry.update(extra or {})
    return entry


def build_v2_params_record(routes: Dict[str, dict], *, board_instance: str = "", voltage_span_v: float = 2.5,
                           revision: str = "", created: str = "", notes: str = "", array_labels=None) -> dict:
    array_labels = labels(array_labels or {"1": None, "2": None})
    routes = {name: {**entry, **route_identity(array_labels, (entry["adc"], entry["input"]))}
              for name, entry in routes.items()}
    return {"format": FORMAT, "schema_version": SCHEMA_VERSION, "board_backend_version": BACKEND_VERSION,
            "array_labels": array_labels,
            "voltage_model_revision": MODEL_REVISION, "timing_revision": TIMING_REVISION,
            "board": {"board_type": "TestBoard_7953", "board_instance": board_instance},
            "adc_bits": 12, "voltage_span_v": float(voltage_span_v), "revision": revision,
            "created": created, "notes": notes, "routes": routes}


def save_v2_params(path, record: dict) -> V2SensorParams:
    """Validate, then write atomically (temporary file + replace). Returns the parsed snapshot."""
    path = Path(path)
    parsed = parse_v2_params(record, source_path=path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(record, indent=1, allow_nan=False))
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return parsed


def load_v2_params(path) -> V2SensorParams:
    path = Path(path).resolve()
    try:
        record = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as error:
        raise ModelError("%s is not valid JSON: %s" % (path.name, error)) from error
    return parse_v2_params(record, source_path=path)
