"""Joint C_pz / C_d fit: recovery from an independent event-based generator, fixed/fitted
combinations, identifiability, misfit detection, uncertainty and hold-out."""

import math

import numpy as np
import pytest

from captest import v2_fit as vf, v2_test as vt
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.sim import SimConfig, SimulatedDevice
from captest.simbase import SimLink
from pzt_force_engine.boards.testboard_7953.v2.forward import ElectricalParams, predict_next

C_PZ, C_D, R_M, R_L = 80e-12, 14e-12, 470e3, 10e9
LSB = 2.5 / 4096


def generate(t_cs_l, t_cs_m, n=200, delta=100e-9, v_s0=0.05, v_reset=1.25, inject=-0.004, noise_lsb=0.0,
             seed=0, curvature=0.0):
    """Independent event simulation in the requested-model convention: the sensor floats from the
    sampling CS fall (A) to the selection (B + delta), shares charge with the drain reset to v_reset,
    then decays with R_eff * C_tot until the next sample. Returns (v sensor samples, t_l, t_m)."""
    rng = np.random.default_rng(seed)
    c_tot = C_PZ + C_D
    r_eff = R_L * R_M / (R_L + R_M)
    v_s = v_s0
    out, tl, tm = [], [], []
    node = None
    for k in range(n):
        dis = t_cs_l + delta
        con = t_cs_m - delta
        if node is not None:
            v_s = node                                          # sensor keeps the sampled node voltage
        v_s = v_s * math.exp(-dis / (R_L * C_PZ))               # leak toward 0 V through R_l
        share = C_PZ / c_tot * (1 + curvature * (v_s - 1.25))   # curvature: a deliberately different model
        node = share * v_s + (1 - share) * v_reset + inject
        target = 1.25 * R_L / (R_L + R_M)
        node = target + (node - target) * math.exp(-con / (r_eff * c_tot))
        out.append(node)
        tl.append(dis)
        tm.append(con)
    v = np.array(out) + rng.normal(0, noise_lsb * LSB, n)
    if noise_lsb:
        v = np.round(v / LSB) * LSB
    return v, np.array(tl[1:]), np.array(tm[1:])


def make_input(t_cs_m, t_cs_l=1.3e-6, repeat=0, key=None, **kw):
    v, tl, tm = generate(t_cs_l, t_cs_m, seed=repeat, **kw)
    v_inf = float(np.median(v[-30:]))
    keep = slice(0, 120)
    ident = key or "m%g_l%g" % (t_cs_m * 1e6, t_cs_l * 1e6)
    return vf.FitInput("%s_r%d" % (ident, repeat), ident, v[:-1][keep], v[1:][keep], tl[keep], tm[keep], v_inf,
                       1e-5, kw.get("noise_lsb", 0.0) * LSB, LSB, repeat, 20e6, t_cs_m * 1e6, t_cs_l * 1e6)


def config(**kw):
    kw.setdefault("n_boot", 10)
    return vf.FitConfig(r_m_ohm=R_M, r_l_ohm=R_L, **kw)


TM = (1.3e-6, 3.3e-6, 11.3e-6, 51.3e-6)


def test_noiseless_recovery_across_conditions():
    inputs = [make_input(t) for t in TM]
    result = vf.fit_channel(inputs, config())
    assert result.params.c_pz_f == pytest.approx(C_PZ, rel=2e-3)
    assert result.params.c_d_f == pytest.approx(C_D, rel=5e-3)
    assert vf.ACCEPTED in result.status or vf.MODEL_MISFIT not in result.status
    assert result.rms_v < 1e-5
    assert result.solver["dependency"] == "numpy" and result.solver["n_starts"] >= 12
    # The initializer (log a_k vs T_m) is close too.
    assert result.initializer["c_tot_f"] == pytest.approx(C_PZ + C_D, rel=0.05)


def test_noisy_recovery_with_repeats_and_uncertainty():
    inputs = [make_input(t, repeat=r, noise_lsb=1.0) for t in TM for r in range(3)]
    result = vf.fit_channel(inputs, config(n_boot=20))
    assert result.status == [vf.ACCEPTED]
    assert result.params.c_pz_f == pytest.approx(C_PZ, rel=0.03)
    assert result.params.c_d_f == pytest.approx(C_D, rel=0.08)
    assert 0 < result.bootstrap["c_pz_rel_sd"] < 0.05 and "c_d_p84_f" in result.bootstrap
    assert result.holdout and result.holdout["n_records"] == len(TM)
    assert len(result.per_condition) == len(TM)
    assert result.equal_condition_rms_v == pytest.approx(np.mean([c.rms_v for c in result.per_condition]))
    assert set(result.rl_sensitivity) == {"x0.1", "x10"}


