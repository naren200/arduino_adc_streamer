"""v2_test timing, naming and acceptance improvements (2026-11-24): T_e -> T_l compatibility,
per-channel loaded parameters, Vmid rejection, identifiability from T_m or T_l, the 95 % fit
window, separately measured phase periods, the configuration-specific switch delay, the batch
duration check and the timing metadata.

These are software and simulator tests. They check the arithmetic, the bookkeeping and the
plumbing; they are not evidence that the estimated MUX switching instant matches the hardware.
"""

import json
import math
from pathlib import Path

import numpy as np
import pytest

from captest import v2_fit as vf, v2_io, v2_protocol as vp, v2_test as vt
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.sim import SimConfig, SimulatedDevice
from captest.simbase import SimLink
from pzt_force_engine.boards.testboard_7953.v2 import switch_delay as sd
from pzt_force_engine.boards.testboard_7953.v2.forward import ElectricalParams
from pzt_force_engine.boards.testboard_7953.v2.timing import intervals


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))


def rig(**config):
    clock = VirtualClock()
    device = SimulatedDevice(SimConfig(**config), clock=clock)
    return CapTestClient(SimLink(device)), device, clock


def acquire(client, cond, frames=600, park=32, adc=2, channel=5, setup=None, timing=True):
    """One capv2 record analysed the way the Acquirer does it (capv2timing first when available)."""
    assert client.set_spi_clock(cond.command_spi_hz)
    reply = client.v2_timing(adc) if timing else None
    record, chunks, info = client.v2_record(adc, channel, park, frames, cond.lag_m_ns, cond.lag_l_ns, 25)
    setup = setup or vt.V2TestSetup()
    t = vt.make_transient(record, chunks, info, cond, (adc, channel), "fit", 0, 1, vt.datetime.now(), 2.5,
                          470e3, "sim", setup, switch_timing=reply, firmware={"version": "sim"})
    return t


def small_setup(**kw):
    kw.setdefault("routes", [(2, 5)])
    kw.setdefault("conditions", [vt.Condition(20_000_000, 0, 0, "production"),
                                 vt.Condition(20_000_000, 10, 0, "production")])
    kw.setdefault("repeats", 1)
    kw.setdefault("pilot", False)
    kw.setdefault("rest_s", 0.5)
    return vt.V2TestSetup(**kw)


def bias(device):
    return lambda adc, ch: (device.r_actual["%d:%d" % (adc, ch)], "simulated R_bias")


# ------------------------------------------------------------------ 1. T_e -> T_l compatibility

def test_old_names_load():
    cond = vt.Condition.from_dict({"spi_hz": 20_000_000, "lag_m_us": 2.0, "lag_e_us": 7.0, "scenario": "custom"})
    assert cond.lag_l_us == 7.0 and "_l7us" in cond.ident
    setup = vt.V2TestSetup.from_dict({"conditions": [{"spi_hz": 10_000_000, "lag_m_us": 1.0, "lag_e_us": 3.0}],
                                      "fit_margin_samples": 8, "window_threshold_lsb": 3.0})
    assert setup.conditions[0].lag_l_us == 3.0
    info = vp.parse_v2_info("# capv2 layout=1 run=0x1 adc=2 channel=5 park=16 pattern=8 lag_m_ns=0 lag_e_ns=500 "
                            "guard_ns=200 fcd_ns=25 spi_clock_hz=20000000 frames=24 chunks=1 frames_per_chunk=336")
    assert info["lag_l_ns"] == 500 and info["pattern_cycles"] is None and info["ccr"] is None
    snap = vt.ParamSnapshot.from_dict({"id": "x", "route": [2, 5], "c_pz_origin": "fit", "c_d_origin": "fit",
                                       "params": {"c_pz_f": 8e-11, "c_d_f": 1.4e-11, "r_m_ohm": 4.7e5,
                                                  "r_l_ohm": 1e10},
                                       "t_e_range_s": [1e-6, 2e-6]})
    assert snap.t_l_range_s == (1e-6, 2e-6)


