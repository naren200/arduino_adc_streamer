"""Public contract, independent electrical calculations and consumer parity."""

from dataclasses import replace
import json
import numpy as np
import pytest
from pzt_force_engine import (
    EngineConfig,
    TimingPolicy,
    ObservationBatch,
    RouteIdentity,
    create_engine,
)
from pzt_force_engine.decomposition.shear import decompose
from pzt_force_engine.decomposition.normal import _normal_force_total
from pzt_force_engine.integration.compiled_events import ComponentAccumulator
from pzt_force_engine.integration.force import new_role_integrator
from pzt_force_engine.boards.testboard_7953.v1.sensor_params import (
    parse_sensor_params,
    load_sensor_params,
)
from pzt_force_engine.boards.base import BackendError
from pzt_force_engine.registry import board_settings_directory

POSITIONS = tuple("CLRTB")
ROUTES = tuple(
    RouteIdentity("", 1, "A1_PZT1", p, 1, i) for i, p in enumerate(POSITIONS)
)
CONFIG = EngineConfig(
    timing=TimingPolicy("continuous"), smoothing_window_samples=1, event_policy="raw"
)

def test_board_settings_directory_resolves_aliases_and_versions():
    assert board_settings_directory("PCB1.7_SPI", "v1") == board_settings_directory("pcb17", "v1")
    assert board_settings_directory("TestBoard_7953", "v1").name == "settings"
    with pytest.raises(BackendError):
        board_settings_directory("../pcb17", "v1")
    with pytest.raises(BackendError):
        board_settings_directory("pcb17", "v2")


@pytest.mark.parametrize(
    "left,center,right,magnitude,expected,normal",
    [
        (10, 5, 3, 2, [8, 5, 1], 14),
        (-10, -5, -3, 2, [-8, -5, -1], -14),
        (-1, 5, 10, 5, [4, 5, 5], 14),
        (10, 5, -1, 5, [5, 5, 4], 14),
        (-3, 0, 7, 3, [0, 0, 4], 4),
        (0, 2, 5, 2, [0, 2, 3], 5),
        (-1, 5, 3, 0, [-1, 5, 3], 7),
        (5, 5, 10, 0, [5, 5, 10], 20),
    ],
)
def test_center_reference_examples_and_axis_mirrors(
    left, center, right, magnitude, expected, normal
):
    for sign in (1, -1):
        for mirror in (False, True):
            l, r = (right, left) if mirror else (left, right)
            x = dict(C=sign * center, L=sign * l, R=sign * r, T=0.0, B=0.0)
            lr, tb, residual, removed = decompose(x, mode="center_reference")
            assert abs(lr) == magnitude and tb == 0
            want = expected[::-1] if mirror else expected
            np.testing.assert_array_equal(
                [residual[p] for p in "LCR"], sign * np.array(want)
            )
            assert _normal_force_total(residual) == sign * normal
            assert residual["C"] == sign * center
            # Rotating the eligible pair to T/B changes direction convention only.
            y = dict(C=x["C"], T=x["L"], B=x["R"], L=0.0, R=0.0)
            lr2, tb2, res2, _ = decompose(y, mode="center_reference")
            assert lr2 == 0 and tb2 == -lr
            assert _normal_force_total(res2) == sign * normal


def test_smoothing_freezes_removal_sign_before_subtracting_from_raw():
    raw = dict(C=0.0, L=-0.1, R=0.1, T=0.0, B=0.0)
    detect = dict(C=5.0, L=10.0, R=3.0, T=0.0, B=0.0)
    lr, _, residual, removed = decompose(raw, detect, mode="center_reference")
    assert lr == -2 and removed["L"] == removed["R"] == 2
    assert residual["L"] == -2.1 and residual["R"] == -1.9


@pytest.mark.parametrize("mode", ["zero_reference", "center_reference"])
def test_whole_random_chunks_and_single_observations_match(mode):
    config = replace(CONFIG, shear_reference=mode, event_policy="reference")
    rng = np.random.default_rng(55)
    values = rng.integers(1700, 2300, (105, 5)).astype(float)
    times = np.arange(len(values))[:, None] / 1024 + np.arange(5)[None, :] / 65536

    def run(sizes):
        engine = create_engine(config)
        parts = []
        start = 0
        for size in sizes:
            parts.append(
                engine.process(
                    ObservationBatch(
                        values[start : start + size],
                        times[start : start + size],
                        ROUTES,
                        sequence_start=start,
                    )
                )
            )
            start += size
        return parts

    full = run([105])[0]
    for sizes in ([1] * 105, [7, 19, 1, 28, 50]):
        parts = run(sizes)
        for name in (
            "delta_force_n",
            "raw_channel_force_n",
            "raw_package_force_n",
            "normal_force_n",
            "shear_lr_n",
            "shear_tb_n",
            "normal_residual_n",
        ):
            np.testing.assert_array_equal(
                np.concatenate([getattr(r, name) for r in parts]), getattr(full, name)
            )
        for key in full.jerk:
            np.testing.assert_array_equal(
                np.concatenate([r.jerk[key] for r in parts]), full.jerk[key]
            )