def test_fixed_and_fitted_combinations():
    inputs = [make_input(t) for t in TM]
    one = vf.fit_channel(inputs, config(c_d_mode=vf.ENTERED, c_d_value_f=C_D))
    assert one.params.c_d_f == C_D and one.c_d_origin == vf.ENTERED
    assert one.params.c_pz_f == pytest.approx(C_PZ, rel=2e-3)
    both = vf.fit_channel(inputs, config(c_pz_mode=vf.LOADED, c_pz_value_f=70e-12, c_d_mode=vf.ENTERED,
                                         c_d_value_f=C_D))
    assert both.status[0] == vf.FIXED_ONLY and both.params.c_pz_f == 70e-12 and both.rms_v > one.rms_v
    with pytest.raises(Exception):
        vf.fit_channel(inputs, config(c_pz_mode=vf.ENTERED, c_pz_value_f=None))


def test_single_condition_is_underdetermined():
    result = vf.fit_channel([make_input(3.3e-6, repeat=r, noise_lsb=1.0) for r in range(3)], config())
    assert vf.UNDERDETERMINED in result.status and vf.ACCEPTED not in result.status
    assert result.params is not None                                 # best candidate kept, not accepted


def test_poor_timing_contrast_is_underdetermined():
    inputs = [make_input(t, noise_lsb=1.0, repeat=i) for i, t in enumerate((3.30e-6, 3.31e-6, 3.32e-6))]
    result = vf.fit_channel(inputs, config())
    assert vf.UNDERDETERMINED in result.status


def test_structured_misfit_is_flagged_not_hidden():
    inputs = [make_input(t, curvature=0.6, noise_lsb=0.5) for t in TM]
    # Constant-C_d model: the voltage-dependent sharing is a misfit.
    result = vf.fit_channel(inputs, config(cd_voltage_dependent=False))
    assert vf.MODEL_MISFIT in result.status and vf.ACCEPTED not in result.status
    # With C_d(V) the slope absorbs part of it but runs to its bound: still never ACCEPTED.
    result = vf.fit_channel(inputs, config())
    assert vf.ACCEPTED not in result.status


def test_starts_are_reported_and_deterministic():
    inputs = [make_input(t, noise_lsb=1.0) for t in TM]
    a = vf.fit_channel(inputs, config())
    b = vf.fit_channel(inputs, config())
    assert a.params == b.params and a.bootstrap == b.bootstrap
    assert len(a.starts) == a.solver["n_starts"]
    assert a.solver["failed_starts"] == sum(not s.converged for s in a.starts)


def test_objective_uses_the_engine_predictor():
    inputs = [make_input(t) for t in TM]
    p = ElectricalParams(C_PZ, C_D, R_M, R_L)
    manual = np.concatenate([i.v_next - predict_next(p, i.v_t, i.t_l, i.t_m, i.v_inf) for i in inputs])
    assert vf.evaluate(inputs, p)["rms_v"] == pytest.approx(float(np.sqrt(np.mean(manual ** 2))))


def test_no_data():
    assert vf.fit_channel([], config()).status == [vf.NO_DATA]


def test_simulator_end_to_end_recovery():
    """Full chain (capv2 simulator -> analysis -> fit) in the requested-model convention."""
    clock = VirtualClock()
    device = SimulatedDevice(SimConfig(noise_lsb=1.0), clock=clock)          # default: MUX open at CS fall
    client = CapTestClient(SimLink(device))
    setup = vt.V2TestSetup(routes=[(2, 5)], repeats=2, pilot=False,
                           conditions=vt.build_matrix(vt.preset_conditions("production", [20_000_000])))
    session = vt.V2Session("TestBoard_7953", 2.5, setup, array_labels={"1": "TEST-1", "2": "TEST-2"})
    vt.run_session(client, session, clock=clock, store=False,
                   bias_lookup=lambda a, c: (device.r_actual["%d:%d" % (a, c)], "sim"))
    fit = session.fits[(2, 5)]
    truth = device.v2.truth(2, 5)
    assert fit.status == [vf.ACCEPTED]
    assert fit.params.c_pz_f == pytest.approx(truth["c_pz_f"], rel=0.01)
    assert fit.params.c_d_f == pytest.approx(truth["c_d_f"], rel=0.03)
