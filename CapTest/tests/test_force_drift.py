import copy
import numpy as np
import pytest
from captest import force_zero
from captest.force_method import V1Backend
from captest.force_drift import evidence
from test_force_zero import synthetic


def arguments(backend):
    return dict(fit_start=10.,fit_end=20.,check_end=30.,model_basis='model',signature='scan',
                max_rate_error_c_per_s=1e-12,backend=backend)


def test_threshold_zero_calls_the_extended_linear_path_exactly(monkeypatch):
    models,data=synthetic(31)
    b=V1Backend(models)
    expected=force_zero.analyse_linear(models,data,**arguments(b))
    original=force_zero.analyse_linear; calls=[]
    def track(*args,**kw):
        calls.append(kw);return original(*args,**kw)
    monkeypatch.setattr(force_zero,'analyse_linear',track)
    actual=force_zero.analyse_deployed(models,data,**arguments(b))
    assert actual == expected and len(calls)==1


def test_gated_rate_removes_training_and_holdout_drift():
    models,data=synthetic(31)
    ref=next(iter(models))
    b=V1Backend(models,gate_threshold=2,baselines={ref:1.2})
    fit=force_zero.analyse_deployed(models,data,**arguments(b))
    assert fit['status']=='qualified',fit
    rate=fit['routes']['2:0']['q_rate_c_per_s']
    q=b.accumulate(data,drift_rate={ref:rate})
    t,charge=q.per_route_q[ref]
    for a,z in ((10,20),(20,30)):
        select=(t>=a)&(t<=z)
        slope=np.polyfit(t[select],charge[select],1)[0]
        assert abs(slope)<1e-22


def test_zero_exposure_turns_correction_off_without_blocking_startup():
    models,data=synthetic(31,bias=0.)
    ref=next(iter(models))
    data[ref]['volts'][:]=1.2
    b=V1Backend(models,gate_threshold=2,baselines={ref:1.2})
    fit=force_zero.analyse_deployed(models,data,**arguments(b))
    assert fit['status']=='insufficient_evidence' and not fit['correction_enabled']
    assert fit['routes']['2:0']['q_rate_c_per_s']==0
    record=b.startup('unloaded_only',gain=600e-12).update(data)
    assert record['status']=='qualified' and not record['correction_enabled']
    assert record['gated_fit']['status']=='insufficient_evidence'


def test_a_route_without_gated_drift_does_not_switch_off_the_others(monkeypatch):
    import dataclasses
    from captest.force_startup import drift_increments
    models,data=synthetic(31)
    ref=next(iter(models));flat=(2,1)
    models[flat]=dataclasses.replace(models[ref],ref=flat)
    data[flat]={k:np.array(v,copy=True) for k,v in data[ref].items()}
    data[flat]['volts'][:]=1.2                                 # never crosses the gate
    b=V1Backend(models,gate_threshold=2,baselines={ref:1.2,flat:1.2})
    fit=force_zero.analyse_deployed(models,data,**arguments(b))
    assert fit['status']=='partial' and fit['correction_enabled'],fit['reasons']
    assert fit['corrected_routes']==['2:0']
    assert fit['routes']['2:0']['outcome']=='corrected' and fit['routes']['2:0']['q_rate_c_per_s']!=0
    assert fit['routes']['2:1']['outcome']=='gate_closed' and fit['routes']['2:1']['q_rate_c_per_s']==0
    # The start-up freezes its own baselines; give it this fit so only the
    # per-route mapping onto the start-up record is tested here.
    monkeypatch.setattr(force_zero,'analyse_deployed',lambda *a,**k:copy.deepcopy(fit))
    record=b.startup('unloaded_only',gain=600e-12).update(data)
    assert record['state']=='completed' and record['correction_enabled']
    assert record['routes']['2:0']['correction_enabled'] and not record['routes']['2:1']['correction_enabled']
    assert record['routes']['2:0']['q_rate_c_per_s']==fit['routes']['2:0']['q_rate_c_per_s']
    assert any('2:1 gate rarely open' in w for w in record['warnings'])
    assert np.any(drift_increments(b,ref,data[ref],record)!=0)
    assert not np.any(drift_increments(b,flat,data[flat],record))


