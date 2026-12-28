import numpy as np
import pytest
from types import SimpleNamespace
from unittest.mock import patch

from constants.shear import SHEAR_SENSOR_POSITIONS
from data_processing.pressure_force_display import ForceLayer, PressureForceDisplayEngine
from pzt_force_engine.decomposition.shear import ShearDetector
from data_processing.pressure_map_array_generator import PressureMapArrayForcePackage, PressureMapArrayGenerator
from pzt_force_engine.integration.events import (
    PztForceChannelIntegrator,
    calculate_pzt_force_from_voltage,
)
from data_processing.pressure_map_geometry import PressureMapGeometry


def test_live_channel_integrator_matches_batch_reconstruction():
    voltage = np.asarray([0.0, 0.15, 0.10, -0.05, 0.0], dtype=float)
    timestamps = np.arange(voltage.size, dtype=float) * 0.01
    kwargs = dict(
        capacitance_f=150e-12,
        rleak_ohm=1e6,
        d33_c_per_n=600e-12,
        noise_threshold_v=0.01,
    )
    batch = calculate_pzt_force_from_voltage(voltage, timestamps, vmid_v=0.0, **kwargs)
    live = PztForceChannelIntegrator(**kwargs)
    observed = [live.process_centered_sample(v, t).accumulated_force_n for v, t in zip(voltage, timestamps)]
    np.testing.assert_allclose(observed, batch)






def test_force_engine_rejects_backward_sample_identity():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    package = {"PZT1": {position: 0.0 for position in SHEAR_SENSOR_POSITIONS}}
    engine.process_sample(5, package, 1.0)
    with pytest.raises(ValueError, match="identity moved backwards"):
        engine.process_sample(4, package, 1.1)


def test_force_engine_accumulates_world_array_increment_with_shared_generator():
    engine = PressureForceDisplayEngine(
        geometry=PressureMapGeometry(), settings={"noise_threshold_v": 0.01}
    )
    package = {
        sensor_id: {position: 0.0 for position in SHEAR_SENSOR_POSITIONS}
        for sensor_id in ("PZT1", "PZT2")
    }
    positions = {"PZT1": (0, 0), "PZT2": (0, 1)}
    engine.process_sample(1, package, 0.0, grid_positions=positions)
    package["PZT1"]["C"] = 0.1
    package["PZT2"]["C"] = 0.1
    engine.process_sample(2, package, 0.01, grid_positions=positions)
    result = engine.array_result()
    assert result is not None
    assert result.force_grid_n.shape == (
        result.y_coordinates_mm.size, result.x_coordinates_mm.size
    )
    assert set(result.package_centers) == {"PZT1", "PZT2"}


def test_force_engine_keeps_every_configured_package_in_static_array():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    positions = {"PZT1": (0, 0), "PZT2": (0, 1), "PZT3": (1, 0)}
    engine.configure_layout(positions)

    results = engine.package_results()
    assert [result.sensor_id for result in results] == ["PZT1", "PZT2", "PZT3"]
    assert all(not np.any(result.force_grid_n) for result in results)
    array = engine.array_result()
    assert array is not None
    assert set(array.package_centers) == set(positions)


def test_force_array_superposes_packages_without_double_counting_magnitude():
    geometry = PressureMapGeometry()
    engine = PressureForceDisplayEngine(geometry=geometry)

    def uniform(sensor_id, grid_position, level):
        return PressureMapArrayForcePackage(
            sensor_id, grid_position,
            level * np.ones((engine._y_coordinates_mm.size, engine._x_coordinates_mm.size)),
            engine._x_coordinates_mm, engine._y_coordinates_mm,
        )

    generator = PressureMapArrayGenerator(geometry=geometry)

    same_sign, magnitude, x_values, y_values, _centers = generator.compose_force_grids(
        [uniform("PZT1", (0, 0), 1.0), uniform("PZT2", (0, 1), 1.0)]
    )
    # On the midline both packages sit exactly at their Mid Boundary, where the
    # support fade is still 1.0, so their contributions pass through unscaled.
    midline_column = int(np.argmin(np.abs(x_values)))
    inside_mid = np.abs(y_values) <= geometry.mid_boundary_half_width_mm
    # Same-sign packages superpose.
    np.testing.assert_allclose(same_sign[inside_mid, midline_column], 2.0)
    np.testing.assert_allclose(magnitude, np.abs(same_sign))

    opposite, magnitude, _x, _y, _centers = generator.compose_force_grids(
        [uniform("PZT1", (0, 0), 1.0), uniform("PZT2", (0, 1), -1.0)]
    )
    # Equal and opposite package fields cancel: the superposed field is what
    # the magnitude display shows, so an overlap never double-counts.
    np.testing.assert_allclose(opposite[inside_mid, midline_column], 0.0, atol=1e-12)
    np.testing.assert_allclose(magnitude, np.abs(opposite))


