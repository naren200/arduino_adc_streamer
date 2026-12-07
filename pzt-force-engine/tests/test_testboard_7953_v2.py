"""TestBoard_7953 v2 voltage model, timing contract and parameter records."""

import json
import math

import numpy as np
import pytest

from pzt_force_engine.boards.testboard_7953 import v2
from pzt_force_engine.boards.testboard_7953.v1.forward import ModelError as V1ModelError
from pzt_force_engine.boards.testboard_7953.v1.sensor_params import parse_sensor_params
from pzt_force_engine.boards.testboard_7953.v2 import sensor_params as sp, switch_delay as sd
from pzt_force_engine.boards.testboard_7953.v2.forward import (ElectricalParams, ModelError, decay_factor,
                                                               log_decay, predict_next, predict_recursive,
                                                               sensitivity_report)
from pzt_force_engine.boards.testboard_7953.v2.timing import (SclkTiming, TimingError, acquisition_ok,
                                                              intervals, intervals_checked,
                                                              intervals_from_cs_falls)

P = ElectricalParams(c_pz_f=80e-12, c_d_f=15e-12, r_m_ohm=470e3)


# ------------------------------------------------------------------------- algebra and units

def test_requested_algebra_term_by_term():
    t_l, t_m = 1.5e-6, 2.0e-6
    r_eff = 10e9 * 470e3 / (10e9 + 470e3)
    exp_rl = math.exp(-t_l / (10e9 * 80e-12))
    exp_reff = math.exp(-t_m / (r_eff * 95e-12))
    a = (80 / 95) * exp_rl * exp_reff
    assert P.c_tot_f == pytest.approx(95e-12)
    assert P.gamma == pytest.approx(80 / 95)
    assert P.r_eff_ohm == pytest.approx(r_eff)
    assert decay_factor(P, t_l, t_m) == pytest.approx(a, rel=1e-14)
    assert log_decay(P, t_l, t_m) == pytest.approx(math.log(a), rel=1e-14)
    v_t, v_inf = 0.4, 1.23
    expected = a * v_t + v_inf * (1 - a)
    assert predict_next(P, v_t, t_l, t_m, v_inf) == pytest.approx(expected, rel=1e-14)
    assert predict_next(P, v_t, t_l, t_m, v_inf) == pytest.approx(v_inf - a * (v_inf - v_t), rel=1e-14)


def test_default_leakage_is_ten_gigaohm():
    assert v2.DEFAULT_R_L_OHM == 10e9 and P.r_l_ohm == 10e9
    assert P.tau_leak_s == pytest.approx(0.8)   # 10 GOhm * 80 pF


def test_fixed_point_and_monotonic_approach_from_both_sides():
    t_l, t_m = np.full(400, 1e-6), np.full(400, 2e-6)
    for v0 in (0.0, 2.4):
        trace = predict_recursive(P, v0, t_l, t_m, 1.25)
        assert len(trace) == 401 and trace[0] == v0
        distance = np.abs(trace - 1.25)
        assert np.all(np.diff(distance) <= 0)                       # monotonic, no overshoot
        assert np.all(np.sign(trace[:-1] - 1.25) == np.sign(v0 - 1.25)) or distance[-1] < 1e-12
    assert predict_next(P, 1.25, 1e-6, 2e-6, 1.25) == pytest.approx(1.25)


def test_vector_scalar_equivalence_and_broadcast():
    rng = np.random.default_rng(1)
    v_t = rng.uniform(0, 2.5, 50)
    t_l = rng.uniform(0, 1e-3, 50)
    t_m = rng.uniform(1e-7, 1e-3, 50)
    v_inf = rng.uniform(1.2, 1.3, 50)
    vector = predict_next(P, v_t, t_l, t_m, v_inf)
    scalar = [predict_next(P, *args) for args in zip(v_t, t_l, t_m, v_inf)]
    np.testing.assert_allclose(vector, scalar, rtol=0, atol=0)
    assert isinstance(scalar[0], float)
    assert predict_next(P, v_t, 1e-6, 2e-6, 1.25).shape == (50,)


