"""Batch entry point shared by live acquisition, replay and standalone apps."""

from dataclasses import replace
import numpy as np
from .config import EngineConfig, TimingPolicy
from .models import ObservationBatch, EngineResult
from .registry import resolve_backend
from .lifecycle import Lifecycle
from .serialization import ENGINE_VERSION, config_hash
from .conditioning.median import CausalMedianN
from .integration.force import ForceStage
from .integration.jerk_features import CausalDerivedChannels
from .integration.jerk_overlays import WindowSumJerk
from .decomposition.constants import SHEAR_SENSOR_POSITIONS as POSITIONS
from .decomposition.batch import compute_shear_normal_batch
from .boards.base import counts_to_voltage


class _Package:
    def __init__(self, config, backend, calibration, outputs):
        self.median = CausalMedianN(config.blip_window_samples, n_columns=5)
        self.force = (
            ForceStage(
                {p: p for p in POSITIONS},
                replace(config, timing=TimingPolicy("continuous")),
            )
            if config.compute_force and bool({"force", "centroid"} & set(outputs))
            else None
        )
        self.jerk = (
            WindowSumJerk(5, config.integration_window_samples)
            if "jerk" in outputs and config.jerk_profile == "window_sum_v1"
            else None
        )
        self.features = (
            CausalDerivedChannels(
                list(POSITIONS),
                column_map={p: p for p in POSITIONS},
                integration_window_samples=config.integration_window_samples,
                jerk_window_samples=config.jerk_window_samples,
                vref_voltage=config.vref_voltage,
                shear_reference=config.shear_reference,
            )
            if "jerk" in outputs and config.jerk_profile == "pcb_reference_feature_v1"
            else None
        )
        self.electrical = (
            backend.create_stage(config, calibration)
            if self.force is not None
            else None
        )
        self.force_available = True


