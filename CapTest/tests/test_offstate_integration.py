"""tau_off in the two fit paths: the CapTest electrical (capalt) fit and force reconstruction."""

import math

import numpy as np
import pytest

from captest import capfit, protocol
from captest import capture as cap
from captest import force_calibration as fc
from captest import force_model as fm
from captest import offstate as off
from captest.settings import Settings
from captest.sim import SimConfig, SimulatedDevice

REF = (2, 0)
TAU = 0.01
MODEL = off.OffStateModel(off.KIND_ZERO_TARGET, off.QUAL_QUALIFIED, TAU)


def alt_burst(extra_ns, leak=TAU, n=400, ref=REF, gap_long=7500, seed=5):
    cfg = SimConfig(leak_tau_s=leak, noise_lsb=1.0, seed=seed, alt_off_extra_ns=extra_ns)
    device = SimulatedDevice(cfg, r_bias_table=Settings(array_labels={"1": "TEST-1", "2": "TEST-2"}).bias)
    burst = device._generate_alternate(ref[0], ref[1], n, 200, 200, 25, 1, 1, gap_long)
    burst = protocol.decode_burst_packet(protocol.encode_burst_packet(burst))
    return device, burst


# ------------------------------------------------------------------ electrical fit
def test_short_toff_electrical_fit_is_unchanged_by_a_negligible_off_state():
    device, burst = alt_burst(0)
    r = device.true_values(*REF)["r_bias"]
    plain = capfit.analyze_alternate(burst, r)
    applied = capfit.analyze_alternate(burst, r, off_state=MODEL)
    assert plain.off_state["status"] == "short_toff" and capfit.OFFSTATE_UNQUALIFIED not in plain.flags
    assert plain.off_state["toff_max_s"] < 5e-6                      # the Vmid run, measured
    assert applied.c_share_ratio == pytest.approx(plain.c_share_ratio, abs=2e-3)
    assert applied.c_total == pytest.approx(plain.c_total, rel=2e-3)


def test_a_large_toff_is_absorbed_into_the_coefficients_unless_the_model_is_applied():
    device, burst = alt_burst(1_000_000)                              # 1 ms off per cycle, tau_off 10 ms
    truth = device.true_values(*REF)
    plain = capfit.analyze_alternate(burst, truth["r_bias"])
    applied = capfit.analyze_alternate(burst, truth["r_bias"], off_state=MODEL)
    # Omitted leakage lands in c0 and q (a different fit, not interchangeable with a short-Toff one) ...
    assert plain.c_share_ratio - truth["ratio"] > 0.05
    assert capfit.OFFSTATE_UNQUALIFIED in plain.flags and plain.off_state["status"] == "unqualified"
    assert plain.off_state["toff_max_s"] == pytest.approx(1.0e-3, rel=0.05)
    # ... and is recovered when the measured Toff is composed with the read map.
    assert applied.c_share_ratio == pytest.approx(truth["ratio"], abs=0.01)
    assert abs(applied.connect_info["q_cycle_pc"]) < 0.3 * abs(plain.connect_info["q_cycle_pc"])
    assert applied.c_total == pytest.approx(truth["c_total"], rel=0.02)
    assert applied.off_state["status"] == "applied" and applied.off_state["revision"] == MODEL.revision
    assert capfit.OFFSTATE_UNQUALIFIED not in applied.flags


def test_an_independent_bound_can_make_the_neglected_loss_negligible_or_not():
    device, burst = alt_burst(1_000_000)
    r = device.true_values(*REF)["r_bias"]
    huge = off.OffStateModel(off.KIND_ZERO_TARGET, off.QUAL_BOUNDED, None, tau_lower_bound_s=1e6)
    small = off.OffStateModel(off.KIND_ZERO_TARGET, off.QUAL_BOUNDED, None, tau_lower_bound_s=0.2)
    ok = capfit.analyze_alternate(burst, r, off_state=huge)
    bad = capfit.analyze_alternate(burst, r, off_state=small)
    assert ok.off_state["status"] == "bounded_negligible" and ok.off_state["bound"]["negligible"]
    assert capfit.OFFSTATE_UNQUALIFIED not in ok.flags
    assert bad.off_state["status"] == "unqualified" and capfit.OFFSTATE_UNQUALIFIED in bad.flags
    assert not bad.off_state["bound"]["negligible"]
    # a bound-only model never changes the numbers
    plain = capfit.analyze_alternate(burst, r)
    assert ok.c_share_ratio == pytest.approx(plain.c_share_ratio)