def _jerk_display(sensor_id: str, grid: np.ndarray):
    return SimpleNamespace(
        sensor_id=sensor_id,
        pressure_result=SimpleNamespace(pressure_grid=np.asarray(grid, dtype=np.float64)),
    )


def test_force_engine_applies_the_exact_normalized_jerk_shape_once():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    state.normal_force_n = 0.5
    jerk_grid = np.zeros_like(state.accumulated_force_grid_n)
    jerk_grid[4, 7] = -2.0
    jerk_grid[9, 10] = 1.0

    engine.apply_jerk_shapes([_jerk_display("PZT1", jerk_grid)])

    expected = np.abs(jerk_grid) / 2.0 * 0.5
    np.testing.assert_allclose(state.accumulated_force_grid_n, expected)
    assert state.applied_load_n == 0.5
    # Re-applying an unchanged load is idempotent: the layer stack already
    # matches ``abs(normal_force_n)``.
    engine.apply_jerk_shapes([_jerk_display("PZT1", jerk_grid)])
    np.testing.assert_allclose(state.accumulated_force_grid_n, expected)
    assert state.applied_load_n == 0.5


def test_force_engine_renders_negative_force_with_the_same_magnitude_shape():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    state.normal_force_n = -0.5
    jerk_grid = np.zeros_like(state.accumulated_force_grid_n)
    jerk_grid[4, 7] = -2.0
    jerk_grid[9, 10] = 1.0

    engine.apply_jerk_shapes([_jerk_display("PZT1", jerk_grid)])

    # The raster is magnitude-only: -0.5 N paints exactly like +0.5 N while
    # the numerical readout keeps its sign.
    np.testing.assert_allclose(state.accumulated_force_grid_n, np.abs(jerk_grid) / 2.0 * 0.5)
    assert state.normal_force_n == -0.5
    assert state.applied_polarity == -1


def test_force_samples_never_generate_force_side_pressure_maps():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    sample = {"PZT1": {position: 0.0 for position in SHEAR_SENSOR_POSITIONS}}
    with patch(
        "data_processing.pressure_map_generator.PressureMapGenerator.generate",
        side_effect=AssertionError("Force sample path must not generate a map"),
    ):
        for sample_id in range(1000):
            assert engine.process_sample(sample_id, sample, sample_id * 0.001)


def test_force_engine_keeps_unapplied_load_until_a_nonzero_jerk_shape_arrives():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    state.normal_force_n = 0.04
    zero_shape = np.zeros_like(state.accumulated_force_grid_n)

    engine.apply_jerk_shapes([_jerk_display("PZT1", zero_shape)])
    # A zero Jerk shape cannot paint load; the difference between
    # ``abs(normal_force_n)`` and ``applied_load_n`` persists instead.
    assert state.applied_load_n == 0.0
    assert not np.any(state.accumulated_force_grid_n)

    nonzero_shape = zero_shape.copy()
    nonzero_shape[3, 3] = 1.0
    engine.apply_jerk_shapes([_jerk_display("PZT1", nonzero_shape)])
    assert state.applied_load_n == 0.04
    assert state.accumulated_force_grid_n[3, 3] == 0.04


def test_force_reset_clears_layers_and_accumulated_force():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    state.normal_force_n = 0.2
    state.force_layers.append(
        ForceLayer(np.ones_like(state.accumulated_force_grid_n), 0.2)
    )
    state.applied_load_n = 0.2
    state.applied_polarity = 1
    state.accumulated_force_grid_n.fill(0.1)

    engine.reset()

    state = engine._packages["PZT1"]
    assert state.normal_force_n == 0.0
    assert state.force_layers == []
    assert state.applied_load_n == 0.0
    assert state.applied_polarity == 0
    assert not np.any(state.accumulated_force_grid_n)








def test_force_engine_accepts_monotonic_tuple_sample_identities():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    package = {"PZT1": {position: 0.0 for position in SHEAR_SENSOR_POSITIONS}}
    assert engine.process_sample((10, 0), package, 1.0)
    assert engine.process_sample((10, 1), package, 1.1)
    with pytest.raises(ValueError, match="identity moved backwards"):
        engine.process_sample((10, 0), package, 1.2)


def test_force_engine_resets_instead_of_bridging_a_missing_repeat_observation():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    package = {"PZT1": {position: 0.0 for position in SHEAR_SENSOR_POSITIONS}}
    assert engine.process_sample((10, 0), package, 1.0, observations_per_sweep=3)
    with pytest.raises(ValueError, match="observation discontinuity"):
        engine.process_sample((10, 2), package, 1.1, observations_per_sweep=3)














def _spot_shape(reference: np.ndarray, row: int, column: int, value: float = 1.0) -> np.ndarray:
    shape = np.zeros_like(reference)
    shape[row, column] = value
    return shape






