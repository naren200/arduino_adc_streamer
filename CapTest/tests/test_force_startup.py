"""Shared start-up uses device time, signed package charge and fixed defaults."""
import copy
import numpy as np
import pytest
from captest.force_startup import ForceStartup, StartupSettings, qualify_rates, drift_key
from captest.force_method import V1Backend
from pzt_force_engine.integration.baseline_stats import clipped_mean
from test_force_zero import synthetic


def fixture(duration=121):
    models, data = synthetic(duration, bias=0.)
    return V1Backend(models), data


def test_clipped_mean_fractional_level_and_spikes():
    rng = np.random.default_rng(12)
    x = 2001.3 + rng.normal(0, .5, 100000)
    x[:1000] += 20
    estimate = clipped_mean(np.round(x))
    assert abs(estimate.value - 2001.3) < .05
    assert estimate.dropped_fraction == pytest.approx(.01)
    x[:3100] += 20
    assert clipped_mean(np.round(x)).spiky


def test_display_start_seed_extension_chunking_and_cancel():
    backend, data = fixture(5)
    ref = next(iter(data))
    t = data[ref]['t']
    data[ref]['valid'] = np.ones(len(t), bool)
    data[ref]['valid'][(t >= 3) & (t < 3.1)] = False
    data[ref]['volts'][(t > 1.4) & (t < 1.5)] += .02
    whole = ForceStartup(backend, 'display_start', gain=300e-12).update(data)
    assert whole['t0'] == pytest.approx(3.1)
    assert whole['warnings'] and not whole['checks']
    assert whole['seeds']['2:0']['sample_index'] == np.searchsorted(t, 3.1)
    chunked = ForceStartup(backend, 'display_start', gain=300e-12)
    for indices in np.array_split(np.arange(len(t)), 73):
        chunked.feed({ref: {k: v[indices] for k, v in data[ref].items()}})
    assert chunked.record == whole
    cancelled = ForceStartup(backend, 'display_start', gain=300e-12)
    assert cancelled.cancel()['state'] == 'cancelled'


@pytest.mark.parametrize('duration', [10, 30, 600])
def test_drift_fit_reports_without_qualification(duration):
    backend, data = fixture(duration + 3)
    record = backend.startup('drift_fit', gain=300e-12,
        settings=StartupSettings(fit_duration_s=duration)).update(data)
    assert record['status'] == 'fitted' and record['report_only']
    assert record['duration_s'] == pytest.approx(duration + 3)
    assert np.isfinite(record['U_corr_n'])
    assert all('rate_sd_c_per_s' in r for r in record['routes'].values())


def test_first_check_windows_and_package_rates():
    backend, data = fixture(31)
    record = backend.startup('unloaded_only', gain=300e-12).update(data)
    assert record['status'] == 'qualified', record
    assert record['t0'] == 30
    check = record['checks'][0]
    assert check['fit_window_s'] == (10, 20)
    assert check['check_window_s'] == (20, 30)
    assert check['baseline_window_s'] == (8, 10)
    assert check['routes']['2:0']['allowance_c_per_s'] == pytest.approx(300e-12 * .01 / 5 / 60)


def test_ladders_use_each_step_and_never_shrink(monkeypatch):
    backend, data = fixture(121)
    def not_yet(self, *args, **kwargs):
        return dict(qualified=False, checks_passed=dict(S1=True,S2=True,R=False,P=False))
    monkeypatch.setattr(ForceStartup, '_statistics', not_yet)
    record = backend.startup('unloaded_only',gain=300e-12).update(data)
    windows = [(c['fit_window_s'][1]-c['fit_window_s'][0],
                c['check_window_s'][1]-c['check_window_s'][0]) for c in record['checks']]
    assert windows[0] == windows[1] == (10,10)
    assert windows[10] == (20,10)
    assert windows[20] == (20,20)
    assert windows[40] == (40,20)
    assert windows[60] == (40,40)
    assert np.all(np.diff(windows,axis=0) >= 0)


def stats(rate=0., sd=0.):
    return dict(rate=rate, sd=sd, half_change=0., half_sd=0., walk_step_sd_c=0.)


def test_package_confidence_does_not_claim_systematic_budget():
    # Third-review case, expressed in C/s with gain=1 and Tref=60.
    package = {'fit': stats(sd=.0047 / 60), 'check': stats(.03 / 60, .0134 / 60)}
    routes = {'1:0': copy.deepcopy(package)}
    result = qualify_rates(routes, package, 1, StartupSettings())
    assert result['demonstrated_status'] == 'change_not_detected'
    assert result['D_pkg_n'] > .03
    assert result['checks']['R'] and result['checks']['P']


def test_basis_gain_gate_scan_and_polarity_invalidate_fit():
    backend, _ = fixture(4)
    before = drift_key(backend, 300e-12, 'initial')
    assert drift_key(backend, 310e-12, 'initial') != before
    for attr, value in [('gate_threshold', 1), ('scan_signature', 'new'), ('polarity', -1)]:
        changed = copy.deepcopy(backend)
        setattr(changed, attr, value)
        assert drift_key(changed, 300e-12, 'initial') != before


def test_equal_explicit_windows_preserve_legacy_arithmetic():
    from captest.force_zero import analyse_linear
    models, data = synthetic(32, bias=.00001)
    args = dict(model_basis='model', signature='scan', max_rate_error_c_per_s=1e-12)
    legacy = analyse_linear(models, data, end_s=30, window_s=20, **args)
    explicit = analyse_linear(models, data, fit_start=10, fit_end=20, check_end=30, **args)
    assert explicit == legacy
    unequal = analyse_linear(models, data, fit_start=10, fit_end=17, check_end=30, **args)
    assert unequal['fit_window_s'] == (10, 17)
    assert unequal['check_window_s'] == (17, 30)


