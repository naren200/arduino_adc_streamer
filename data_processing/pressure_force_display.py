"""Exactly-once, package-state PZT force reconstruction for Pressure Map."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import count
from typing import Hashable

import numpy as np

from pzt_force_engine.profiles import PZT_FORCE_DEFAULT_SETTINGS
from constants.shear import SHEAR_SENSOR_POSITIONS
from pzt_force_engine.decomposition.normal import NormalForceCalculator
from data_processing.pressure_map_array_generator import PressureMapArrayForcePackage, PressureMapArrayGenerator
from data_processing.pressure_map_geometry import PressureMapGeometry
from pzt_force_engine.decomposition.shear import ShearDetector, ShearResult
from pzt_force_engine import create_engine, EngineConfig, ForceSettings, TimingPolicy, ObservationBatch, RouteIdentity
from pzt_force_engine.spatial.force_layers import ForceLayer, reconcile_layers, clear_layers


_FORCE_FRAME_IDS = count(1)

# Layer bookkeeping tolerance in newtons.  Far below the display noise floor
# (~2.5 mN with default settings) so it only absorbs float round-off.
_FORCE_LAYER_EPSILON_N = 1e-12


@dataclass(frozen=True, slots=True)
class ForceMapPackageResult:
    """Render data for one authoritative accumulated package state."""

    sensor_id: str
    force_grid_n: np.ndarray
    normal_force_n: float
    shear_x_n: float
    shear_y_n: float
    geometry: PressureMapGeometry
    x_coordinates_mm: np.ndarray
    y_coordinates_mm: np.ndarray
    sensor_positions: dict[str, tuple[float, float]]
    grid_position: tuple[int, int] | None
    frame_id: int
    shear_result: ShearResult | None = None

    @property
    def shear_force_n(self) -> float:
        return float(np.hypot(self.shear_x_n, self.shear_y_n))


@dataclass(frozen=True, slots=True)
class ForceMapArrayResult:
    """Signed and magnitude Force rasters for one composed array frame."""

    force_grid_n: np.ndarray
    magnitude_force_grid_n: np.ndarray
    x_coordinates_mm: np.ndarray
    y_coordinates_mm: np.ndarray
    package_centers: dict[str, tuple[float, float]]
    frame_id: int


@dataclass(slots=True)
class _ForcePackageState:
    session: object
    accumulated_force_grid_n: np.ndarray
    force_layers: list[ForceLayer] = field(default_factory=list)
    normal_force_n: float = 0.
    shear_x_n: float = 0.
    shear_y_n: float = 0.
    shear_result: ShearResult | None = None
    applied_load_n: float = 0.
    applied_polarity: int = 0
    last_result: object = None


class PressureForceDisplayEngine:
    """Own local package force state; the array raster is render-time only."""

    def __init__(
        self, *, geometry: PressureMapGeometry, settings: Mapping[str, object] | None = None,
        normal_force_calculator: NormalForceCalculator | None = None,
        shear_detector: ShearDetector | None = None,
        pressure_map_array_generator: PressureMapArrayGenerator | None = None,
    ) -> None:
        self.geometry = geometry
        self._provided_settings = dict(settings or {})
        self.calibration = None
        if self._provided_settings.get("sensor_params_snapshot"):
            import json
            from pzt_force_engine.boards.testboard_7953.v1.sensor_params import parse_sensor_params
            self.calibration = parse_sensor_params(json.loads(self._provided_settings["sensor_params_snapshot"]),
                                                   source_path=self._provided_settings.get("sensor_params_path"))

        self.settings = {**PZT_FORCE_DEFAULT_SETTINGS, **self._provided_settings}
        from pzt_force_engine.registry import resolve_backend
        backend = resolve_backend(str(self.settings.get("board_id", "pcb17")),
                                  str(self.settings.get("board_backend_version", "v1")))
        self.absolute_voltage = backend.absolute_voltage
        self.normal_force_calculator = normal_force_calculator or NormalForceCalculator(geometry.sensor_spacing_mm)
        self.shear_detector = shear_detector or ShearDetector()
        self.pressure_map_array_generator = pressure_map_array_generator or PressureMapArrayGenerator(geometry=geometry)
        self._x_coordinates_mm, self._y_coordinates_mm = self._local_grid_coordinates()
        self._sensor_positions = self._local_sensor_positions()
        self._packages: dict[str, _ForcePackageState] = {}
        self._configured_grid_positions: dict[str, tuple[int, int] | None] = {}
        self._last_sample_id: Hashable | None = None

    def configure_layout(self, grid_positions: Mapping[str, tuple[int, int] | None]) -> None:
        """Configure static package geometry and create visible zero states."""
        normalized = {
            str(sensor_id).strip().upper(): None if position is None else tuple(position)
            for sensor_id, position in grid_positions.items() if str(sensor_id).strip()
        }
        if normalized == self._configured_grid_positions:
            return
        self._configured_grid_positions = normalized
        self._packages = {sensor_id: self._new_package_state() for sensor_id in normalized}
        self._last_sample_id = None

    def reset(self) -> None:
        """Atomically clear values while retaining configured zero packages."""
        self._packages = {sensor_id: self._new_package_state() for sensor_id in self._configured_grid_positions}
        self._last_sample_id = None

    def reset_package(self, sensor_id: str) -> None:
        sensor_id = str(sensor_id).strip().upper()
        self._packages[sensor_id] = self._new_package_state()

    def self_test(self) -> None:
        """Verify ``self.settings`` actually produce a working engine.

        Exercises the same construction path as ``reset()``/``configure_layout()``
        without mutating any state, so callers can validate a candidate settings
        dict *before* committing it to a running engine or worker thread.

        Raises
        ------
        ValueError
            If any PZT force parameter (capacitance, leak resistance, d33, ...)
            is non-finite or out of its physically valid range.
        """
        self._new_package_state()

    def process_sample(
        self, sample_id: Hashable, package_centered_voltage_v: Mapping[str, Mapping[str, float]],
        timestamps_s: Mapping[str, object] | float, *,
        grid_positions: Mapping[str, tuple[int, int] | None] | None = None,
        observations_per_sweep: int | None = None,
        leak_dt_s: Mapping[str, object] | float | None = None,
        pre_sample_decay_dt_s: Mapping[str, object] | float | None = None,
        channel_calibration: Mapping[str, Mapping[str, float]] | None = None,
    ) -> bool:
        if grid_positions is not None:
            self.configure_layout(grid_positions)
        if self._last_sample_id is not None:
            if sample_id == self._last_sample_id:
                return False
            if observations_per_sweep is not None and self._is_tuple_observation_id(sample_id) and self._is_tuple_observation_id(self._last_sample_id):
                self._validate_next_observation_id(
                    previous=self._last_sample_id,
                    current=sample_id,
                    observations_per_sweep=int(observations_per_sweep),
                )
            try:
                if sample_id < self._last_sample_id:
                    raise ValueError("force-display sample identity moved backwards")
            except TypeError:
                pass

        for raw_id, voltages in package_centered_voltage_v.items():
            sensor_id = str(raw_id).strip().upper()
            values = np.array([[float(voltages[p]) for p in SHEAR_SENSOR_POSITIONS]])
            times = np.array([[self._per_channel_value(timestamps_s,sensor_id,p) for p in SHEAR_SENSOR_POSITIONS]])
            def timing(value):
                if value is None:
                    return None
                return np.array([[self._per_channel_value(value,sensor_id,p) or 0. for p in SHEAR_SENSOR_POSITIONS]])
            self.process_package_batch(sensor_id,values,times,leak_dt_s=timing(leak_dt_s),
                                       pre_sample_decay_dt_s=timing(pre_sample_decay_dt_s),centered=True)
        self._last_sample_id = sample_id
        return True

    def process_package_batch(self,sensor_id,values,times,*,leak_dt_s=None,pre_sample_decay_dt_s=None,
                              centered=False,sequence_start=None,routes=None,off_s=None,timing_source="explicit",
                              acquisition_signature=None):
        package = self._packages.get(sensor_id)
        if package is None:
            package = self._new_package_state()
            self._packages[sensor_id] = package
        array = int(sensor_id[1]) if sensor_id.startswith(("A1_","A2_")) else 1
        routes = routes or tuple(RouteIdentity("",array,sensor_id,p,0,i) for i,p in enumerate(SHEAR_SENSOR_POSITIONS))
        result = package.session.process(ObservationBatch(values,times,routes,units="volts",connected_s=leak_dt_s,
                                                        pre_sample_s=pre_sample_decay_dt_s,off_s=off_s,centered=centered,
                                                        sequence_start=sequence_start,timing_source=timing_source,
                                                        acquisition_signature=acquisition_signature))
        if package.last_result is not None and package.last_result.generation != result.generation:
            clear_layers(package)
        package.last_result = result
        if len(values) and result.normal_force_n is not None:
            package.normal_force_n = float(result.normal_force_n[-1,0])
            package.shear_x_n = float(result.shear_lr_n[-1,0])
            package.shear_y_n = float(result.shear_tb_n[-1,0])
            package.shear_result = result.shear_vector()
        return result

    def zero(self):
        for package in self._packages.values():
            package.session.zero()
            if np.isfinite(package.normal_force_n):
                package.normal_force_n = package.shear_x_n = package.shear_y_n = 0.
            package.shear_result = None
            clear_layers(package)

    def prepare(self):
        self._new_package_state().session.prepare()

    def apply_jerk_shapes(self, package_displays):
        for display in package_displays:
            package = self._packages.get(str(getattr(display,"sensor_id","")).strip().upper())
            if package is not None and np.isfinite(package.normal_force_n):
                reconcile_layers(package,package.normal_force_n,self._normalized_jerk_shape(display,package))

    @staticmethod
    def _normalized_jerk_shape(package_display, package: _ForcePackageState) -> np.ndarray | None:
        """Return the current |jerk| grid normalized to peak 1, if usable."""
        pressure_result = getattr(package_display, "pressure_result", None)
        if pressure_result is None:
            return None
        jerk_grid = np.asarray(getattr(pressure_result, "pressure_grid", ()), dtype=np.float64)
        if jerk_grid.shape != package.accumulated_force_grid_n.shape:
            # A geometry rebuild resets Force history before this can
            # normally happen.  Never paint load onto a mismatched spatial
            # coordinate system.
            return None
        shape = np.abs(jerk_grid)
        peak = float(np.max(shape)) if shape.size else 0.0
        if not np.isfinite(peak) or peak <= np.finfo(np.float64).eps:
            # A zero Jerk shape must not consume physical load waiting for
            # the next nonzero spatial frame.
            return None
        return shape / peak

    @staticmethod
    def _clear_layers(package: _ForcePackageState) -> None:
        clear_layers(package)

    def quality_reasons(self):
        return tuple(sorted({reason for package in self._packages.values() if package.last_result is not None
                             for reason in package.last_result.quality_reasons}))

    def recording_provenance(self):
        from pzt_force_engine.serialization import metadata_record
        configurations, packages = {}, {}
        for identity, package in self._packages.copy().items():
            result = package.last_result
            if result is None:
                continue
            configuration_hash = result.provenance["config_hash"]
            configurations.setdefault(configuration_hash, metadata_record(result.provenance))
            packages[identity] = {"config_hash": configuration_hash, "generation": result.generation}
        return {"configurations": configurations, "packages": packages}

    def package_results(self) -> list[ForceMapPackageResult]:
        return [
            ForceMapPackageResult(
                sensor_id=sensor_id, force_grid_n=state.accumulated_force_grid_n.copy(),
                normal_force_n=float(state.normal_force_n), shear_x_n=float(state.shear_x_n),
                shear_y_n=float(state.shear_y_n), geometry=self.geometry,
                x_coordinates_mm=self._x_coordinates_mm, y_coordinates_mm=self._y_coordinates_mm,
                sensor_positions=dict(self._sensor_positions),
                grid_position=self._configured_grid_positions.get(sensor_id), frame_id=next(_FORCE_FRAME_IDS),
                shear_result=state.shear_result,
            ) for sensor_id, state in self._packages.items()
        ]

    def array_result(self, array_prefix: str | None = None) -> ForceMapArrayResult | None:
        fields = [
            PressureMapArrayForcePackage(sensor_id, position, state.accumulated_force_grid_n,
                                         self._x_coordinates_mm, self._y_coordinates_mm)
            for sensor_id, state in self._packages.items()
            if (position := self._configured_grid_positions.get(sensor_id)) is not None
            and (array_prefix is None or sensor_id.startswith(array_prefix))
        ]
        if not fields:
            return None
        grid, magnitude_grid, x_values, y_values, centers = self.pressure_map_array_generator.compose_force_grids(fields)
        return ForceMapArrayResult(
            grid, magnitude_grid, x_values, y_values, centers, next(_FORCE_FRAME_IDS)
        )

    def _new_package_state(self) -> _ForcePackageState:
        config = EngineConfig(timing=TimingPolicy("continuous"),force=ForceSettings.from_mapping(self._provided_settings),
                              sensor_spacing_mm=float(self.geometry.sensor_spacing_mm),
                              board_id=str(self.settings.get("board_id","pcb17")),
                              board_backend_version=str(self.settings.get("board_backend_version","v1")),
                              shear_reference=str(self.settings.get("shear_reference","zero_reference")),
                              event_policy=str(self.settings.get("event_policy","reference")),
                              smoothing_window_samples=int(self.settings.get("smoothing_window_samples",6)))
        live_calibration = self.calibration
        if self.settings.get("sensor_params_source_changed"):
            live_calibration = None
        session = create_engine(config,calibration=live_calibration if config.board_id == "testboard_7953" else None,outputs=("force",))
        state = _ForcePackageState(session,np.zeros((self._y_coordinates_mm.size,self._x_coordinates_mm.size)))
        if self.absolute_voltage:
            state.normal_force_n = state.shear_x_n = state.shear_y_n = float("nan")
        return state

    def _local_grid_coordinates(self) -> tuple[np.ndarray, np.ndarray]:
        """Build only static geometry coordinates; never rasterize a Force map."""
        half_intervals = int(round(
            self.geometry.outer_boundary_half_width_mm / self.geometry.aligned_cell_size_mm
        ))
        coordinates = (
            np.arange(-half_intervals, half_intervals + 1, dtype=np.float64)
            * self.geometry.aligned_cell_size_mm
        )
        return coordinates, coordinates.copy()

    def _local_sensor_positions(self) -> dict[str, tuple[float, float]]:
        spacing = float(self.geometry.sensor_spacing_mm)
        return {
            "C": (0.0, 0.0), "L": (-spacing, 0.0), "R": (spacing, 0.0),
            "T": (0.0, spacing), "B": (0.0, -spacing),
        }

    @staticmethod
    def _per_channel_value(value, sensor_id: str, position: str):
        if isinstance(value, Mapping):
            value = value.get(sensor_id)
        if isinstance(value, Mapping):
            return value.get(position)
        return value

    @staticmethod
    def _is_tuple_observation_id(value: Hashable) -> bool:
        return isinstance(value, tuple) and len(value) == 2 and all(isinstance(item, (int, np.integer)) for item in value)

    @staticmethod
    def _validate_next_observation_id(
        *, previous: tuple[int, int], current: tuple[int, int], observations_per_sweep: int,
    ) -> None:
        """Reject a skipped repeat/sweep before it can bridge RC state."""
        if observations_per_sweep < 1:
            raise ValueError("force-display observations_per_sweep must be positive")
        previous_sweep, previous_repeat = int(previous[0]), int(previous[1])
        expected = (
            (previous_sweep, previous_repeat + 1)
            if previous_repeat + 1 < observations_per_sweep
            else (previous_sweep + 1, 0)
        )
        if current != expected:
            raise ValueError(
                "force-display observation discontinuity; resetting physical state"
            )
