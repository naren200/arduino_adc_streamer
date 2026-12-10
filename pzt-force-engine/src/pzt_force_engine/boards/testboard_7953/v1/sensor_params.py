"""Atomic compact SensorParams reader. Full ForceInputs manifests are not accepted."""

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from .forward import RouteModel, LeakageModel, NO_LEAKAGE, ModelError
from ..identity import check_format, labels, check_entry


@dataclass(frozen=True)
class CalibratedRoute:
    package: str
    array: int
    position: str
    model: RouteModel
    polarity: int
    leakage: LeakageModel
    bias_v: float = 0.0
    charge_rate_c_per_s: float = 0.0
    voltage_range: tuple | None = None
    toff_range: tuple | None = None


@dataclass(frozen=True)
class PackageCalibration:
    package: str
    routes: tuple
    gain_c_per_n: float | None
    capture_signature: str | None
    reasons: tuple
    force_range: tuple | None = None


@dataclass(frozen=True)
class SensorParams:
    snapshot_json: str
    sha256: str
    source_path: str | None
    board_instance: str
    origin: str
    adc_bits: int
    voltage_span_v: float
    packages: tuple
    board_backend_version: str = "v1"

    def source_changed(self):
        if self.source_path is None:
            return False
        try:
            return load_sensor_params(self.source_path).sha256 != self.sha256
        except (OSError, ValueError):
            return True


def _finite(value, name, *, positive=False):
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not math.isfinite(value)
        or (positive and value <= 0)
    ):
        raise ModelError(f"invalid {name}")
    return float(value)


def _domain(value, name):
    if value is None:
        return None
    if len(value) != 2:
        raise ModelError(f"invalid {name}")
    low, high = (_finite(v, name) for v in value)
    if low > high:
        raise ModelError(f"reversed {name}")
    return low, high


def parse_sensor_params(record, *, source_path=None):
    try:
        return _parse_sensor_params(record, source_path=source_path)
    except (KeyError, TypeError, AttributeError, IndexError) as error:
        raise ModelError(f"malformed SensorParams structure: {error}") from error