def test_recursive_uses_only_prior_predictions():
    t_l, t_m = np.array([1e-6, 2e-6, 3e-6]), np.array([2e-6, 1e-6, 5e-6])
    trace = predict_recursive(P, 0.3, t_l, t_m, 1.2)
    manual = [0.3]
    for tl, tm in zip(t_l, t_m):
        manual.append(predict_next(P, manual[-1], tl, tm, 1.2))
    np.testing.assert_allclose(trace, manual, rtol=1e-14)


def test_extreme_valid_values_do_not_overflow():
    tiny = ElectricalParams(1e-18, 1e-18, 1.0, 1.0)
    a = decay_factor(tiny, 1.0, 1.0)                                # exponent ~1e18: underflows to 0
    assert a == 0.0
    report = sensitivity_report(tiny, [1.0], [1.0])
    assert report["underflow_count"] == 1
    huge = ElectricalParams(1.0, 1e-30, 1e30, 1e30)
    assert 0.0 < decay_factor(huge, 1e-9, 1e-9) <= 1.0
    assert 0 < decay_factor(P, 0.0, 1e-12) < 1


def test_invalid_inputs_rejected():
    for bad in (0.0, -1e-12, float("nan"), float("inf"), True):
        with pytest.raises(ModelError):
            ElectricalParams(bad, 1e-12, 1e5)
    with pytest.raises(ModelError):
        decay_factor(P, -1e-9, 1e-6)
    with pytest.raises(ModelError):
        decay_factor(P, 1e-6, 0.0)
    with pytest.raises(ModelError):
        predict_next(P, float("nan"), 1e-6, 1e-6, 1.25)
    with pytest.raises(ModelError):
        predict_next(P, 0.5, 1e-6, 1e-6, float("inf"))


def test_sensitivity_report_leak_term():
    report = sensitivity_report(P, [1e-6, 50e-6], [2e-6, 2e-6])
    assert report["leak_term_max"] == pytest.approx(50e-6 / 0.8)
    assert report["underflow_count"] == 0


# --------------------------------------------------------------------------- timing contract

def test_delta_mux_is_second_falling_edge_mode0():
    sclk = SclkTiming(20e6, cs_to_first_rising_s=25e-9)
    assert sclk.t_sclk_s == pytest.approx(50e-9)
    assert sclk.delta_mux_s == pytest.approx(25e-9 + 1.5 * 50e-9)       # == capfit's fcd + 1.5 / f
    # The 2*T_SCLK shorthand is exact only when CS-to-first-rising is half a period (50 % duty):
    assert SclkTiming(20e6, 25e-9).delta_mux_s == pytest.approx(2 * 50e-9)       # 25 ns = T/2 at 20 MHz
    assert SclkTiming(10e6, 50e-9).delta_mux_s == pytest.approx(2 * 100e-9)
    assert SclkTiming(10e6, 25e-9).delta_mux_s == pytest.approx(175e-9)           # not 2*T = 200 ns


def test_non_50_percent_duty_cycle():
    sclk = SclkTiming(10e6, cs_to_first_rising_s=30e-9, high_fraction=0.4)
    assert sclk.delta_mux_s == pytest.approx(30e-9 + 100e-9 + 40e-9)
    with pytest.raises(TimingError):
        SclkTiming(10e6, high_fraction=1.0)


def test_intervals_independent_lags_and_identities():
    delta = SclkTiming(20e6, 25e-9).delta_mux_s
    base_l, base_m = 1.4e-6, 1.4e-6
    t_l0, t_m0 = intervals(base_l, base_m, delta)
    assert float(t_l0) == pytest.approx(base_l + delta) and float(t_m0) == pytest.approx(base_m - delta)
    # Increasing only Lag_m changes only T_m; only Lag_l changes only T_l.
    t_l1, t_m1 = intervals(base_l, base_m + 10e-6, delta)
    assert float(t_l1) == pytest.approx(float(t_l0)) and float(t_m1) == pytest.approx(float(t_m0) + 10e-6)
    t_l2, t_m2 = intervals(base_l + 10e-6, base_m, delta)
    assert float(t_m2) == pytest.approx(float(t_m0)) and float(t_l2) == pytest.approx(float(t_l0) + 10e-6)
    # T_l + T_m = C - A; CS periods may differ.
    a, b, c = np.array([0.0]), np.array([1.7e-6]), np.array([4.1e-6])
    t_l, t_m = intervals_from_cs_falls(a, b, c, delta)
    assert (t_l + t_m)[0] == pytest.approx(4.1e-6)
    assert t_l[0] == pytest.approx(1.7e-6 + delta)