def test_compiled_event_scan_matches_scalar_reference_including_tails():
    settings = CONFIG.force
    rng = np.random.default_rng(71)
    values = rng.normal(0, 0.2, (4000, 3))
    values[100:1500] = 0
    values[1800:3000] *= 0.001
    times = np.arange(len(values)) * 0.001
    scan = ComponentAccumulator(settings)
    actual = scan.push(values, times)
    for j, p in enumerate(("C", "L", "T")):
        integrator = new_role_integrator(settings, p)
        expected = [
            integrator.process_centered_sample(float(v), float(t)).accumulated_force_n
            for v, t in zip(values[:, j], times)
        ]
        np.testing.assert_array_equal(actual[:, j], expected)


def test_zero_retains_electrical_predecessor_and_gap_breaks_it():
    engine = create_engine(CONFIG, outputs=("force",))
    values = np.array([[0.0] * 5, [0.2] * 5, [0.1] * 5])
    engine.process(
        ObservationBatch(values[:2], [0.0, 0.01], ROUTES, units="volts", centered=True)
    )
    engine.zero()
    after_zero = engine.process(
        ObservationBatch(values[2:], [0.02], ROUTES, units="volts", centered=True)
    )
    expected = (0.1 - np.exp(-0.01 / (1e6 * 150e-12)) * 0.2) * 150e-12 / (120e-12)
    assert after_zero.delta_force_n[0, 0] == pytest.approx(expected)
    assert after_zero.raw_channel_force_n[0, 0] == pytest.approx(expected)
    engine.reset("physical gap")
    after_gap = engine.process(
        ObservationBatch(values[2:], [0.03], ROUTES, units="volts", centered=True)
    )
    assert np.all(after_gap.delta_force_n == 0)
    assert after_gap.generation > after_zero.generation


def test_batch_ownership_and_duplicate_sequences():
    values = np.ones((3, 5)) * 1000
    batch = ObservationBatch(values, np.arange(3) * 0.01, ROUTES, sequence_start=0)
    values[:] = 3000
    assert np.all(batch.values == 1000)
    engine = create_engine(CONFIG)
    result = engine.process(batch)
    assert not result.normal_force_n.flags.writeable
    with pytest.raises(ValueError, match="duplicate"):
        engine.process(batch)
    no_force = create_engine(replace(CONFIG, compute_force=False)).process(batch)
    assert no_force.normal_force_n is no_force.delta_force_n is None


def compact(schema=3, gain=-2e-10):
    channels = [
        dict(
            position=p, connector=1, array_label="TEST-1",
            adc=1,
            input=i,
            r_bias_ohm=1e6,
            c_total_f=100e-12,
            v_d_v=1.25,
            c0=0.1,
            c1_per_v=0.02,
            qv_v=0.003,
            relative_polarity=-1 if p == "L" else 1,
            captest_status="complete",
            captest_issues=[],
            validated_voltage_range_v=[0.1, 2.4],
            drift_status="included",
            drift_correction={"kind": "charge_rate", "q_rate_c_per_s": 1e-12},
            off_leakage={
                "kind": "constant_current",
                "current_c_per_s": 2e-12,
                "capacitance_f": 80e-12,
                "source": "user_assumed",
                "capacitance_source": "sensor",
                "application_status": "applied",
            },
        )
        for i, p in enumerate(POSITIONS)
    ]
    return dict(
        format="captest-sensor-params-2",
        array_labels={"1": "TEST-1", "2": "TEST-2"},
        schema_version=schema,
        board=dict(board_type="TestBoard_7953", origin="hardware", board_instance=""),
        charge_conversion_model="capacitance_proxy_v1",
        gain_scope="signed_effective_package_gain",
        drift_scope="unloaded_check_only",
        voltage_span_v=2.5,
        adc_bits=12,
        common_polarity=-1,
        groups={
            "A1_PZT1": dict(
                array=1, connector=1, array_label="TEST-1",
                pzt="PZT1",
                d33_eff_c_per_n=gain,
                force_ready=gain is not None,
                force_calibration_status="calibrated" if gain else "not_tested",
                capture_signature="verified-test",
                channels=channels,
            )
        },
    )


