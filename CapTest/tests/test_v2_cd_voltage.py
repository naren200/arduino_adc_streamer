"""Voltage-dependent C_d (model revision 2, 2026-11-24): C_d(V) = C_d0 (1 + k (V_ref - V_t)).

Recovery of C_pz, C_d0 and k from an independent event generator, misfit of the constant-C_d
model on such data, the per-step C_d inversion behind the "C_d vs V" plot, and the shared-C_d
test across the channels of one ADC (fit, verdict, session revision, save/load).

These are software tests on synthetic and simulated data; the hardware evidence for the
voltage dependence is the TestBoard_7953 session analysis, not these tests.
"""

import math

import numpy as np
import pytest

from captest import v2_fit as vf, v2_io, v2_test as vt
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.sim import SimConfig, SimulatedDevice
from captest.simbase import SimLink
from pzt_force_engine.boards.testboard_7953.v2.forward import ElectricalParams

LSB = 2.5 / 4096
R_M, R_L = 1e6, 1e12
T_CS_M = (1.3e-6, 3.3e-6, 11.3e-6, 51.3e-6)


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))


def generate(t_cs_m, *, c_pz=100e-12, c_d0=6.6e-12, k=0.65, t_cs_l=4.4e-6, n=90, noise_lsb=0.0, seed=0,
             key="", v0=0.08):
    """Event model, independent of the engine predictor: the drain (reset to Vmid = 1.25 V) shares
    charge with the sensor through a C_d evaluated at the sensor voltage, then both settle through R_m."""
    rng = np.random.default_rng(seed)
    v_s, out = v0, []
    for _ in range(n):
        v_s *= math.exp(-t_cs_l / (R_L * c_pz))
        c_d = c_d0 * (1 + k * (1.25 - v_s))
        node = (c_pz * v_s + c_d * 1.25) / (c_pz + c_d)
        target = 1.25 * R_L / (R_L + R_M)
        r_eff = R_L * R_M / (R_L + R_M)
        node = target + (node - target) * math.exp(-t_cs_m / (r_eff * (c_pz + c_d)))
        out.append(node)
        v_s = node
    v = np.array([v0] + out) + rng.normal(0, noise_lsb * LSB, n + 1)
    if noise_lsb:
        v = np.round(v / LSB) * LSB
    ident = key or "m%g" % (t_cs_m * 1e6)
    dev = np.abs(v - 1.25)
    end = max(int(np.argmax(dev < 0.05 * dev[0])), 10)
    return vf.FitInput("%s_r%d" % (ident, seed), ident, v[:end], v[1:end + 1], np.full(end, t_cs_l),
                       np.full(end, t_cs_m), 1.25, 1e-6, noise_lsb * LSB, LSB, seed)


def config(**kw):
    kw.setdefault("n_boot", 8)
    return vf.FitConfig(r_m_ohm=R_M, r_l_ohm=R_L, **kw)


def inputs_for(**kw):
    return [generate(t, seed=s, noise_lsb=0.5, **kw) for t in T_CS_M for s in range(2)]


def test_slope_recovered_and_constant_model_is_a_misfit():
    data = inputs_for()
    fit = vf.fit_channel(data, config())
    p = fit.params
    assert p.c_pz_f == pytest.approx(100e-12, rel=0.01)
    assert p.c_d_f == pytest.approx(6.6e-12, rel=0.05)
    assert p.k_cd_per_v == pytest.approx(0.65, abs=0.06)
    assert fit.k_cd_origin == vf.FIT and "k" in fit.log_se and "k_sd_per_v" in fit.bootstrap
    assert vf.ACCEPTED in fit.status, fit.notes
    constant = vf.fit_channel(data, config(cd_voltage_dependent=False))
    assert constant.params.k_cd_per_v == 0.0 and constant.k_cd_origin == "off"
    assert vf.MODEL_MISFIT in constant.status
    assert constant.rms_lsb > 2 * fit.rms_lsb


def test_k_can_be_fixed_and_fixed_c_d_brings_its_k():
    data = inputs_for()
    fixed_k = vf.fit_channel(data, config(k_cd_per_v=0.65))
    assert fixed_k.params.k_cd_per_v == 0.65 and fixed_k.k_cd_origin == vf.ENTERED and "k" not in fixed_k.log_se
    entered = vf.fit_channel(data, config(c_d_mode=vf.ENTERED, c_d_value_f=6.6e-12, k_cd_per_v=0.65))
    assert entered.params.c_d_f == 6.6e-12 and entered.params.k_cd_per_v == 0.65
    assert entered.params.c_pz_f == pytest.approx(100e-12, rel=0.01)