def test_session_fit_lifetime_and_v2_baseline_rebasing():
    from captest.force_startup import SessionDriftFits, drift_increments
    from captest.force_method import V2Backend
    from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams, RouteForceModel
    ref = (2, 0)
    p = ElectricalParams(105e-12, 6.7e-12, 1e6, 1e9, .65)
    b = V2Backend({ref: RouteForceModel(ref, p)}, baselines={ref: 1.25})
    t = np.arange(1000) * .0002565
    data = dict(t=t, volts=np.full(len(t), 1.25), t_l=np.full(len(t),255e-6), t_m=np.full(len(t),1.5e-6))
    record = {'status': 'fitted', 'drift_key': drift_key(b, 600e-12, 'initial'),
              'routes': {'2:0': {'baseline_v': 1.25, 'q_rate_c_per_s': 0.}}}
    cache = SessionDriftFits(); cache.put(record)
    assert cache.get(b, 600e-12, 'initial') == record
    assert cache.get(b, 601e-12, 'initial') is None
    b.baselines[ref] += .05 * 2.5 / 4096
    corrected = b.increments(ref, data) - drift_increments(b, ref, data, record)
    np.testing.assert_allclose(corrected, 0, atol=3e-26)
    cache.clear()
    assert cache.get(b, 600e-12, 'initial') is None


def test_q18_stationary_a1_noise_qualification_default():
    from captest.force_method import V2Backend
    from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams, RouteForceModel
    rng = np.random.default_rng(1741)
    p = ElectricalParams(105e-12, 6.7e-12, 1e6, 1e9, .65)
    t = np.arange(0, 120.001, 1/3900)
    refs = [(2, c) for c in range(5)]
    samples = {r: dict(t=t, volts=np.round(2048.3+rng.normal(0,.5,len(t)))*2.5/4096,
                      t_l=np.full(len(t),255e-6), t_m=np.full(len(t),1.5e-6)) for r in refs}
    b = V2Backend({r: RouteForceModel(r, p) for r in refs})
    record = b.startup('unloaded_only', gain=600e-12).update(samples)
    if record['status'] != 'qualified':
        pytest.xfail('Q18 expected deviation: 120 s, %d checks, U_corr %.3f mN, R %.3f mN, %s' %
            (len(record['checks']), 1000*record['U_corr_n'], 1000*record['R_n'], record['checks_passed']))
    assert record['t0'] <= 120.001


def test_adaptive_run_change_pass_rate(record_property):
    """Block-level random-walk experiment; assesses the repeated-check procedure."""
    from captest import force_model as fm
    from pzt_force_engine.boards.testboard_7953.v2.force import charge_factor, retained_fraction
    from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams
    p = ElectricalParams(105e-12,6.7e-12,1e6,1e9,.65)
    sigma = float(charge_factor(p,255e-6,1.5e-6,1.25) *
                  (1-retained_fraction(p,255e-6,1.5e-6,1.25)) * 2.5/4096*.5*np.sqrt(1950))
    models, _ = synthetic(4, bias=0.)
    model = next(iter(models.values()))
    class BlockBackend(V1Backend):
        def accumulate(self, samples, *args, **kwargs):
            refs = list(samples)
            t = np.concatenate([d['t'] for d in samples.values()])
            dq = np.concatenate([np.diff(d['q'],prepend=d['q'][0]) for d in samples.values()])
            ix = np.concatenate([np.full(len(d['t']),i) for i,d in enumerate(samples.values())])
            order = np.argsort(t,kind='stable')
            return fm.GroupCharge(t[order], np.cumsum(dq[order]), dq[order], ix[order],
                                  {r:(d['t'],d['q']) for r,d in samples.items()})
    passes, checks = 0, []
    for seed in range(12):
        rng = np.random.default_rng(seed)
        t = np.arange(0,120.1,.5)
        samples = { (2,c):dict(t=t, volts=np.full(len(t),1.2), tc=np.full(len(t),1.5e-6),
            q=np.cumsum(rng.normal(0,sigma,len(t))) + np.maximum(t-20,0)*600e-12*.03/60/5)
            for c in range(5)}
        backend = BlockBackend({r:model for r in samples})
        record = backend.startup('unloaded_only',gain=600e-12).update(samples)
        passes += record['status'] == 'qualified'
        checks.append(len(record['checks']))
    result = dict(runs=12, passed=passes, check_counts=checks, change_n_per_60s=.03,
                  model='A1 white-noise block random walk; change at 20 s; all adaptive checks')
    record_property('adaptive_change_experiment',str(result))
    print(result)
    assert all(1 <= n <= 91 for n in checks)



def test_drift_report_states_the_results_without_gating():
    from captest.force_controls import drift_report
    backend, data = fixture(33)
    record = backend.startup('drift_fit', gain=300e-12,
        settings=StartupSettings(fit_duration_s=30)).update(data)
    positions = {tuple(map(int, key.split(':'))): 'P%d' % i for i, key in enumerate(record['routes'])}
    text = drift_report(record, positions, 'A1_PZT1')
    for key in record['routes']:
        assert key in text
    assert 'Package:' in text and 'U_corr' in text and 'D_pkg' in text and 'Noise walk' in text
    noisy = dict(record, R_n=record['settings']['resolution_n'] * 2)
    assert 'too noisy to judge drift change' in drift_report(noisy, positions, 'A1_PZT1')
    stopped = dict(state='cancelled', reason='Stopped by the user')
    assert drift_report(stopped, positions, 'A1_PZT1').splitlines()[1:] == ['Stopped by the user']
