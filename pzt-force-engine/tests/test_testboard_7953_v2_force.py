"""V2 inversion against independent forward physics and correlated charge noise."""
import numpy as np
import pytest
from pzt_force_engine.boards.testboard_7953.v2 import force as f
from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams, SUPPORTS_FORCE, VoltageRouteModel
from pzt_force_engine.boards.testboard_7953.v1.forward import GroupCharge

P = ElectricalParams(105e-12, 6.7e-12, 1e6, 1e9, .65)


def forward(v, tl, tm, baseline, dq):
    cd = P.c_d_f * (1 + P.k_cd_per_v * (P.v_cd_ref_v - v))
    total = P.c_pz_f + cd
    reff = 1 / (1 / P.r_l_ohm + 1 / P.r_m_ohm)
    e = np.exp(-tm / (reff * total))
    a = P.c_pz_f / total * np.exp(-tl / (P.r_l_ohm * P.c_pz_f)) * e
    gain = (1 - e) * reff + P.c_pz_f / total * tl / P.c_pz_f * e
    return baseline - a * (baseline - v) + dq / (tl + tm) * gain


def test_independent_forward_round_trip_and_voltage_dependence():
    rng = np.random.default_rng(39)
    v = rng.uniform(.2, 2.2, 1000)
    tl, tm = rng.uniform(20e-6, 500e-6, 1000), rng.uniform(.5e-6, 20e-6, 1000)
    dq = rng.uniform(-1e-12, 1e-12, 1000)
    measured = forward(v, tl, tm, 1.25, dq)
    np.testing.assert_allclose(f.charge_increment(P, v, measured, tl, tm, 1.25), dq, atol=3e-26, rtol=1e-11)
    assert f.charge_factor(P, 255e-6, 1.5e-6, .5) != f.charge_factor(P, 255e-6, 1.5e-6, 2.)


def test_fixed_point_short_step_and_leak_bound():
    assert f.charge_increment(P, 1.25, 1.25, 255e-6, 1.5e-6, 1.25) == 0
    assert f.charge_factor(P, 1e-15, 1e-15, .7) == pytest.approx(P.c_tot_at(.7), rel=1e-10)
    tl = f.MAX_LEAK_RATIO * P.r_l_ohm * P.c_pz_f
    assert f.leak_approx_ratio(P, tl) == pytest.approx(.02)
    assert 1 - (1 - np.exp(-.02)) / .02 < .01
    a = f.retained_fraction(P, 255e-6, 1.5e-6, 1.25)
    assert 0 < 1 - a < a < 1


def test_cd_span_and_registry_boundaries():
    f.validate_span(P, 2.5)
    with pytest.raises(f.ModelError, match='ADC span'):
        f.validate_span(ElectricalParams(100e-12, 6e-12, 1e6, k_cd_per_v=2.), 2.5)
    assert SUPPORTS_FORCE is False
    with pytest.raises(NotImplementedError):
        VoltageRouteModel(P).force()


def test_group_structure_signs_gaps_and_invalid_predecessors():
    t = np.arange(8) * .0002565
    v = np.full(8, 1.25)
    v[3] += .001
    data = {'t': t, 'volts': v, 't_l': np.full(8, 255e-6), 't_m': np.full(8, 1.5e-6),
            'valid': np.array([True, True, False, True, True, True, True, True])}
    model = f.RouteForceModel((1, 0), P)
    positive = f.accumulate({(1, 0): model}, {(1, 0): data}, {(1, 0): 1.25})
    negative = f.accumulate({(1, 0): model}, {(1, 0): data}, {(1, 0): 1.25}, route_polarity={(1, 0): -1})
    assert isinstance(positive, GroupCharge)
    assert positive.dq[0] == positive.dq[2] == positive.dq[3] == 0
    np.testing.assert_array_equal(positive.q_proxy, -negative.q_proxy)


def test_correlated_window_sd_matches_brute_force_in_coulombs():
    rng = np.random.default_rng(123)
    noise = rng.normal(0, .0003, 500_001)
    a, c, n = .926, 112e-12, 32
    products = c * (noise[1:] - a * noise[:-1])
    sums = np.convolve(products, np.ones(n), mode='valid')
    measured = f.window_charge_sd(products, n)
    assert measured == pytest.approx(sums.std(), rel=.02)
    assert measured < np.std(products) * np.sqrt(n) / 3
