"""Incremental live calculations equal a whole recalculation of the capture, bit for bit."""
import numpy as np
import pytest

from captest import force_model as fm, sensor_groups
from captest.force_display import DisplayParameters, calculate_frame
from captest.live_charge import IncrementalCharge
from test_force_session import make_rig, make_controller, advance_to
from test_force_v2_sources import source_file, load


def controller(method, tmp_path):
    gm = sensor_groups.resolve('TestBoard_7953')
    if method == 'V2':
        path, gm, settings, _ = source_file(tmp_path)
        rig = list(make_rig(gm, noise=.5, measure=False, firmware_version='1.12.0'))
        rig[3] = load(path, gm, settings)
    else:
        rig = list(make_rig(gm, noise=.5, measure=True, firmware_version='1.12.0'))
    return make_controller(gm, rig, tmp_path)


def snapshot(ctl):
    samples, _ = ctl.session.assembler.live_samples()
    return ctl.timing.apply(samples, strict=False) if ctl.timing else samples


def whole_frame(ctl, samples):
    params = DisplayParameters(ctl.group.group_id, ctl.models, {r.ref: r.position for r in ctl.group.routes},
        ctl.route_polarity, ctl.polarity, ctl.scan, ctl.d33_initial, 'initial', 'current initial d33',
        ctl.unloaded_correction, ctl.leakage_models, 'included' if ctl.unloaded_correction else 'none', [],
        {'span_volts': ctl.settings.vref, 'array_labels': ctl.forces.data['array_labels']},
        method=ctl.method, gate_threshold=ctl.gate_threshold, startup=ctl.startup.record,
        baselines=ctl._run_baselines)
    return calculate_frame(params, samples)


def assert_charge_equal(a, b):
    for name in ('t', 'q_proxy', 'dq', 'route'):
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name))
    assert list(a.per_route_q) == list(b.per_route_q)
    for ref in a.per_route_q:
        np.testing.assert_array_equal(a.per_route_q[ref][0], b.per_route_q[ref][0])
        np.testing.assert_array_equal(a.per_route_q[ref][1], b.per_route_q[ref][1])


def test_incremental_charge_matches_whole_accumulation_with_breaks(tmp_path):
    ctl = controller('V1', tmp_path)
    ctl.start_trial()
    advance_to(ctl, 12)
    samples = snapshot(ctl)
    ref = next(iter(samples))
    samples[ref]['valid'] = samples[ref]['valid'].copy()
    samples[ref]['valid'][700:705] = False                 # an unlinked stretch inside one block
    args = (None, ctl.polarity, ctl.leakage_models or None, None, ctl.route_polarity)
    calculator = IncrementalCharge(ctl.models, polarity=ctl.polarity, leakage=ctl.leakage_models or None,
                                   route_polarity=ctl.route_polarity)
    n = len(samples[ref]['t'])
    for end in (1, 2, 333, 701, 702, 2000, n):
        part = {r: {k: v[:end] for k, v in d.items()} for r, d in samples.items()}
        assert_charge_equal(calculator.update(part), fm.accumulate(ctl.models, part, *args))
    shorter = {r: {k: v[:500] for k, v in d.items()} for r, d in samples.items()}
    assert_charge_equal(calculator.update(shorter), fm.accumulate(ctl.models, shorter, *args))
    ctl.cancel_trial()


def test_v1_start_up_check_and_view_share_one_charge(tmp_path, monkeypatch):
    ctl = controller('V1', tmp_path)
    seen = []
    original = ctl.backend.__class__.accumulate_ungated

    def counted(self, samples, *args, **kwargs):
        seen.append(len(next(iter(samples.values()))['t']))
        return original(self, samples, *args, **kwargs)

    monkeypatch.setattr(ctl.backend.__class__, 'accumulate_ungated', counted)
    ctl.start_trial()
    for t in np.arange(1, 32, .5):
        advance_to(ctl, t)
        view = ctl.live_view()
        if view is not None and view.phase == "unloaded_drift":
            whole = fm.accumulate(ctl.models, snapshot(ctl), {}, ctl.polarity, ctl.leakage_models or None,
                                  None, ctl.route_polarity)
            np.testing.assert_array_equal(view.t, whole.t)
            np.testing.assert_array_equal(view.q_proxy, whole.q_proxy)
    assert ctl.startup.record['checks'], 'no start-up check ran'
    assert not seen, 'start-up recalculated the whole capture'
    ctl.cancel_trial()


@pytest.mark.parametrize('method', ['V1', 'V2'])
def test_live_trial_frame_and_residuals_equal_the_whole_recalculation(method, tmp_path):
    ctl = controller(method, tmp_path)
    ctl.start_trial()
    advance_to(ctl, 33)
    assert ctl.startup.record.get('state') == 'completed', ctl.startup.record.get('status')
    for t in np.arange(33.5, 70, 2.5):
        advance_to(ctl, t)
        view = ctl.live_view()
        samples = snapshot(ctl)
        frame = whole_frame(ctl, samples)
        np.testing.assert_array_equal(view.t, frame.t)
        np.testing.assert_array_equal(view.force_n, frame.force)
        backend = ctl.backend
        for ref, data in samples.items():
            rt, e = view.residuals[ref]
            whole = backend.residual(ref, {k: v for k, v in data.items() if k != 'generation'})[0]
            shown = np.asarray(data['t']) >= data['t'][-1] - 30
            assert rt[0] < data['t'][-1] - 30
            np.testing.assert_array_equal(e[-shown.sum():], whole[shown])
    ctl.cancel_trial()
    ctl.start_trial()
    assert ctl._live_frame_state is None and ctl._live_charge is None
    ctl.cancel_trial()