def test_changed_holdout_turns_the_gated_correction_off():
    from test_force_zero import adaptive_samples
    model,data=adaptive_samples(lambda t: .0005 + (.0005 if t>=20 else 0),duration=31)
    b=V1Backend({model.ref:model},gate_threshold=2,baselines={model.ref:1.2})
    fit=force_zero.analyse_deployed(b.models,{model.ref:data},**arguments(b))
    assert fit['status']=='insufficient_evidence'
    assert any('holdout' in reason for reason in fit['reasons'])
    assert all(row['q_rate_c_per_s']==0 for row in fit['routes'].values())


def test_a_correction_that_removes_most_of_the_holdout_drift_is_kept():
    # The drift grows 20% at t=20: the fitted rate leaves 1/6 of the holdout drift,
    # far above the error budget, but removes 83% of it.
    from test_force_zero import adaptive_samples
    from captest.force_drift import MIN_REMOVED_FRACTION
    model,data=adaptive_samples(lambda t: .0005 + (.0001 if t>=20 else 0),duration=31)
    b=V1Backend({model.ref:model},gate_threshold=2,baselines={model.ref:1.2})
    fit=force_zero.analyse_deployed(b.models,{model.ref:data},**arguments(b))
    row=fit['routes']['%d:%d'%model.ref]
    assert fit['status']=='qualified' and row['correction_enabled'],fit['reasons']
    assert abs(row['check_corrected_q_rate_c_per_s'])>10*1e-12/5      # outside the old budget
    assert MIN_REMOVED_FRACTION<=row['check_removed_fraction']<.9


def test_center_gate_applies_only_to_the_center_position():
    import dataclasses
    models,data=synthetic(31)
    ref=next(iter(models));center=(2,1)
    models[center]=dataclasses.replace(models[ref],ref=center)
    data[center]={k:np.array(v,copy=True) for k,v in data[ref].items()}
    positions={ref:'B',center:'C'};baselines={ref:1.2,center:1.2}
    same=V1Backend(models,positions=positions,gate_threshold=2,baselines=baselines)
    equal=V1Backend(models,positions=positions,gate_threshold=2,center_gate_threshold=2,baselines=baselines)
    split=V1Backend(models,positions=positions,gate_threshold=2,center_gate_threshold=5,baselines=baselines)
    assert equal.basis_hash()==same.basis_hash() and split.basis_hash()!=same.basis_hash()
    assert split.route_gates()=={ref:2,center:5} and split.gate_text()=='outer 2 / center 5 LSB'
    assert np.array_equal(split.gate_mask(ref,data[ref]),same.gate_mask(ref,data[ref]))
    wide=V1Backend(models,positions=positions,gate_threshold=5,baselines=baselines)
    assert np.array_equal(split.gate_mask(center,data[center]),wide.gate_mask(center,data[center]))
    q=split.accumulate(data)
    assert np.array_equal(q.per_route_q[ref][1],same.accumulate(data).per_route_q[ref][1])
    assert np.array_equal(q.per_route_q[center][1],wide.accumulate(data).per_route_q[center][1])
    only_center=V1Backend(models,positions=positions,gate_threshold=0,center_gate_threshold=3,baselines=baselines)
    assert only_center.any_gate and only_center.route_gates()=={ref:0,center:3}
    assert not V1Backend(models,positions=positions).any_gate


@pytest.mark.parametrize('tau,wall,reason', [
    ([0,.1,.2,.3,.4,.5],10,'exposure'),
    ([0,0,0,0,3],10,'blocks'),
    ([0,0,0,0,0,0],10,'rank'),
    (np.arange(10000.,10006.),10,'condition')])
def test_each_exposure_guard(tau,wall,reason):
    result=evidence(tau,wall)
    assert any(reason in r for r in result['reasons'])