def test_firmware_1_11_records_still_analyse():
    client, device, _ = rig(firmware_version="1.11.0")
    caps = client.v2_caps()
    assert not vt.timing_supported(caps) and client.v2_timing(2) is None
    t = acquire(client, vt.Condition(20_000_000, 2, 1), timing=False)
    assert "lag_e_ns=" in t.info_line and t.info["lag_l_ns"] == 1000
    a = t.analysis
    assert a.switch.method == sd.METHOD_CONFIGURED and a.batch["status"] == "UNAVAILABLE"
    assert vt.BATCH_TIMING_MISMATCH not in a.flags


def test_legacy_record_keeps_its_timing_and_is_recalculated(tmp_path):
    client, device, _ = rig()
    t = acquire(client, vt.Condition(5_000_000, 0, 0))
    v2_io.save_record(t, tmp_path)
    path = Path(t.path)
    doc = json.loads(path.read_text())
    # Rewrite it the way a 2026-11-23 file looked: old names, timing revision 1, 25 ns universal delay.
    doc["condition"]["lag_e_us"] = doc["condition"].pop("lag_l_us")
    doc["sclk"] = {"timing_revision": "testboard7953-v2-timing-1", "cs_to_first_rising_ns": 25,
                   "sclk_high_fraction": 0.5, "delta_mux_s": 25e-9 + 1.5 / 5e6}
    doc.pop("switch_timing")
    path.write_text(json.dumps(doc))
    old = v2_io.load_record(path, vt.V2TestSetup())
    assert old.legacy_timing["method"] == "legacy_first_clock_delay"
    assert old.legacy_timing["delta_mux_s"] == pytest.approx(25e-9 + 1.5 / 5e6)
    # Recalculated from the raw frames with the configuration-specific estimate (CCR from the info line).
    assert old.analysis.switch.method == sd.METHOD_CONFIGURED
    assert old.analysis.delta_mux_s > old.legacy_timing["delta_mux_s"] + 50e-9      # PCSSCK at 5 MHz ~ 100 ns
    assert old.analysis.legacy_switch.legacy and "legacy timing kept" in vt.timing_report_text(old)
    current = v2_io.load_record(Path(v2_io.save_record(t, tmp_path / "new")), vt.V2TestSetup())
    assert current.legacy_timing is None and current.analysis.switch.method == sd.METHOD_MEASURED


# ------------------------------------------------------------------ 2. loaded parameters per channel

def loaded_snapshot(route, c_pz, c_d, r_m):
    return vt.snapshot_from_values(route, ElectricalParams(c_pz, c_d, r_m), vf.LOADED, vf.LOADED, "sim", "file")


def test_loaded_parameters_never_cross_channels():
    session = vt.V2Session("TestBoard_7953", 2.5, small_setup())
    session.routes_info = {"2:5": {"r_m_ohm": 470e3, "r_m_source": "x"}, "2:6": {"r_m_ohm": 470e3, "r_m_source": "x"}}
    session.set_loaded(loaded_snapshot((2, 5), 80e-12, 14e-12, 470e3))
    cfg = vt.fit_config_for(session, (2, 5), c_pz_mode=vf.LOADED, c_pz_value_f=1e-9)
    assert cfg.c_pz_value_f == 80e-12                     # the route's own value, not the one passed in
    with pytest.raises(vt.V2TestError, match="A2:6"):
        vt.fit_config_for(session, (2, 6), c_pz_mode=vf.LOADED)
    mapped = loaded_snapshot((2, 6), 70e-12, 14e-12, 470e3)
    mapped.mapped_from = "2:5"                            # explicit mapping is allowed
    session.set_loaded(mapped)
    assert vt.fit_config_for(session, (2, 6), c_d_mode=vf.LOADED).c_d_value_f == 14e-12
    session.routes_info["2:6"]["r_m_ohm"] = 1e6
    with pytest.raises(vt.V2TestError, match="R_m"):
        session.loaded_for((2, 6))