def test_settings_carry_applied_models_per_channel_and_only_when_set():
    settings = Settings(array_labels={"1": "TEST-1", "2": "TEST-2"})
    assert "off_states" not in settings.to_json()
    settings.off_states["2:0"] = MODEL.to_json()
    analysis = settings.analysis()
    assert analysis.off_states[(2, 0)].revision == MODEL.revision
    assert Settings.from_dict(__import__("json").loads(settings.to_json())).off_states["2:0"]["tau_off_s"] == TAU
    device, burst = alt_burst(1_000_000)
    m = capfit.analyze_alternate(burst, device.true_values(*REF)["r_bias"], analysis)
    assert m.off_state["status"] == "applied"                           # picked up by channel


# ------------------------------------------------------------------ force model
CIRCUIT = fm.RouteModel((2, 0), 1e6, 75e-12, 1.25, 0.08, 0.02, 0.01)


def simulate(toff, tau_off, dq_v, tc=20e-6, model=CIRCUIT, target=0.0):
    """Voltage per visit: off-state decay of the previous reading, then the connected map, plus
    the rise dq_v caused by newly generated charge. Independent of the code under test."""
    decay = math.exp(-tc / model.tau)
    prev = 1.1
    out = np.empty(len(toff))
    for k in range(len(toff)):
        before = target + (prev - target) * math.exp(-toff[k] / tau_off)
        d = model.v_d - before
        out[k] = model.v_d - decay * ((1 - model.c0 - model.c1 * d) * d + model.qv) + dq_v[k]
        prev = out[k]
    return out


def test_residuals_use_the_actual_toff_of_every_visit():
    rng = np.random.default_rng(2)
    n = 400
    toff = rng.uniform(50e-6, 4e-3, n)                  # irregular gaps (different lags)
    dq = np.zeros(n)
    dq[200] = 0.02                                       # one real force step
    v = simulate(toff, 0.01, dq)
    tc = np.full(n, 20e-6)
    leak = fm.LeakageModel.from_tau_off(0.01, 0.0)
    e = fm.residuals(CIRCUIT, v, tc, leakage=leak, toff=toff)
    assert np.nanmax(np.abs(np.delete(e[1:], 199))) < 1e-9 and e[200] == pytest.approx(0.02, abs=1e-9)
    wrong = fm.residuals(CIRCUIT, v, tc)                 # no off-state model: a large pseudo-drift
    assert np.nanstd(wrong[1:]) > 1e-3
    fixed = fm.residuals(CIRCUIT, v, tc, leakage=fm.LeakageModel(0.95, 0.0, "effective"))
    assert np.nanstd(fixed[1:]) > 3e-4                    # a fixed lambda cannot follow varying Toff


def test_the_same_force_at_several_revisit_lags_gives_one_charge():
    """The same step force sampled with revisit lags 0.2 ms .. 8 ms: with the actual-Toff model
    the accumulated charge is the same; without it the lags disagree."""
    totals_with, totals_without = [], []
    leak = fm.LeakageModel.from_tau_off(0.01, 0.0)
    for lag in (200e-6, 1e-3, 3e-3, 8e-3):
        n = 300
        t = np.arange(n) * lag
        toff = np.full(n, lag - 20e-6)
        dq = np.zeros(n)
        dq[100] = 0.015                                  # the physical event: a fixed charge
        dq[200] = -0.015
        v = simulate(toff, 0.01, dq)
        samples = {(2, 0): {"t": t, "volts": v, "tc": np.full(n, 20e-6), "toff": toff}}
        models = {(2, 0): CIRCUIT}
        q = fm.accumulate(models, samples, leakage={(2, 0): leak})
        q_plain = fm.accumulate(models, samples)
        totals_with.append(float(np.max(q.q_proxy)))
        totals_without.append(float(q_plain.q_proxy[-1] - q_plain.q_proxy[0]))
        # unloaded closure: the removal brings the accumulator back
        assert q.q_proxy[-1] == pytest.approx(0.0, abs=1e-15)
    assert np.ptp(totals_with) < 1e-3 * np.mean(totals_with)
    assert np.ptp(totals_without) > 0.05 * abs(np.mean(totals_without)) or max(map(abs, totals_without)) > 1e-12


def test_a_tau_off_model_needs_toff_and_never_falls_back_silently():
    leak = fm.LeakageModel.from_tau_off(0.01, 0.0)
    v = np.full(10, 1.2)
    tc = np.full(10, 20e-6)
    with pytest.raises(fm.ModelError, match="off time"):
        fm.residuals(CIRCUIT, v, tc, leakage=leak)
    toff = np.full(10, 1e-3)
    toff[4] = np.nan
    with pytest.raises(fm.ModelError, match="off time"):
        fm.residuals(CIRCUIT, v, tc, leakage=leak, toff=toff)
    toff[4] = 1e-3
    assert np.all(np.isfinite(fm.residuals(CIRCUIT, v, tc, leakage=leak, toff=toff)[1:]))
    # a gap after an invalid sample is unlinked: its Toff may be missing
    valid = np.ones(10, dtype=bool)
    valid[3] = False
    toff[4] = np.nan
    e = fm.residuals(CIRCUIT, v, tc, valid, leakage=leak, toff=toff)
    assert np.isnan(e[3]) and np.isnan(e[4])
    with pytest.raises(fm.ModelError):
        fm.LeakageModel(0.9, 0.0, "effective", tau_off_s=0.01)         # lam and tau together
    with pytest.raises(fm.ModelError):
        fm.LeakageModel(1.0, None, "tau_off", tau_off_s=0.01)           # no explicit target