def test_package_results_expose_the_shear_result_matching_shear_x_y():
    engine = PressureForceDisplayEngine(
        geometry=PressureMapGeometry(), settings={"noise_threshold_v": 0.01}
    )
    engine.configure_layout({"PZT1": (0, 0)})

    def sample(left, right):
        return {"PZT1": {"C": 0.0, "L": left, "R": right, "T": 0.0, "B": 0.0}}

    engine.process_sample(1, sample(0.0, 0.0), 0.00)
    engine.process_sample(2, sample(0.10, -0.08), 0.01)
    engine.process_sample(3, sample(0.05, -0.02), 0.02)

    result = engine.package_results()[0]
    assert result.shear_result is not None
    assert result.shear_result.b_lr == result.shear_x_n
    assert result.shear_result.b_tb == result.shear_y_n


def test_fresh_and_reset_packages_have_no_shear_result():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})

    assert engine.package_results()[0].shear_result is None

    def sample(value):
        return {"PZT1": {position: value for position in SHEAR_SENSOR_POSITIONS}}

    engine.process_sample(1, sample(0.1), 0.00)
    assert engine.package_results()[0].shear_result is not None

    engine.reset_package("PZT1")
    assert engine.package_results()[0].shear_result is None


def test_loading_adds_layers_with_the_exact_delta_magnitude():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    shape_a = _spot_shape(state.accumulated_force_grid_n, 2, 2)
    shape_b = _spot_shape(state.accumulated_force_grid_n, 5, 5, 2.0)

    state.normal_force_n = 0.20
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_a)])
    state.normal_force_n = 0.30
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_b)])

    assert len(state.force_layers) == 2
    assert state.force_layers[0].remaining_force_n == pytest.approx(0.20)
    assert state.force_layers[1].remaining_force_n == pytest.approx(0.10)
    np.testing.assert_allclose(
        state.accumulated_force_grid_n,
        shape_a * 0.20 + (shape_b / 2.0) * 0.10,
    )


def test_unloading_removes_the_exact_stored_loading_shape():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    shape_a = _spot_shape(state.accumulated_force_grid_n, 2, 2)
    shape_b = _spot_shape(state.accumulated_force_grid_n, 5, 5)

    state.normal_force_n = 0.30
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_a)])
    state.normal_force_n = 0.20
    # Release happens while the current Jerk frame shows a different shape.
    # Removal must use the stored loading shape, never paint with shape B.
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_b)])

    np.testing.assert_allclose(state.accumulated_force_grid_n, shape_a * 0.20)
    assert state.accumulated_force_grid_n[5, 5] == 0.0
    assert len(state.force_layers) == 1
    assert state.force_layers[0].remaining_force_n == pytest.approx(0.20)


def test_complete_unload_returns_exact_black_without_a_jerk_shape():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]

    state.normal_force_n = 0.10
    engine.apply_jerk_shapes([_jerk_display("PZT1", _spot_shape(state.accumulated_force_grid_n, 2, 2))])
    state.normal_force_n = 0.30
    engine.apply_jerk_shapes([_jerk_display("PZT1", _spot_shape(state.accumulated_force_grid_n, 5, 5))])

    state.normal_force_n = 0.0
    engine.apply_jerk_shapes([SimpleNamespace(sensor_id="PZT1", pressure_result=None)])

    assert state.force_layers == []
    assert state.applied_load_n == 0.0
    # Exact zeros, not merely small values: full unload must be exact black.
    assert np.count_nonzero(state.accumulated_force_grid_n) == 0


def test_unloading_removes_layers_lifo():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    shape_a = _spot_shape(state.accumulated_force_grid_n, 2, 2)
    shape_b = _spot_shape(state.accumulated_force_grid_n, 5, 5)

    state.normal_force_n = 0.10
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_a)])
    state.normal_force_n = 0.30
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_b)])
    state.normal_force_n = 0.15
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_b)])

    assert len(state.force_layers) == 2
    assert state.force_layers[0].remaining_force_n == pytest.approx(0.10)
    assert state.force_layers[1].remaining_force_n == pytest.approx(0.05)
    np.testing.assert_allclose(
        state.accumulated_force_grid_n, shape_a * 0.10 + shape_b * 0.05
    )


def test_polarity_crossing_clears_old_layers_and_starts_a_new_event():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    shape_a = _spot_shape(state.accumulated_force_grid_n, 2, 2)
    shape_b = _spot_shape(state.accumulated_force_grid_n, 5, 5)

    state.normal_force_n = -0.10
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_a)])
    assert state.applied_polarity == -1

    state.normal_force_n = 0.15
    engine.apply_jerk_shapes([_jerk_display("PZT1", shape_b)])

    # Compression and tension history must not mix in one layer stack.
    assert state.applied_polarity == 1
    assert len(state.force_layers) == 1
    assert state.force_layers[0].remaining_force_n == pytest.approx(0.15)
    np.testing.assert_allclose(state.accumulated_force_grid_n, shape_b * 0.15)