@pytest.mark.parametrize("schema", [3])
def test_testboard_predictor_charge_and_force_hand_calculation(schema):
    calibration = parse_sensor_params(compact(schema))
    config = replace(CONFIG, board_id="testboard_7953")
    values = np.array([[1.0] * 5, [1.1] * 5, [1.08] * 5])
    batch = ObservationBatch(
        values,
        [0.0, 0.001, 0.002],
        ROUTES,
        units="volts",
        connected_s=20e-6,
        off_s=0.0009,
        timing_source="verified_route_telemetry",
        acquisition_signature="verified-test",
    )
    result = create_engine(config, calibration=calibration).process(batch)
    stored = 1.0 - 2e-12 * 0.0009 / 80e-12 if schema == 3 else 1.0
    distance = 1.25 - stored
    predicted = 1.25 - np.exp(-20e-6 / (1e6 * 100e-12)) * (
        (1 - 0.1 - 0.02 * distance) * distance + 0.003
    )
    charge = -1 * 100e-12 * (1.1 - predicted) - 1e-12 * 0.001
    assert result.delta_charge_c[1, 0] == pytest.approx(charge, abs=1e-24)
    assert result.delta_force_n[1, 0] == pytest.approx(charge / -2e-10)
    assert np.isnan(result.delta_charge_c[0, 0])
    # Route L has opposite relative polarity; rate correction stays signed.
    left_charge = 100e-12 * (1.1 - predicted) - 1e-12 * 0.001
    assert result.delta_charge_c[1, 1] == pytest.approx(left_charge, abs=1e-24)
    assert not result.quality_reasons


def test_missing_gain_keeps_charge_but_never_fabricates_newtons():
    calibration = parse_sensor_params(compact(gain=None))
    engine = create_engine(
        replace(CONFIG, board_id="testboard_7953"), calibration=calibration
    )
    batch = ObservationBatch(
        np.ones((3, 5)),
        [0.0, 0.001, 0.002],
        ROUTES,
        units="volts",
        connected_s=20e-6,
        off_s=0.0009,
        timing_source="verified_route_telemetry",
        acquisition_signature="verified-test",
    )
    result = engine.process(batch)
    assert np.isfinite(result.delta_charge_c[1:]).all()
    assert np.isnan(result.normal_force_n).all()
    assert result.quality_reasons


def test_testboard_requires_verified_timing_and_absolute_voltage():
    engine = create_engine(
        replace(CONFIG, board_id="testboard_7953"),
        calibration=parse_sensor_params(compact()),
    )
    batch = ObservationBatch(
        np.ones((3, 5)), [0.0, 0.001, 0.002], ROUTES, units="volts"
    )
    result = engine.process(batch)
    assert np.isnan(result.normal_force_n).all() and result.quality_reasons
    with pytest.raises(ValueError, match="absolute"):
        engine.process(replace(batch, centered=True))


def test_calibration_schema_routes_and_source_replacement(tmp_path):
    with pytest.raises(ValueError):
        parse_sensor_params({**compact(), "schema_version": 4})
    bad = compact()
    bad["groups"]["A1_PZT1"]["channels"][1]["input"] = 0
    with pytest.raises(ValueError, match="duplicate"):
        parse_sensor_params(bad)
    path = tmp_path / "params.json"
    path.write_text(json.dumps(compact()))
    accepted = load_sensor_params(path)
    assert not accepted.source_changed()
    path.write_text(json.dumps(compact(gain=None)))
    assert accepted.source_changed()
    assert accepted.packages[0].gain_c_per_n == -2e-10


def test_versions_are_explicit_and_new_backend_does_not_change_v1():
    from pzt_force_engine.registry import BackendSpec, register_backend, resolve_backend
    from pzt_force_engine.serialization import migrate_reference_config

    before = resolve_backend("pcb17", "v1")
    register_backend(BackendSpec("pcb17", "test_future", 4095, False))
    assert resolve_backend("pcb17", "v1") is before
    with pytest.raises(ValueError, match="unsupported"):
        replace(CONFIG, board_backend_version="not_available")
    with pytest.raises(ValueError, match="unsupported"):
        replace(CONFIG, board_id="TestBoard_ADC124")
    assert EngineConfig.from_dict(CONFIG.to_dict()) == CONFIG
    old = {
        k: v
        for k, v in CONFIG.to_dict().items()
        if k
        not in (
            "sensor_spacing_mm",
            "board_id",
            "board_backend_version",
            "algorithm_version",
            "shear_reference",
            "event_policy",
            "jerk_profile",
        )
    }
    assert migrate_reference_config(old).board_backend_version == "v1"
    with pytest.raises(ValueError, match="unresolved"):
        migrate_reference_config({"board_id": "unknown"})