def test_leakage_json_round_trips_for_replay_of_saved_evidence():
    leak = fm.LeakageModel.from_tau_off(0.0123, 0.0, "abc123")
    back = fm.LeakageModel.from_json(leak.to_json())
    assert back == leak and back.needs_toff
    old = fm.LeakageModel.from_json({"lam": 0.97, "v_leak_v": None, "kind": "effective"})
    assert old.lam == 0.97 and not old.needs_toff


def test_model_object_provides_the_force_leakage_model_or_none_for_a_bound():
    assert MODEL.leakage_model().tau_off_s == TAU and MODEL.leakage_model().revision == MODEL.revision
    bound = off.OffStateModel(off.KIND_ZERO_TARGET, off.QUAL_BOUNDED, None, tau_lower_bound_s=100.0)
    assert bound.leakage_model() is fm.NO_LEAKAGE


# ------------------------------------------------------------------ capture and evidence
def test_capture_assembler_reports_the_off_time_of_every_visit_across_chunks():
    config = cap.ScanConfig.for_routes([(2, 0), (2, 1)], lag_us=1500)
    assembler = cap.CaptureAssembler(config)
    hz = 600_000_000

    def chunk(first, conn, rel, seq):
        shape = np.shape(conn)
        sensor = np.full(shape, (0 << 12) | 1000, dtype=np.uint16)
        sensor[:, 1] = (1 << 12) | 1000
        vmid = np.full(shape, (15 << 12) | 2048, dtype=np.uint16)
        return cap.Chunk(session=1, boot_id=2, seq=seq, first_sweep=first, n_routes=2, flags=0,
                         dropped_total=0, cpu_hz=hz, ts_conn=np.asarray(conn, dtype=np.uint32),
                         ts_rel=np.asarray(rel, dtype=np.uint32), sensor=sensor, vmid=vmid)

    us = hz // 1_000_000
    conn = np.array([[0, 40], [1000, 1040], [2500, 2540], [4000, 4040]]) * us   # routes run one after the other
    rel = conn + 20 * us
    assembler.feed(chunk(0, conn[:2], rel[:2], 0))
    assembler.feed(chunk(2, conn[2:], rel[2:], 1))
    samples = assembler.result().samples
    toff = samples[(2, 0)]["toff"]
    assert np.isnan(toff[0])
    delta = cap.protocol.mux_select_delay_s(config.first_clock_delay_ns, config.spi_clock_hz)  # MUX reclose
    np.testing.assert_allclose(toff[1:], np.array([1000 - 20, 2500 - 1020, 4000 - 2520]) * 1e-6 + delta, rtol=1e-6)
    np.testing.assert_allclose(samples[(2, 0)]["tc"], 20e-6 - delta, rtol=1e-6)
    np.testing.assert_allclose(samples[(2, 1)]["toff"][1:], toff[1:], rtol=1e-6)
    live, _ = assembler.live_samples()
    np.testing.assert_allclose(live[(2, 0)]["toff"][1:], toff[1:], rtol=1e-6)


def test_saved_captures_keep_toff_and_replay_with_the_model(tmp_path):
    n = 120
    toff = np.full(n, 2e-3)
    toff[0] = np.nan
    t = np.arange(n) * 3e-3
    data = {"t": t, "volts": np.full(n, 1.1), "tc": np.full(n, 20e-6), "toff": toff,
            "valid": np.ones(n, dtype=bool)}
    capture = fc.Capture({(2, 0): data}, 2.5, "test")
    path = tmp_path / "c.npz"
    capture.save(path)
    loaded = fc.Capture.load(path)
    np.testing.assert_array_equal(loaded.samples[(2, 0)]["toff"], toff)
    leak = fm.LeakageModel.from_tau_off(0.01, 0.0)
    e = fm.residuals(CIRCUIT, loaded.samples[(2, 0)]["volts"], loaded.samples[(2, 0)]["tc"],
                     leakage=leak, toff=loaded.samples[(2, 0)]["toff"])
    assert np.isfinite(e[1:]).all()
    # an older capture without toff still loads (it simply cannot drive a tau_off model)
    old = fc.Capture({(2, 0): {k: v for k, v in data.items() if k != "toff"}}, 2.5, "old")
    old.save(tmp_path / "old.npz")
    assert "toff" not in fc.Capture.load(tmp_path / "old.npz").samples[(2, 0)]