def test_multi_channel_run_uses_each_channels_loaded_values_and_refuses_missing():
    client, device, clock = rig()
    routes = [(2, 5), (2, 6)]
    setup = small_setup(routes=routes)
    session = vt.V2Session("TestBoard_7953", 2.5, setup)
    session.set_loaded(loaded_snapshot((2, 5), 81e-12, 14e-12, device.r_actual["2:5"]))
    with pytest.raises(vt.V2TestError, match="missing for A2:6"):
        vt.run_session(client, session, clock=clock, store=False, bias_lookup=bias(device),
                       fit_modes={"c_pz_mode": vf.LOADED})
    assert not session.transients                         # refused before anything was measured
    session.set_loaded(loaded_snapshot((2, 6), 66e-12, 14e-12, device.r_actual["2:6"]))
    vt.run_session(client, session, clock=clock, store=False, bias_lookup=bias(device),
                   fit_modes={"c_pz_mode": vf.LOADED})
    assert session.fits[(2, 5)].params.c_pz_f == 81e-12 and session.fits[(2, 6)].params.c_pz_f == 66e-12
    # Reanalysis follows the same rule.
    del session.loaded["2:6"]
    with pytest.raises(vt.V2TestError):
        session.analyse_route((2, 6), vt.fit_config_for(session, (2, 6), c_pz_mode=vf.LOADED))


# ------------------------------------------------------------------ 3. invalid Vmid never accepted

def test_vmid_flags_exclude_records_and_block_acceptance():
    client, device, clock = rig(noise_lsb=1.0)
    setup = small_setup(conditions=vt.build_matrix(vt.preset_conditions("production", [20_000_000])), repeats=2)
    session = vt.V2Session("TestBoard_7953", 2.5, setup)
    vt.run_session(client, session, clock=clock, store=False, bias_lookup=bias(device))
    assert session.fits[(2, 5)].status == [vf.ACCEPTED]
    t = next(t for t in session.transients if t.usable_for_fit())
    t.analysis.flags.append(vt.VMID_RESET_OFFSET)
    assert not t.usable_for_fit() and t.exclusion_reason() == vt.VMID_RESET_OFFSET
    assert t.record.n_frames and len(t.analysis.sensor_v)          # raw data and flags kept for review
    refit, _ = session.analyse_route((2, 5), vt.fit_config_for(session, (2, 5)), kind="refit")
    assert any(reason == vt.VMID_RESET_OFFSET for reason in session.analyses[-1]["excluded"].values())
    # Even if such a record reaches the fit (e.g. by hand), the result cannot be ACCEPTED.
    good = [vf.inputs_from_transient(x) for x in session.transients if x.usable_for_fit()]
    bad = vf.fit_channel(good + [vf.inputs_from_transient(t)], vt.fit_config_for(session, (2, 5)))
    assert vf.VMID_INVALID in bad.status and vf.ACCEPTED not in bad.status


# ------------------------------------------------------------------ 4. identifiability from T_m and T_l

def generate(t_cs_l, t_cs_m, *, c_pz=80e-12, c_d=14e-12, r_m=470e3, r_l=1e6, n=160, noise_lsb=0.0, seed=0):
    """Event model in the requested convention (independent of the engine predictor)."""
    rng = np.random.default_rng(seed)
    lsb = 2.5 / 4096
    c_tot = c_pz + c_d
    r_eff = r_l * r_m / (r_l + r_m)
    target = 1.25 * r_l / (r_l + r_m)
    v_s, node, out = 0.05, None, []
    for _ in range(n):
        if node is not None:
            v_s = node
        v_s *= math.exp(-t_cs_l / (r_l * c_pz))
        node = c_pz / c_tot * v_s + c_d / c_tot * 1.25
        node = target + (node - target) * math.exp(-t_cs_m / (r_eff * c_tot))
        out.append(node)
    v = np.array(out) + rng.normal(0, noise_lsb * lsb, n)
    if noise_lsb:
        v = np.round(v / lsb) * lsb
    v_inf = float(np.median(v[-30:]))
    keep = slice(0, 60)
    return vf.FitInput("l%g_r%d" % (t_cs_l * 1e6, seed), "l%g" % (t_cs_l * 1e6), v[:-1][keep], v[1:][keep],
                       np.full(n - 1, t_cs_l)[keep], np.full(n - 1, t_cs_m)[keep], v_inf, 1e-5,
                       noise_lsb * lsb, lsb, seed)


def test_t_l_variation_alone_identifies_both_capacitances():
    """T_m held, T_l varied over the leakage time constant (R_l 1 MOhm here so tau_l = 80 us)."""
    inputs = [generate(t_l, 2e-6, noise_lsb=0.5, seed=r) for t_l in (2e-6, 40e-6, 120e-6, 300e-6) for r in range(2)]
    result = vf.fit_channel(inputs, vf.FitConfig(r_m_ohm=470e3, r_l_ohm=1e6, n_boot=10))
    assert result.identifiability["n_timing_conditions"] == 4 and result.contrast == pytest.approx(0.0)
    assert result.contrast_t_l > 1.0
    assert result.status == [vf.ACCEPTED], result.notes
    assert result.params.c_pz_f == pytest.approx(80e-12, rel=0.03)
    assert result.params.c_d_f == pytest.approx(14e-12, rel=0.1)
    assert result.initializer.get("axis") == "t_l"