def test_invalid_schedule_detected():
    t_l, t_m, valid = intervals_checked([1e-6, 1e-6, float("nan")], [50e-9, 2e-6, 1e-6], 100e-9)
    assert list(valid) == [False, True, False]
    with pytest.raises(TimingError):
        intervals([1e-6], [50e-9], 100e-9)


def test_acquisition_check_is_separate_from_t_m():
    sclk = SclkTiming(20e6, 25e-9)
    assert not acquisition_ok(0.9e-6, sclk)
    assert acquisition_ok(1.0e-6, sclk)
    slow = SclkTiming(1e6, 25e-9)
    assert not acquisition_ok(13.2e-6, slow) and acquisition_ok(13.4e-6, slow)


# ----------------------------------------------------------------------- parameter records

def _record(**route_overrides):
    entry = sp.build_route_entry(2, 5, P, r_m_source="settings bias table 2:5", c_pz_origin="fit",
                                 c_d_origin="entered", status="ACCEPTED", t_m_range_s=(1e-6, 5e-5))
    entry.update(snapshot_id='snapshot',analysis_id='fit-1',session='session',
                 acquired_at_range=['2026-12-01T00:00:00Z','2026-12-01T00:00:01Z'],
                 fitted_at='2026-12-01T00:00:02Z',v_fit_range_v=[.1,1.25],
                 delta_mux=dict(value_s=128e-9,uncertainty_s=10e-9,method='measured_software_launch+lpspi_ccr'))
    entry.update(route_overrides)
    return sp.build_v2_params_record({"2:5": entry}, board_instance="bench-A", revision="r1", array_labels={"1": "TEST-1", "2": "TEST-2"}, layout_hash="test-layout", mapping={"2:5":dict(array=1,pzt="PZT2",position="B")})


def test_params_round_trip_atomic(tmp_path):
    path = tmp_path / "p.json"
    parsed = sp.save_v2_params(path, _record())
    loaded = sp.load_v2_params(path)
    assert loaded.sha256 == parsed.sha256 and loaded.board_backend_version == "v2"
    route = loaded.route(2, 5)
    assert route.electrical == P and route.c_pz_origin == "fit" and route.c_d_origin == "entered"
    assert route.t_m_range_s == (1e-6, 5e-5)
    assert not list(tmp_path.glob("*.tmp"))
    with pytest.raises(ModelError):
        loaded.route(2, 6)
    assert loaded.route(2, 6, mapped_from="2:5").route == "2:5"


@pytest.mark.parametrize("change", [
    {"c_pz_f": 0.0}, {"c_d_f": -1e-12}, {"r_l_ohm": 0}, {"r_m_ohm": "x"}, {"c_pz_origin": "guess"},
    {"input": 15},
])
def test_params_reject_bad_route(change):
    record = _record(**change)
    if "input" in change:
        record["routes"] = {"2:15": record["routes"]["2:5"]}
    with pytest.raises(ModelError):
        sp.parse_v2_params(record)


def test_params_reject_incompatible_records(tmp_path):
    record = _record()
    for key, value in (("board_backend_version", "v1"), ("voltage_model_revision", "other"),
                       ("schema_version", 99), ("adc_bits", 16)):
        bad = json.loads(json.dumps(record))
        bad[key] = value
        with pytest.raises(ModelError):
            sp.parse_v2_params(bad)
    bad = json.loads(json.dumps(record))
    bad["board"]["board_type"] = "PCB17"
    with pytest.raises(ModelError):
        sp.parse_v2_params(bad)
    # A failed save leaves no file behind.
    with pytest.raises(ModelError):
        sp.save_v2_params(tmp_path / "bad.json", bad)
    assert not (tmp_path / "bad.json").exists()