def _parse_sensor_params(record, *, source_path=None):
    # Round-trip makes an owned snapshot; callers cannot mutate accepted calibration.
    data = json.loads(json.dumps(record, allow_nan=False))
    check_format(data, "captest-sensor-params-2", source_path or "SensorParams", error=ModelError)
    array_labels = labels(data.get("array_labels"))
    if type(data.get("schema_version")) is not int:
        raise ModelError("SensorParams schema_version must be an integer")
    if data.get("format") != "captest-sensor-params-2" or data.get(
        "schema_version"
    ) != 3:
        raise ModelError("unsupported compact SensorParams format/schema")
    schema = data["schema_version"]
    if data.get("board_backend_version", "v1") != "v1":
        raise ModelError("calibration requires a different board backend")
    board = data.get("board", {})
    if board.get("board_type") not in ("TestBoard_7953", "PCB_TestBoard_7953"):
        raise ModelError("SensorParams board is not TestBoard_7953")
    if data.get("charge_conversion_model") != "capacitance_proxy_v1":
        raise ModelError("unsupported charge conversion model")
    if data.get("gain_scope") != "signed_effective_package_gain":
        raise ModelError("SensorParams must use signed package gains")
    if data.get("adc_bits") != 12:
        raise ModelError("TestBoard_7953 requires 12-bit ADC data")
    span = _finite(data.get("voltage_span_v"), "voltage span", positive=True)
    common = data.get("common_polarity")
    if common not in (-1, 1) or isinstance(common, bool):
        raise ModelError("invalid common polarity")
    packages, seen = [], set()
    for gid, group in data.get("groups", {}).items():
        array = group.get("array")
        check_entry(group, array_labels, array)
        if (
            type(array) is not int
            or array not in (1, 2)
            or gid != f"A{array}_{group.get('pzt')}"
        ):
            raise ModelError(f"mismatched package identity: {gid}")
        routes, positions, reasons = [], set(), []
        for channel in group["channels"]:
            check_entry(channel, array_labels, array)
            p, adc, inp = channel["position"], channel["adc"], channel["input"]
            identity = (array, adc, inp)
            if p not in ("C", "L", "R", "T", "B") or p in positions or identity in seen:
                raise ModelError(f"duplicate/invalid route in {gid}")
            if (
                type(adc) is not int
                or adc not in ((1, 2) if array == 1 else (3, 4))
                or type(inp) is not int
                or not 0 <= inp <= 15
            ):
                raise ModelError(f"route outside physical array: {gid}/{p}")
            seen.add(identity)
            positions.add(p)
            sign = channel.get("relative_polarity")
            if sign not in (-1, 1) or isinstance(sign, bool):
                raise ModelError("invalid relative polarity")
            if channel.get("captest_status") != "complete" or channel.get(
                "captest_issues"
            ):
                reasons.append(f"{p}: electrical model not qualified")
            required = ("r_bias_ohm", "c_total_f", "v_d_v", "c0", "c1_per_v", "qv_v")
            if any(channel.get(k) is None for k in required):
                reasons.append(f"{p}: missing electrical model")
                continue
            vals = [
                _finite(channel[k], k, positive=k in ("r_bias_ohm", "c_total_f"))
                for k in required
            ]
            model = RouteModel(
                (adc, inp),
                *vals,
                d_min=float(channel["d_min_v"])
                if channel.get("d_min_v") is not None
                else float("nan"),
                d_max=float(channel["d_max_v"])
                if channel.get("d_max_v") is not None
                else float("nan"),
            )
            leakage = NO_LEAKAGE
            off = channel.get("off_state", {}) if schema >= 2 else {}
            current = channel.get("off_leakage", {}) if schema >= 3 else {}
            applied_off = off.get("application_status") == "applied"
            applied_current = current.get("application_status") == "applied"
            if applied_off and applied_current:
                raise ModelError("conflicting off-state corrections")
            if applied_current:
                if (
                    current.get("kind") != "constant_current"
                    or current.get("source") != "user_assumed"
                ):
                    raise ModelError("invalid assumed current provenance")
                leakage = LeakageModel(
                    kind="constant_current",
                    current_c_per_s=_finite(current["current_c_per_s"], "current"),
                    capacitance_f=_finite(
                        current["capacitance_f"], "leakage capacitance", positive=True
                    ),
                    capacitance_source=str(current.get("capacitance_source", "")),
                )
            elif applied_off:
                if off.get("qualification_status") not in (
                    "qualified",
                    "accepted",
                ) or not off.get("revision"):
                    raise ModelError(
                        "applied off-state correction lacks qualification/revision"
                    )
                leakage = LeakageModel.from_tau_off(
                    _finite(off.get("tau_off_s"), "tau_off", positive=True),
                    _finite(off.get("target_v"), "off target"),
                    off["revision"],
                )
            elif group.get("leakage"):
                saved_leakage = group["leakage"]
                if "channels" in saved_leakage:
                    saved_leakage = saved_leakage["channels"].get(f"{adc}:{inp}", {})
                if saved_leakage.get("lam") is not None:
                    leakage = LeakageModel.from_json(saved_leakage)
            bias, rate = 0.0, 0.0
            correction = channel.get("drift_correction")
            if channel.get("drift_status") == "included":
                if data.get("drift_scope") != "unloaded_check_only" or not group.get(
                    "capture_signature"
                ):
                    raise ModelError(
                        "included correction lacks compatible scope/signature"
                    )
                if not correction:
                    raise ModelError("missing included drift correction")
                if correction.get("kind") == "charge_rate":
                    rate = _finite(correction["q_rate_c_per_s"], "charge rate")
                elif correction.get("kind") == "residual_bias":
                    bias = _finite(correction["bias_v"], "residual bias")
                else:
                    raise ModelError("unknown correction kind")
            routes.append(
                CalibratedRoute(
                    gid,
                    array,
                    p,
                    model,
                    common * sign,
                    leakage,
                    bias,
                    rate,
                    _domain(channel.get("validated_voltage_range_v"), "voltage domain"),
                    _domain(off.get("toff_range_s"), "off-time domain"),
                )
            )
        if positions != set("CLRTB") or len(routes) != 5:
            reasons.append("incomplete five-position package")
        gain = group.get("d33_eff_c_per_n")
        if gain is not None:
            gain = _finite(gain, "signed package gain")
            if gain == 0:
                raise ModelError("zero package gain")
        if (
            gain is None
            or group.get("force_calibration_status") != "calibrated"
            or group.get("force_ready") is not True
        ):
            reasons.append("package force calibration unavailable")
        if not group.get("capture_signature"):
            reasons.append("capture signature unknown")
        packages.append(
            PackageCalibration(
                gid,
                tuple(routes),
                gain,
                group.get("capture_signature"),
                tuple(reasons),
                _domain(group.get("validated_force_range_n"), "force domain"),
            )
        )
    snapshot = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return SensorParams(
        snapshot,
        hashlib.sha256(snapshot.encode()).hexdigest(),
        str(source_path) if source_path else None,
        str(board.get("board_instance") or ""),
        str(board.get("origin") or "unknown"),
        12,
        span,
        tuple(packages),
    )


def load_sensor_params(path):
    path = Path(path).resolve()
    return parse_sensor_params(
        json.loads(path.read_text(encoding="utf-8-sig")), source_path=path
    )