def test_identical_shapes_coalesce_into_a_single_layer():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    shape_a = _spot_shape(state.accumulated_force_grid_n, 2, 2)

    for load in (0.10, 0.20, 0.35):
        state.normal_force_n = load
        engine.apply_jerk_shapes([_jerk_display("PZT1", shape_a)])

    # Slow monotonic loading must not grow the stack by one layer per frame.
    assert len(state.force_layers) == 1
    assert state.force_layers[0].remaining_force_n == pytest.approx(0.35)
    np.testing.assert_allclose(state.accumulated_force_grid_n, shape_a * 0.35)


def test_layer_sum_tracks_applied_load_after_every_apply():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0, 0)})
    state = engine._packages["PZT1"]
    shapes = [
        _spot_shape(state.accumulated_force_grid_n, 2, 2),
        _spot_shape(state.accumulated_force_grid_n, 5, 5),
        _spot_shape(state.accumulated_force_grid_n, 8, 8),
    ]

    sequence = [0.10, 0.25, 0.18, 0.40, 0.05, 0.33, 0.0, -0.2, -0.05]
    for step, normal in enumerate(sequence):
        state.normal_force_n = normal
        engine.apply_jerk_shapes([_jerk_display("PZT1", shapes[step % len(shapes)])])
        layer_sum = sum(layer.remaining_force_n for layer in state.force_layers)
        assert layer_sum == pytest.approx(state.applied_load_n)
        assert state.applied_load_n == pytest.approx(abs(normal))
        assert np.all(state.accumulated_force_grid_n >= 0.0)


def test_worker_counts_conversion_matches_public_batch_api_bit_for_bit():
    from pzt_force_engine import ObservationBatch,RouteIdentity,create_engine
    from data_processing.force_block_worker import ForceBlockBatch,ForceBlockWorker
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry())
    engine.configure_layout({"PZT1": (0,0)})
    worker = ForceBlockWorker(engine)
    counts = np.random.default_rng(75).integers(1700,2300,(100,5)).astype(float)
    timestamps = np.arange(100)/1024
    positions = {p:{"sample_indices":[i]} for i,p in enumerate(SHEAR_SENSOR_POSITIONS)}
    batch = ForceBlockBatch(counts,timestamps,0,1e-6,3.3/4095,False,1,
                            {"PZT1":positions},{},1.,None,None,0,{"PZT1":(0,0)},{},voltage_span_v=3.3)
    worker._integrate_sweeps(batch)
    session = engine._packages["PZT1"].session
    routes = tuple(RouteIdentity("",1,"PZT1",p,0,i) for i,p in enumerate(SHEAR_SENSOR_POSITIONS))
    expected = create_engine(session.config,outputs=("force",)).process(ObservationBatch(
        counts,timestamps[:,None]+np.arange(5)[None,:]*1e-6,routes,units="counts"))
    actual = engine._packages["PZT1"].last_result
    np.testing.assert_array_equal(actual.delta_force_n,expected.delta_force_n)
    np.testing.assert_array_equal(actual.normal_force_n,expected.normal_force_n)


def test_unmeasured_testboard_packages_remain_unavailable():
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry(),settings={"board_id":"testboard_7953"})
    engine.configure_layout({"A1_PZT1":(0,0)})
    assert np.isnan(engine.package_results()[0].normal_force_n)
    engine.zero()
    assert np.isnan(engine.package_results()[0].normal_force_n)


def test_testboard_worker_keeps_absolute_voltage_before_imported_polarity():
    from data_processing.force_block_worker import ForceBlockBatch,ForceBlockWorker
    engine = PressureForceDisplayEngine(geometry=PressureMapGeometry(),settings={"board_id":"testboard_7953"})
    engine.configure_layout({"A1_PZT1":(0,0)})
    received=[]
    original=engine.process_package_batch
    def record(package,values,*args,**kwargs):
        received.append(values.copy())
        return original(package,values,*args,**kwargs)
    engine.process_package_batch=record
    positions={p:{"sample_indices":[i]} for i,p in enumerate(SHEAR_SENSOR_POSITIONS)}
    batch=ForceBlockBatch(np.full((3,5),2048.),np.arange(3)*.001,0,1e-6,2.5/4096,False,1,
                         {"A1_PZT1":positions},{},-1.,None,None,0,{"A1_PZT1":(0,0)},
                         {"A1_PZT1":{p:-1. for p in SHEAR_SENSOR_POSITIONS}},
                         voltage_span_v=2.5,adc_denominator=4096)
    ForceBlockWorker(engine)._integrate_sweeps(batch)
    np.testing.assert_array_equal(received[0],1.25)