def test_v1_and_v2_records_are_not_interchangeable():
    v1_like = {"format": "captest-sensor-params-2", "schema_version": 3, "board": {"board_type": "TestBoard_7953"}}
    with pytest.raises(ModelError, match="v1 SensorParams"):
        sp.parse_v2_params(v1_like)
    with pytest.raises(V1ModelError):
        parse_sensor_params(_record())


def test_voltage_route_model_is_voltage_only():
    model = v2.VoltageRouteModel(P, "2:5")
    assert model.supports_force is False and v2.SUPPORTS_FORCE is False
    assert model.predict_next(0.5, 1e-6, 2e-6, 1.25) == predict_next(P, 0.5, 1e-6, 2e-6, 1.25)
    with pytest.raises(NotImplementedError):
        model.force()


def test_v2_is_not_registered_as_a_force_stage():
    from pzt_force_engine import registry
    text = open(registry.__file__, encoding="utf-8").read()
    assert "testboard_7953.v2" not in text and "v2.forward" not in text


def test_params_with_old_timing_names_are_obsolete():
    record = _record(t_e_range_s=[2e-6, 4e-5])
    del record["routes"]["2:5"]["t_l_range_s"]
    with pytest.raises(ModelError, match="Obsolete"):
        sp.parse_v2_params(record)


def test_switch_delay_parts_and_kinds():
    clock = sd.LpspiClock.from_ccr(10 | (5 << 8) | (5 << 16), 240e6)        # 20 MHz, PCSSCK 5
    launch = sd.SoftwareLaunch(600e6, counter_overhead_cycles=2, poll_cycles=8, cs_to_tdr_cycles=5,
                               launch_cycles=20, frames=32)
    est = sd.estimate(clock, launch)
    assert est.method == sd.METHOD_MEASURED and clock.spi_hz == pytest.approx(20e6)
    assert launch.cs_to_tdr_s == pytest.approx(3 / 600e6)                    # counter read removed
    assert launch.launch_s == pytest.approx((20 - 2 - 4) / 600e6)             # and half a poll
    assert est.cs_to_first_rising_s == pytest.approx(3 / 600e6 + 14 / 600e6 + 6 / 240e6)
    assert est.delta_mux_s == pytest.approx(est.cs_to_first_rising_s + 1.5 * 12 / 240e6)
    kinds = {name: c["kind"] for name, c in est.components.items()}
    assert kinds["cs_to_tdr_s"] == sd.MEASURED and kinds["pcs_to_sck_s"] == sd.CONFIGURED
    assert kinds["cs_to_first_rising_s"] == sd.CALCULATED and est.uncertainty_s > 0
    assert len(est.unverified) == 3 and not est.as_dict()["physical_connection_time_verified"]
    assert est.sclk.delta_mux_s == pytest.approx(est.delta_mux_s)


def test_switch_delay_without_measurement_is_assumed_and_flagged():
    est = sd.estimate(sd.LpspiClock.from_divider_formula(5_000_000))
    assert est.method == sd.METHOD_CONFIGURED and est.components["software_launch_s"]["kind"] == sd.ASSUMED
    assert est.components["pcs_to_sck_s"]["kind"] == sd.CALCULATED and est.notes


def test_odd_divider_duty_uncertainty():
    odd = sd.estimate(sd.LpspiClock.from_divider_formula(18_461_539))         # divider 13
    even = sd.estimate(sd.LpspiClock.from_divider_formula(20e6))
    assert odd.components["sclk_high_s"]["uncertainty_s"] == pytest.approx(0.5 / 240e6)
    assert even.components["sclk_high_s"]["uncertainty_s"] == 0.0


# ----------------------------------------------------------------- voltage-dependent C_d (rev 2)