def test_fake_backend_reuses_shared_decomposition_without_board_branches():
    from pzt_force_engine.registry import BackendSpec, register_backend
    from pzt_force_engine.boards.base import ElectricalResult

    class FakeStage:
        def process(self, volts, times, **evidence):
            return ElectricalResult(volts, volts * 1e-12)

    register_backend(
        BackendSpec(
            "unit_fake", "v1", 4095, True, lambda config, calibration: FakeStage()
        )
    )
    config = replace(CONFIG, board_id="unit_fake", shear_reference="center_reference")
    result = create_engine(config, outputs=("force", "centroid")).process(
        ObservationBatch(
            np.tile([5.0, 10.0, 3.0, 0.0, 0.0], (3, 1)),
            [0.0, 0.01, 0.02],
            ROUTES,
            units="volts",
        )
    )
    assert result.normal_force_n[-1, 0] == 42
    assert result.raw_package_force_n[-1, 0] == 54
    assert result.normal_centroid_mm[-1, 0, 0] == -0.875


def test_domain_failure_does_not_depend_on_chunk_size():
    values = np.tile([1.0, 1.1, 1.08, 2.49, 1.01, 1.1, 1.08], (5, 1)).T
    config = replace(CONFIG, board_id="testboard_7953")

    def run(sizes):
        engine = create_engine(config, calibration=parse_sensor_params(compact()))
        out = []
        start = 0
        for size in sizes:
            out.append(
                engine.process(
                    ObservationBatch(
                        values[start : start + size],
                        np.arange(start, start + size) * 0.001,
                        ROUTES,
                        units="volts",
                        connected_s=20e-6,
                        off_s=0.0009,
                        timing_source="verified_route_telemetry",
                        acquisition_signature="verified-test",
                    )
                )
            )
            start += size
        return out

    full = run([7])[0]
    chunks = run([1] * 7)
    for field in ("delta_force_n", "normal_force_n", "raw_channel_force_n"):
        np.testing.assert_array_equal(
            getattr(full, field), np.concatenate([getattr(r, field) for r in chunks])
        )


def test_invalid_rows_break_history_at_the_same_observation_in_all_chunkings():
    values = np.ones((8, 5)) * 1900
    values[3:5, 0] = np.nan

    def run(sizes):
        engine = create_engine(CONFIG)
        out = []
        start = 0
        for size in sizes:
            out.append(
                engine.process(
                    ObservationBatch(
                        values[start : start + size],
                        np.arange(start, start + size) * 0.001,
                        ROUTES,
                    )
                )
            )
            start += size
        return out

    whole = run([8])[0]
    parts = run([1] * 8)
    np.testing.assert_array_equal(
        whole.normal_force_n, np.concatenate([r.normal_force_n for r in parts])
    )
    assert whole.events == tuple(event for result in parts for event in result.events)


def test_subscribers_share_results_and_visibility_does_not_reset_active_session():
    from pzt_force_engine import create_shared_session

    session = create_shared_session(CONFIG)
    first, second = [], []
    session.subscribe("first", first.append)
    session.subscribe("second", second.append)
    batch = ObservationBatch(np.full((3, 5), 1800.0), np.arange(3) * 0.001, ROUTES)
    result = session.process(batch)
    assert first[0] is second[0] is result
    assert session.process(batch) is result and len(first) == 1
    session.unsubscribe("first")
    following = replace(batch, timestamps_s=np.arange(3, 6) * 0.001)
    assert session.process(following).generation == result.generation
    session.unsubscribe("second")
    assert session.process(replace(batch, timestamps_s=np.arange(6, 9) * 0.001)) is None
    session.subscribe("second", second.append)
    resumed = session.process(replace(batch, timestamps_s=np.arange(9, 12) * 0.001))
    assert resumed.generation > result.generation


def test_failed_processing_cannot_leave_partially_advanced_predictor_state():
    engine = create_engine(CONFIG)
    good = ObservationBatch(np.full((3, 5), 1800.0), np.arange(3) * 0.001, ROUTES)
    initial = engine.process(good)
    invalid_timing = replace(
        good, timestamps_s=np.arange(3, 6) * 0.001, pre_sample_s=-0.1
    )
    with pytest.raises(ValueError, match="timing"):
        engine.process(invalid_timing)
    resumed = engine.process(replace(good, timestamps_s=np.arange(6, 9) * 0.001))
    assert resumed.generation > initial.generation
    np.testing.assert_array_equal(resumed.delta_force_n[0], 0.0)
