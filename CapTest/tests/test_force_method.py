"""The shared backend preserves V1 arithmetic and package-local identity."""
import copy
import numpy as np

from captest import force_model as fm, sensor_groups
from captest.force_method import V1Backend
from test_force_polarity import mixed_samples
from test_force_session import make_rig, GID


def test_v1_charge_and_noise_contract_are_exact():
    models, samples, signs, _ = mixed_samples()
    backend = V1Backend(models, polarity=-1, route_polarity=signs)
    expected = fm.accumulate(models, samples, polarity=-1, route_polarity=signs)
    actual = backend.accumulate(samples)
    np.testing.assert_array_equal(actual.q_proxy, expected.q_proxy)
    for ref, data in samples.items():
        r, valid = backend.residual(ref, data)
        np.testing.assert_array_equal(r, fm.residuals(models[ref], data['volts'], data['tc']))
        np.testing.assert_array_equal(valid, np.isfinite(r))
        select = (data['t'] >= .3) & (data['t'] < 2.5) & valid
        values = r[select]
        noise = float(1.4826 * np.median(abs(values - np.median(values))))
        assert backend.visit_charge_sd(ref, data, (.3, 2.5)) == models[ref].c_total * noise
        assert backend.window_charge_sd(ref, data, (.3, 2.5), 37) == models[ref].c_total * noise * np.sqrt(37)
        np.testing.assert_array_equal(np.cumsum(backend.increments(ref, data)), expected.per_route_q[ref][1])


def test_package_identity_ignores_other_packages_history_and_timestamps(tmp_path):
    gm = sensor_groups.resolve('TestBoard_7953')
    _, _, _, inputs = make_rig(gm)
    group = gm.get(GID)
    backend = V1Backend(inputs.route_models(GID), inputs=inputs, group_id=GID)
    inputs.save(tmp_path / "latest.json")
    before = inputs.package_fingerprint(GID), backend.basis_hash()
    inputs.save(tmp_path / "latest.json")
    assert (inputs.package_fingerprint(GID), backend.basis_hash()) == before
    inputs.data['packages']['A2_PZT1'] = [{'routes': [], 'revision': 1, 'superseded': False}]
    inputs.data['branches']['inactive'] = {'saved': True}
    inputs.latest(GID)['measured_at'] = '2030-01-01'
    inputs.latest(GID)['revision'] += 1
    inputs.latest(GID)['routes'][0]['diagnostics'] = {'new': 'annotation'}
    assert (inputs.package_fingerprint(GID), backend.basis_hash()) == before
    inputs.latest(GID)['routes'][0]['c_total_f'] *= 1.01
    assert inputs.package_fingerprint(GID) != before[0]
    backend.route_polarity = {group.refs[0]: -1}
    signed = backend.basis_hash()
    backend.leakage = {group.refs[0]: fm.LeakageModel(lam=.9)}
    assert backend.basis_hash() != signed


def test_retained_fraction_is_the_v1_predictor_slope():
    models, samples, _, _ = mixed_samples()
    ref = next(iter(models))
    model = models[ref]
    baseline, tc, epsilon = 1.1, 1.5e-6, 1e-6
    slope = (fm.predict(model, baseline + epsilon, tc) - fm.predict(model, baseline - epsilon, tc)) / (2 * epsilon)
    a = V1Backend(models).retained_fraction(ref, baseline, tc)
    np.testing.assert_allclose(a, slope, rtol=1e-8)
    assert 0 < 1 - a < 1


def test_v2_backend_baseline_is_evidence_not_identity():
    from captest.force_method import V2Backend
    from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams, RouteForceModel
    ref = (1, 0)
    params = ElectricalParams(105e-12, 6.7e-12, 1e6, 1e9, .65)
    models = {ref: RouteForceModel(ref, params, (.1, 2.2), (1e-6, .001), (1e-6, 3e-6))}
    backend = V2Backend(models, baselines={ref: 1.25}, metadata={'array_labels': {'1': 'A', '2': 'B'}})
    before = backend.basis_hash()
    backend.baselines[ref] += .01
    backend.metadata['array_labels']['2'] = 'CHANGED'
    backend.metadata['saved_at'] = '2030-01-01'
    assert backend.basis_hash() == before
    backend.route_polarity[ref] = -1
    assert backend.basis_hash() != before
    t = np.arange(100) * .0002565
    data = {'t': t, 'volts': 1.25 + .0003 * np.random.default_rng(9).normal(size=100),
            't_l': np.full(100, 255e-6), 't_m': np.full(100, 1.5e-6)}
    backend.baselines[ref] = 1.25
    r, valid = backend.residual(ref, data)
    products = backend.charge_factor(ref, data) * r
    expected = 1.4826 * np.median(abs(products[valid] - np.median(products[valid])))
    assert backend.visit_charge_sd(ref, data, (0, 1)) == expected
    assert np.isfinite(backend.window_charge_sd(ref, data, (0, 1), 20))