PK = ElectricalParams(c_pz_f=100e-12, c_d_f=6.6e-12, r_m_ohm=1e6, r_l_ohm=1e9, k_cd_per_v=0.65)


def test_voltage_dependent_c_d_algebra():
    v_t, t_l, t_m, v_inf = 0.2, 4.4e-6, 3.0e-6, 1.24
    c_d = 6.6e-12 * (1 + 0.65 * (1.25 - v_t))
    c_tot = 100e-12 + c_d
    r_eff = 1e9 * 1e6 / (1e9 + 1e6)
    a = 100e-12 / c_tot * math.exp(-t_l / (1e9 * 100e-12)) * math.exp(-t_m / (r_eff * c_tot))
    assert PK.c_d_at(v_t) == pytest.approx(c_d, rel=1e-14)
    assert PK.gamma_at(v_t) == pytest.approx(100e-12 / c_tot, rel=1e-14)
    assert decay_factor(PK, t_l, t_m, v_t) == pytest.approx(a, rel=1e-13)
    assert predict_next(PK, v_t, t_l, t_m, v_inf) == pytest.approx(v_inf - a * (v_inf - v_t), rel=1e-13)
    # At V_ref the constant-C_d values apply; the reported c_tot_f / gamma are those at V_ref.
    assert PK.c_d_at(1.25) == pytest.approx(PK.c_d_f) and PK.gamma == pytest.approx(PK.gamma_at(1.25))


def test_k_zero_is_revision_1_exactly():
    p0 = ElectricalParams(80e-12, 15e-12, 470e3)
    assert p0.k_cd_per_v == 0.0 and not p0.voltage_dependent
    v = np.linspace(0.05, 2.4, 9)
    assert np.array_equal(predict_next(p0, v, 1e-6, 2e-6, 1.25), predict_next(P, v, 1e-6, 2e-6, 1.25))
    assert decay_factor(p0, 1e-6, 2e-6) == decay_factor(P, 1e-6, 2e-6)


def test_voltage_dependent_decay_needs_v_t_and_positive_c_d():
    with pytest.raises(ModelError, match="pass v_t"):
        decay_factor(PK, 1e-6, 2e-6)
    steep = ElectricalParams(100e-12, 6.6e-12, 1e6, k_cd_per_v=-2.0)     # C_d(0.5 V) < 0
    with pytest.raises(ModelError, match="not positive"):
        predict_next(steep, 0.5, 1e-6, 2e-6, 1.25)
    with pytest.raises(ModelError):
        ElectricalParams(100e-12, 6.6e-12, 1e6, k_cd_per_v=float("nan"))


def test_recursive_with_voltage_dependent_c_d_steps_from_predictions():
    tl, tm = np.full(30, 4e-6), np.full(30, 3e-6)
    rec = predict_recursive(PK, 0.1, tl, tm, 1.24)
    for k in range(30):
        assert rec[k + 1] == pytest.approx(predict_next(PK, rec[k], tl[k], tm[k], 1.24), rel=1e-14)


def test_params_k_round_trip_and_revision_1_is_obsolete(tmp_path):
    entry = sp.build_route_entry(2, 5, PK, r_m_source="bias", c_pz_origin="fit", c_d_origin="fit")
    record = sp.build_v2_params_record({"2:5": entry}, array_labels={"1": "TEST-1", "2": "TEST-2"}, layout_hash="test-layout", mapping={"2:5":dict(array=1,pzt="PZT2",position="B")})
    assert record["voltage_model_revision"] == v2.MODEL_REVISION
    assert sp.parse_v2_params(record).route(2, 5).electrical == PK
    old = json.loads(json.dumps(_record()))
    old["voltage_model_revision"] = "testboard7953-v2-redistribution-rc-1"
    for key in ("k_cd_per_v", "v_cd_ref_v"):
        old["routes"]["2:5"].pop(key)
    with pytest.raises(ModelError, match="Obsolete"):
        sp.parse_v2_params(old)
    assert ElectricalParams.from_dict({"c_pz_f": 80e-12, "c_d_f": 15e-12, "r_m_ohm": 470e3}) == P