def test_no_timing_variation_is_still_underdetermined():
    inputs = [generate(2e-6, 2e-6, noise_lsb=1.0, seed=r) for r in range(3)]
    result = vf.fit_channel(inputs, vf.FitConfig(r_m_ohm=470e3, r_l_ohm=1e6, n_boot=10))
    assert vf.UNDERDETERMINED in result.status and vf.ACCEPTED not in result.status


# ------------------------------------------------------------------ 5. fit window to 95 % of the transition

def window_for(sv, v_inf, sustain=3, tail_start=None):
    n = len(sv)
    tail_start = n - 10 if tail_start is None else tail_start
    settling = vt.Settling("SETTLED", 5, tail_start=tail_start)
    vinf = vt.Baseline(10, v_inf, 1e-4, 1e-5, 0.0, True)
    ok = np.ones(n, dtype=bool)
    link = np.ones(n - 1, dtype=bool)
    return vt._fit_window(np.asarray(sv, float), ok, link, [""] * (n - 1), settling, vinf,
                          vt.V2TestSetup(fit_sustain_samples=sustain))


def test_fit_window_ends_at_sustained_95_percent_crossing():
    v_inf, v0 = 1.0, 2.0                                   # 95 % reached when |V - V_inf| <= 0.05
    sv = v_inf + (v0 - v_inf) * 0.7 ** np.arange(40)       # 0.7^9 = 0.040 -> sample 9 is the first inside
    sv[6] = v_inf + 0.04                                   # a noisy early dip inside the band (not sustained)
    mask, reasons, window = window_for(sv, v_inf)
    assert window["cutoff_index"] == 9 and window["sustained"] and window["v0"] == v0
    assert np.flatnonzero(mask).max() == 8                 # the last transition ends at the crossing sample
    assert mask[:9].all() and not mask[9:].any()
    assert reasons[9] == "after_95pct_settling" and reasons[-1] == "baseline_window"
    assert window["limit_v"] == pytest.approx(0.05 * abs(v0 - v_inf))


def test_fit_window_never_sustained_falls_back_and_says_so():
    v_inf = 1.0
    sv = np.array([2.0, 1.5, 1.04, 1.2, 1.03, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2])
    mask, _reasons, window = window_for(sv, v_inf, tail_start=12)
    assert window["sustained"] is False and window["cutoff_index"] == 2 and np.flatnonzero(mask).max() == 1


def test_analysis_marks_fit_samples_and_keeps_full_trace():
    client, device, _ = rig()
    t = acquire(client, vt.Condition(20_000_000, 2, 0))
    a = t.analysis
    first = a.fit_window["first_index"]
    cutoff = a.fit_window["cutoff_index"]
    assert np.array_equal(a.fit_sample_index, np.arange(first, cutoff + 1))
    assert abs(a.sensor_v[cutoff] - a.v_inf) <= 0.05 * abs(a.sensor_v[first] - a.v_inf)
    assert cutoff < a.settling.tail_start < len(a.sensor_v)    # tail recorded and used for V_inf
    csv = v2_io.samples_csv_text(t).splitlines()
    assert csv[0].endswith("fit_sample") and sum(line.endswith(",1") for line in csv[1:]) == cutoff - first + 1


# ------------------------------------------------------------------ 6. separately measured phase periods