def test_inversion_reproduces_the_c_d_law():
    true = ElectricalParams(100e-12, 6.6e-12, R_M, R_L, 0.65)
    inp = generate(3.3e-6)
    c = vf.invert_c_d(true, inp.v_t, inp.v_next, inp.t_l, inp.t_m, inp.v_inf)
    keep = np.abs(inp.v_t - inp.v_inf) > 0.05
    # The generator shares charge toward Vmid while the model uses V_inf; with V_inf = Vmid they agree.
    assert np.allclose(c[keep], true.c_d_at(inp.v_t[keep]), rtol=1e-6)
    points = vf.cd_points([generate(t, noise_lsb=0.5) for t in T_CS_M], true)
    assert points
    for pts in points:
        assert np.allclose(pts.c_d_f, true.c_d_at(pts.v), rtol=0.15)


def test_shared_cd_consistent_for_one_law_and_rejected_for_two():
    same = {(1, 0): (inputs_for(c_pz=100e-12), config()),
            (1, 2): (inputs_for(c_pz=236e-12), config())}
    shared = vf.fit_shared_cd(same)
    assert shared.status == vf.SHARED_CONSISTENT
    assert shared.c_d_f == pytest.approx(6.6e-12, rel=0.05) and shared.k_cd_per_v == pytest.approx(0.65, abs=0.06)
    assert shared.c_pz_f["1:2"] == pytest.approx(236e-12, rel=0.01)
    assert set(shared.z) == {"1:0", "1:2"} and shared.df[0] == 2
    different = {(1, 0): (inputs_for(c_pz=100e-12), config()),
                 (1, 2): (inputs_for(c_pz=236e-12, c_d0=14e-12, k=0.0), config())}
    assert vf.fit_shared_cd(different).status == vf.SHARED_REJECTED
    with pytest.raises(vf.ModelError, match="one ADC"):
        vf.fit_shared_cd({(1, 0): same[(1, 0)], (2, 0): same[(1, 2)]})
    with pytest.raises(vf.ModelError, match="two channels"):
        vf.fit_shared_cd({(1, 0): same[(1, 0)]})


def test_session_shared_cd_revision_save_and_reload(tmp_path):
    clock = VirtualClock()
    device = SimulatedDevice(SimConfig(), clock=clock)
    client = CapTestClient(SimLink(device))
    setup = vt.V2TestSetup(routes=[(2, 5), (2, 6)], repeats=1, pilot=False, rest_s=0.5,
                           conditions=[vt.Condition(20_000_000, 0, 0, "production"),
                                       vt.Condition(20_000_000, 10, 0, "production")])
    session = vt.V2Session("TestBoard_7953", 2.5, setup)
    vt.run_session(client, session, clock=clock, store=True,
                   bias_lookup=lambda a, c: (device.r_actual["%d:%d" % (a, c)], "simulated R_bias"))
    configs = {r: vt.fit_config_for(session, r) for r in setup.routes}
    result = session.analyse_shared_cd(2, configs)
    assert result.routes == [(2, 5), (2, 6)] and session.shared_cd[2]["status"] == result.status
    revision = session.analyses[-1]
    assert revision["kind"] == "shared_cd" and set(revision["shared"]["snapshot_ids"]) == {"2:5", "2:6"}
    for snap_id in revision["shared"]["snapshot_ids"].values():
        snap = session.snapshots[snap_id]
        assert snap.params.c_d_f == result.c_d_f and snap.params.k_cd_per_v == result.k_cd_per_v
        assert "shared by ADC 2" in snap.source
    with pytest.raises(vt.V2TestError, match="not on ADC"):
        session.analyse_shared_cd(1, configs)
    session.save()
    loaded = v2_io.load_session(session.folder)
    assert loaded.shared_cd[2]["c_d_f"] == result.c_d_f
    snap = loaded.snapshots[revision["shared"]["snapshot_ids"]["2:5"]]
    assert snap.params.k_cd_per_v == result.k_cd_per_v
    # A parameter file carries k; a loaded C_d brings its own k into the fit configuration.
    path = tmp_path / "p.json"
    v2_io.save_parameters(path, [snap])
    entry = v2_io.load_parameters(path).route(2, 5)
    assert entry.electrical.k_cd_per_v == result.k_cd_per_v
    loaded.set_loaded(snap)
    cfg = vt.fit_config_for(loaded, (2, 5), c_d_mode=vf.LOADED)
    assert cfg.c_d_value_f == snap.params.c_d_f and cfg.k_cd_per_v == snap.params.k_cd_per_v


def test_revision_1_snapshots_load_with_constant_c_d():
    snap = vt.ParamSnapshot.from_dict({"id": "x", "route": [2, 5], "c_pz_origin": "fit", "c_d_origin": "fit",
                                       "params": {"c_pz_f": 80e-12, "c_d_f": 14e-12, "r_m_ohm": 470e3,
                                                  "r_l_ohm": 10e9, "gamma": 0.85}})
    assert snap.params.k_cd_per_v == 0.0 and not snap.params.voltage_dependent