class ForceEngine:
    def __init__(
        self, config: EngineConfig, *, calibration=None, outputs=("force", "jerk")
    ):
        self.config = config
        self.backend = resolve_backend(config.board_id, config.board_backend_version)
        self.backend.create_stage(
            config, calibration
        )  # reject a registered but unavailable implementation now
        if calibration is not None and (
            self.backend.board_id != "testboard_7953"
            or calibration.board_backend_version != config.board_backend_version
        ):
            raise ValueError("incompatible calibration/backend version")
        self.calibration = calibration
        self.outputs = frozenset(outputs)
        if self.outputs - {"force", "jerk", "centroid"}:
            raise ValueError("unknown requested output")
        self.lifecycle = Lifecycle()
        self._hash = config_hash(config)
        self._packages = {}
        self._routes = None
        self._session = None
        self._next_sequence = None
        self._last_times = None
        self._samples_seen = 0
        self._previous_input_good = True

    def reset(self, reason="discontinuity", *, position=None):
        self._packages.clear()
        self._last_times = None
        self._next_sequence = None
        self.lifecycle.transition(
            reason, self._samples_seen if position is None else position
        )

    def zero(self):
        for package in self._packages.values():
            if package.force is not None:
                package.force.zero()
        self.lifecycle.transition("zero", self._samples_seen)

    def prepare(self):
        """Compile causal kernels on scratch state before acquisition is ready."""
        scratch = _Package(self.config, self.backend, self.calibration, self.outputs)
        values = {p: np.zeros(2) for p in POSITIONS}
        if self.config.compute_force and bool({"force", "centroid"} & self.outputs):
            scratch.force.push_rates(values, np.array([0.0, 0.001]))
        if scratch.features is not None:
            scratch.features.process(values, sample_rate_hz=1000.0)

    def reconfigure(self, config, *, calibration=None):
        # Validate a complete replacement before changing the accepted session.
        candidate = ForceEngine(config, calibration=calibration, outputs=self.outputs)
        candidate.lifecycle.generation = self.lifecycle.generation
        candidate.lifecycle.transition("reconfigure")
        self.__dict__.update(candidate.__dict__)

    def process(self, batch: ObservationBatch):
        self._processing_started = False
        try:
            return self._process(batch)
        except Exception:
            if self._processing_started:
                self.reset("processing failed after input consumption")
            raise

    def _process(self, batch: ObservationBatch):
        routes = batch.routes
        if not routes or len(set(routes)) != len(routes):
            raise ValueError("routes must be unique physical identities")
        groups = {}
        for i, route in enumerate(routes):
            key = (route.board_instance, route.array, route.package)
            group = groups.setdefault(key, {})
            if route.position in group or route.position not in POSITIONS:
                raise ValueError("duplicate or unknown package position")
            group[route.position] = i
        if any(set(group) != set(POSITIONS) for group in groups.values()):
            raise ValueError(
                "decomposition requires complete five-position package steps"
            )
        if self._routes is not None and self._routes != routes:
            self.reset("routing changed")
        self._routes = routes
        if self._session is not None and self._session != batch.session_id:
            self.reset("session changed")
        self._session = batch.session_id
        if self._next_sequence is not None and batch.sequence_start is not None:
            if batch.sequence_start < self._next_sequence:
                raise ValueError("duplicate or reordered physical observations")
            if batch.sequence_start > self._next_sequence:
                self.reset("missing observations")
        n, width = batch.values.shape
        if n == 0:
            return self._empty_result(batch, len(groups))
        if batch.centered and self.backend.absolute_voltage:
            raise ValueError("TestBoard predictor requires absolute sensor voltage")
        if batch.median_window_samples not in (None, self.config.blip_window_samples):
            raise ValueError(
                "upstream conditioning differs from configured causal median"
            )
        valid = np.isfinite(batch.values) & np.isfinite(batch.timestamps_s)
        if batch.valid is not None:
            valid &= batch.valid
        if batch.units == "counts":
            valid &= (batch.values >= 0) & (batch.values <= 4095)
        good = np.all(valid, axis=1)
        boundaries = np.zeros(n, dtype=bool)
        if batch.discontinuity is not None:
            boundaries |= batch.discontinuity
        previous_good = np.concatenate([[self._previous_input_good], good[:-1]])
        boundaries |= ~good & previous_good
        if self._last_times is not None and np.any(
            batch.timestamps_s[0] <= self._last_times
        ):
            boundaries[0] = True
        boundaries[1:] |= np.any(np.diff(batch.timestamps_s, axis=0) <= 0, axis=1)
        # Splitting is per discontinuity, never per ordinary observation.
        split = sorted(
            set([0, n, *np.flatnonzero(boundaries), *(np.flatnonzero(~good) + 1)])
        )
        force_enabled = self.config.compute_force and bool(
            {"force", "centroid"} & self.outputs
        )
        df, dq, ev, raw, residual, removed = [
            np.full((n, width), np.nan) for _ in range(6)
        ]
        calibrated_valid = np.zeros((n, width), dtype=bool)
        package_raw, normal, lr, tb = [
            np.full((n, len(groups)), np.nan) for _ in range(4)
        ]
        jerk = (
            {
                k: np.full((n, len(groups)), np.nan)
                for k in ("normal", "shear_lr", "shear_tb")
            }
            if "jerk" in self.outputs
            else {}
        )
        centroids = (
            np.full((n, len(groups), 2), np.nan) if "centroid" in self.outputs else None
        )
        reasons = set()
        span = (
            self.calibration.voltage_span_v
            if self.calibration
            else self.config.vref_voltage
        )
        volts = (
            batch.values
            if batch.units == "volts"
            else counts_to_voltage(batch.values, span, self.backend.adc_denominator)
        )
        self._processing_started = True
        for start, end in zip(split[:-1], split[1:]):
            if boundaries[start]:
                self.reset("invalid input/gap", position=self._samples_seen + start)
            if not good[start]:
                reasons.add("invalid input; electrical segment broken")
                continue
            for k, (identity, group) in enumerate(groups.items()):
                indexes = [group[p] for p in POSITIONS]
                pkg = (
                    self._packages.setdefault(
                        identity,
                        _Package(
                            self.config, self.backend, self.calibration, self.outputs
                        ),
                    )
                    if identity not in self._packages
                    else self._packages[identity]
                )
                v = volts[start:end, indexes]
                # Absolute calibrated TestBoard values must not be median-filtered.
                if (
                    not self.backend.absolute_voltage
                    and batch.median_window_samples is None
                ):
                    v = pkg.median.process(v)
                times = batch.timestamps_s[start:end, indexes]
                step_times = np.max(times, axis=1)
                if jerk:
                    if self.config.jerk_profile == "window_sum_v1":
                        x = pkg.jerk.process(v)
                        jlr, jtb, jn = compute_shear_normal_batch(
                            dict(zip(POSITIONS, x.T)), mode=self.config.shear_reference
                        )
                    else:
                        features = pkg.features.process(
                            dict(zip(POSITIONS, v.T)),
                            sample_rate_hz=1.0,
                            volts_by_position=dict(zip(POSITIONS, v.T)),
                            compute_integrated=False,
                        )
                        jlr, jtb, jn = (
                            features[key]
                            for key in ("shear_jerk_lr", "shear_jerk_tb", "normal_jerk")
                        )
                    for key, val in (
                        ("normal", jn),
                        ("shear_lr", jlr),
                        ("shear_tb", jtb),
                    ):
                        jerk[key][start:end, k] = val
                if not force_enabled:
                    continue

                def timing(name):
                    values = getattr(batch, name)
                    return None if values is None else values[start:end, indexes]

                electrical = pkg.electrical.process(
                    v,
                    times,
                    connected_s=timing("connected_s"),
                    off_s=timing("off_s"),
                    pre_sample_s=timing("pre_sample_s"),
                    routes=tuple(routes[i] for i in indexes),
                    centered=batch.centered,
                    timing_source=batch.timing_source,
                    acquisition_signature=batch.acquisition_signature,
                )
                dq[start:end, indexes] = electrical.delta_charge_c
                if electrical.residual_voltage_v is not None:
                    ev[start:end, indexes] = electrical.residual_voltage_v
                if electrical.quality_reasons:
                    reasons.update(
                        f"{identity[2]}: {r}" for r in electrical.quality_reasons
                    )
                force_valid = np.all(np.isfinite(electrical.delta_force_n), axis=1)
                # Invalid calibrated observations split only their own package,
                # at the exact row, while retaining uncalibrated charge evidence.
                starts = np.flatnonzero(
                    force_valid & np.concatenate([[True], ~force_valid[:-1]])
                )
                stops = (
                    np.flatnonzero(
                        force_valid & np.concatenate([~force_valid[1:], [True]])
                    )
                    + 1
                )
                if not force_valid[0]:
                    pkg.force.reset()
                    if pkg.force_available:
                        self.lifecycle.transition(
                            "calibrated input unavailable", self._samples_seen + start
                        )
                    pkg.force_available = False
                for begin, stop in zip(starts, stops):
                    if begin or not pkg.force_available:
                        pkg.force.reset()
                        self.lifecycle.transition(
                            "calibrated input segment",
                            self._samples_seen + start + begin,
                        )
                    pkg.force_available = True
                    delta = electrical.delta_force_n[begin:stop]
                    traces = pkg.force.push_rates(
                        dict(zip(POSITIONS, delta.T)), step_times[begin:stop]
                    )
                    rows = slice(start + begin, start + stop)
                    df[rows, indexes] = delta
                    calibrated_valid[rows, indexes] = (
                        np.isfinite(delta)
                        if electrical.valid is None
                        else electrical.valid[begin:stop]
                    )
                    raw[rows, indexes] = pkg.force.raw_force
                    residual[rows, indexes], removed[rows, indexes] = (
                        pkg.force.residual,
                        pkg.force.removed,
                    )
                    if centroids is not None:
                        from .decomposition.normal import normal_centroid

                        centroids[rows, k] = normal_centroid(
                            dict(zip(POSITIONS, pkg.force.residual.T)),
                            self.config.sensor_spacing_mm,
                        )
                    package_raw[rows, k] = np.sum(pkg.force.raw_force, axis=1)
                    normal[rows, k], lr[rows, k], tb[rows, k] = (
                        traces.normal_force,
                        traces.shear_force_lr,
                        traces.shear_force_tb,
                    )
                if not force_valid[-1]:
                    pkg.force.reset()
                    pkg.force_available = False
        self._last_times = batch.timestamps_s[-1].copy()
        self._samples_seen += n
        self._previous_input_good = bool(good[-1])
        self._next_sequence = (
            None if batch.sequence_start is None else batch.sequence_start + n
        )
        provenance = {
            "engine_version": ENGINE_VERSION,
            "config": self.config.to_dict(),
            "config_hash": self._hash,
            "board_backend_version": self.config.board_backend_version,
            "timing_source": batch.timing_source,
            "calibration_sha256": self.calibration.sha256 if self.calibration else None,
            "calibration_snapshot": self.calibration.snapshot_json
            if self.calibration
            else None,
            "package_ids": tuple(groups),
            "jerk_units": "V samples"
            if self.config.jerk_profile == "window_sum_v1"
            else "V",
        }
        return EngineResult(
            batch.timestamps_s,
            routes,
            df if force_enabled else None,
            dq if force_enabled else None,
            ev if force_enabled else None,
            raw if force_enabled else None,
            package_raw if force_enabled else None,
            normal if force_enabled else None,
            lr if force_enabled else None,
            tb if force_enabled else None,
            residual if force_enabled else None,
            removed if force_enabled else None,
            jerk,
            calibrated_valid if force_enabled else valid,
            self.lifecycle.generation,
            self.lifecycle.take_events(),
            tuple(sorted(reasons)),
            provenance,
            normal_centroid_mm=centroids,
        )

    def _empty_result(self, batch, packages):
        return EngineResult(
            batch.timestamps_s,
            batch.routes,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            {},
            np.empty(batch.values.shape, dtype=bool),
            self.lifecycle.generation,
            (),
            (),
            {"config_hash": self._hash},
        )


def create_engine(config, **kwargs):
    return ForceEngine(config, **kwargs)


def create_shared_session(config, **kwargs):
    from .lifecycle import SharedSession

    return SharedSession(create_engine(config, **kwargs))


def calculate_recording(batches, config, **kwargs):
    engine = create_engine(config, **kwargs)
    return [engine.process(batch) for batch in batches]