@pytest.mark.parametrize("lag_m,lag_l", [(0, 0), (0, 25), (25, 0), (3, 40)])
def test_phase_periods_are_measured_individually(lag_m, lag_l):
    client, device, _ = rig(frame_jitter_ns=0.0, v2_pause_us=(0.0, 0.0))
    t = acquire(client, vt.Condition(10_000_000, lag_m, lag_l))
    a = t.analysis
    base = 16 / a.switch.spi_hz_actual + t.record.guard_ns * 1e-9 + device.config.overhead_ns * 1e-9
    assert np.median(a.t_cs_l) == pytest.approx(base + lag_l * 1e-6, abs=5e-9)
    assert np.median(a.t_cs_m) == pytest.approx(base + lag_m * 1e-6, abs=5e-9)
    # No common scaling: each transition keeps its own period, shifted by the same delta_mux.
    np.testing.assert_allclose(a.t_m, a.t_cs_m - a.delta_mux_s)
    np.testing.assert_allclose(a.t_l, a.t_cs_l + a.delta_mux_s)
    assert a.phases["overhead_l_s"] == pytest.approx(device.config.overhead_ns * 1e-9, abs=5e-9)
    assert a.phases["overhead_m_s"] == pytest.approx(device.config.overhead_ns * 1e-9, abs=5e-9)


def test_interrupt_pauses_land_in_the_disconnected_period_only():
    client, device, _ = rig(frame_jitter_ns=0.0, v2_pause_us=(4.0, 4.0))
    t = acquire(client, vt.Condition(20_000_000, 0, 0), frames=12000)
    a = t.analysis
    assert t.record.max_pause_cycles > 0
    assert a.t_cs_l.max() - np.median(a.t_cs_l) == pytest.approx(4e-6, abs=20e-9)
    assert a.t_cs_m.max() - np.median(a.t_cs_m) < 10e-9


# ------------------------------------------------------------------ 7. configuration-specific switch delay

@pytest.mark.parametrize("spi_hz,pcssck", [(20_000_000, 5), (10_000_000, 11), (5_000_000, 23), (7_000_000, 16)])
def test_divider_and_pcs_to_sck_delay(spi_hz, pcssck):
    clock = sd.LpspiClock.from_divider_formula(spi_hz)
    assert clock.pcssck == pcssck and clock.divider == clock.sckdiv + 2
    assert clock.pcs_to_sck_s == pytest.approx((pcssck + 1) / 240e6)
    assert sd.LpspiClock.from_ccr(clock.sckdiv | clock.dbt << 8 | clock.pcssck << 16, 240e6).pcssck == pcssck


@pytest.mark.parametrize("spi_hz", [20_000_000, 10_000_000, 5_000_000])
def test_measured_estimate_matches_the_simulated_launch(spi_hz):
    client, device, _ = rig()
    t = acquire(client, vt.Condition(spi_hz, 0, 0))
    est = t.analysis.switch
    assert est.method == sd.METHOD_MEASURED
    assert est.components["cs_to_tdr_s"]["kind"] == sd.MEASURED and est.components["pcs_to_sck_s"]["kind"] == sd.CONFIGURED
    truth = device.v2.true_delta_mux_s()
    assert abs(est.delta_mux_s - truth) <= est.uncertainty_s + 2e-9
    # The universal 25 ns is off by the configuration-specific part at slow clocks.
    assert abs(t.analysis.legacy_switch.delta_mux_s - truth) > (10e-9 if spi_hz < 20_000_000 else 0)


def test_instrumentation_overhead_is_removed():
    a = acquire(rig(v2_counter_overhead_cycles=2, seed=3)[0], vt.Condition(10_000_000, 0, 0)).analysis.switch
    b = acquire(rig(v2_counter_overhead_cycles=12, seed=3)[0], vt.Condition(10_000_000, 0, 0)).analysis.switch
    assert a.delta_mux_s == pytest.approx(b.delta_mux_s, abs=1e-12)


def test_hidden_latency_stays_unverified():
    """A latency software cannot see shifts the truth, not the estimate; the report says so."""
    client, device, _ = rig(v2_unverified_delay_ns=15.0)
    est = acquire(client, vt.Condition(20_000_000, 0, 0)).analysis.switch
    assert device.v2.true_delta_mux_s() - est.delta_mux_s == pytest.approx(15e-9, abs=est.uncertainty_s + 2e-9)
    names = {u["name"] for u in est.unverified}
    assert {"gpio_store_to_cs_pin", "ads7953_mux_switching"} <= names
    assert est.as_dict()["physical_connection_time_verified"] is False


def test_delta_mux_moves_t_m_and_t_l_oppositely():
    t_cs_l, t_cs_m = np.array([1.2e-6, 3e-6]), np.array([1.4e-6, 9e-6])
    l1, m1 = intervals(t_cs_l, t_cs_m, 100e-9)
    l2, m2 = intervals(t_cs_l, t_cs_m, 140e-9)
    np.testing.assert_allclose(m1 - m2, 40e-9)
    np.testing.assert_allclose(l2 - l1, 40e-9)
    np.testing.assert_allclose(l1 + m1, l2 + m2)


# ------------------------------------------------------------------ 8. batch duration consistency

def test_batch_check_ok_with_exact_boundaries():
    client, device, _ = rig()
    t = acquire(client, vt.Condition(20_000_000, 3, 7), frames=400)
    b = t.analysis.batch
    assert b["status"] == "OK" and abs(b["difference_cycles"]) <= vt.BATCH_TOLERANCE_CYCLES
    assert b["intervals_expected"] == b["intervals_reported"] == 400 and b["n_l"] == b["n_m"] == 200
    # The two phase sums differ by exactly the lag difference per interval (within jitter).
    lag_diff_cycles = (7 - 3) * 1e-6 * t.record.cpu_hz * 200
    assert b["sum_l_cycles"] - b["sum_m_cycles"] == pytest.approx(lag_diff_cycles, rel=0.01)


def test_batch_check_flags_missing_overhead_and_wrong_count():
    client, _, _ = rig(v2_batch_fault_cycles=500)
    t = acquire(client, vt.Condition(20_000_000, 0, 0))
    assert t.analysis.batch["status"] == "MISMATCH" and vt.BATCH_TIMING_MISMATCH in t.analysis.flags
    assert not t.usable_for_fit()
    client, _, _ = rig(v2_drop_interval=True)
    t = acquire(client, vt.Condition(20_000_000, 0, 0))
    assert t.analysis.batch["status"] == "INTERVAL_COUNT_MISMATCH"


def test_batch_check_cannot_see_delta_mux():
    client, _, _ = rig()
    t = acquire(client, vt.Condition(20_000_000, 2, 2))
    other = vt.analyze_record(t.record, 2.5, vt.V2TestSetup(sclk_high_fraction=0.3), t.condition, info=t.info)
    assert other.delta_mux_s != t.analysis.delta_mux_s
    assert other.batch == t.analysis.batch
    assert "cancels" in t.analysis.batch["note"]


def test_batch_check_across_counter_wrap():
    client, _, _ = rig(v2_timestamp_start=2**32 - 30_000)
    t = acquire(client, vt.Condition(20_000_000, 1, 1), frames=2000)
    assert np.all(np.diff(t.analysis.times_s) > 0) and t.analysis.batch["status"] == "OK"


# ------------------------------------------------------------------ 9. timing metadata and replay

def test_timing_report_separates_kinds_and_round_trips(tmp_path):
    client, device, clock = rig()
    session = vt.V2Session("TestBoard_7953", 2.5, small_setup())
    vt.run_session(client, session, clock=clock, bias_lookup=bias(device))
    t = session.transients[0]
    report = vt.timing_report(t)
    assert report["spi"]["requested_hz"] == 20_000_000 and report["spi"]["actual_hz"] == pytest.approx(20e6)
    assert report["lags"]["lag_l_applied_ns"] == 0 and report["switch_delay"]["delta_mux_kind"] == "calculated"
    assert report["firmware"]["version"] == "1.12.0" and report["method"] == sd.METHOD_MEASURED
    text = vt.timing_report_text(t)
    assert "(measured)" in text and "(calculated" in text and "unverified" in text and "batch duration OK" in text
    revision = session.analyses[-1]["timing"]
    assert revision["methods"] == [sd.METHOD_MEASURED] and revision["timing_revision"].endswith("timing-2")
    loaded = v2_io.load_session(session.folder)
    for a, b in zip(session.transients, loaded.transients):
        assert b.switch_timing == a.switch_timing and b.firmware == a.firmware and b.legacy_timing is None
        assert b.analysis.delta_mux_s == a.analysis.delta_mux_s
        np.testing.assert_array_equal(a.analysis.t_m, b.analysis.t_m)
        np.testing.assert_array_equal(a.analysis.fit_mask, b.analysis.fit_mask)
        assert vt.timing_report(b) == vt.timing_report(a)
    refit, _ = loaded.analyse_route((2, 5), vt.fit_config_for(loaded, (2, 5)), kind="refit")
    assert refit.params == session.fits[(2, 5)].params
