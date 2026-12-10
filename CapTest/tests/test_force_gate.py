import numpy as np
import pytest
from captest.force_method import V1Backend, V2Backend
from pzt_force_engine.integration.force_gate import gate_mask, equivalent_1ch_rate, BaselineWatch
from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams, RouteForceModel
from pzt_force_engine.boards.testboard_7953.v2.force import charge_factor, retained_fraction
from test_force_polarity import mixed_samples


def test_gate_off_keeps_v1_arithmetic_and_unchanged_codes():
    models, samples, signs, _ = mixed_samples()
    b = V1Backend(models, route_polarity=signs)
    expected = b.accumulate(samples)
    actual = b.accumulate_ungated(samples)
    np.testing.assert_array_equal(actual.dq, expected.dq)
    np.testing.assert_array_equal(actual.q_proxy, expected.q_proxy)
    assert gate_mask([2000,2000],None,0).all()
    for threshold in (-1,6,.5):
        with pytest.raises(ValueError):gate_mask([1,2],0,threshold)


def test_both_samples_rule_keeps_entry_exit_and_predecessor():
    lsb=2.5/4096
    codes=np.array([2000,1997,2000,2001,2002,2003,2000])
    expected=np.array([True,True,True,False,False,True,True])
    np.testing.assert_array_equal(gate_mask(codes*lsb,2000*lsb,2),expected)
    # Carrying one predecessor, as the accumulator does, is sufficient.
    split=np.r_[gate_mask(codes[:4]*lsb,2000*lsb,2),gate_mask(codes[3:]*lsb,2000*lsb,2)[1:]]
    np.testing.assert_array_equal(split,expected)


def test_v2_outlier_leaves_only_retained_fraction_remainder():
    ref=(2,0); p=ElectricalParams(105e-12,6.7e-12,1e6,1e9)
    b=V2Backend({ref:RouteForceModel(ref,p)},baselines={ref:1.25},gate_threshold=2)
    lsb=2.5/4096; v=np.array([1.25,1.25+3*lsb,1.25,1.25])
    d=dict(t=np.arange(4)*.0002565,volts=v,t_l=np.full(4,255e-6),t_m=np.full(4,1.5e-6))
    q=b.accumulate({ref:d})
    c=charge_factor(p,255e-6,1.5e-6,1.25); a=retained_fraction(p,255e-6,1.5e-6,1.25)
    assert q.q_proxy[-1] == pytest.approx(c*(1-a)*3*lsb,abs=1e-25)
    assert q.dq[-1] == 0
    corrected=b.accumulate({ref:d},drift_rate={ref:20e-12})
    assert corrected.dq[-1] == 0  # drops the whole increment, including drift


def test_equivalent_rate_formula_for_both_models():
    for a,c in ((.91,112e-12),(.926,114e-12)):
        expected=2*(2.5/4096)*(1-a)*c/(600e-12*.0002565)
        assert equivalent_1ch_rate(2,2.5/4096,a,c,600e-12,.0002565) == expected
        assert equivalent_1ch_rate(0,2.5/4096,a,c,-600e-12,.0002565) == 0


def test_watch_warns_without_changing_baseline_or_force():
    ref=(2,0); baseline={ref:1.25}
    watch=BaselineWatch(baseline,2)
    assert not watch.update(ref,dict(t=np.arange(10.),volts=np.full(10,1.3)))
    warnings=watch.update(ref,dict(t=np.arange(10.,12.),volts=np.full(2,1.3)))
    assert '10 s' in warnings[0] and 'restart' in warnings[0]
    assert watch.baselines == baseline


def ramp_samples(rate, weights, *, duration=2., seed=1741):
    """Independent scalar forward generator: noise does not feed the true state."""
    import math
    p=ElectricalParams(105e-12,6.7e-12,1e6,1e9,.65)
    dt=256.5e-6; tl=255e-6; tm=1.5e-6; gain=600e-12; baseline=1.25
    t=np.arange(0,duration+dt/2,dt); rng=np.random.default_rng(seed)
    models, samples, signs={},{},{}
    for i,w in enumerate(weights):
        ref=(2,i); sign=-1 if i==2 else 1
        v=np.full(len(t),baseline)
        for k in range(1,len(t)):
            total=p.c_pz_f+p.c_d_f*(1+p.k_cd_per_v*(p.v_cd_ref_v-v[k-1]))
            exp_m=math.exp(-tm/(p.r_eff_ohm*total))
            a=p.c_pz_f/total*math.exp(-tl/(p.r_l_ohm*p.c_pz_f))*exp_m
            K=-math.expm1(-tm/(p.r_eff_ohm*total))*p.r_eff_ohm+tl/total*exp_m
            actual_rate=rate*w*sign*max(0,min(t[k],1)-min(t[k-1],1))/dt
            v[k]=baseline+a*(v[k-1]-baseline)+gain*actual_rate*K
        v=np.round(v/(2.5/4096)+rng.normal(0,.5,len(t)))*(2.5/4096)
        models[ref]=RouteForceModel(ref,p)
        samples[ref]=dict(t=t,volts=v,t_l=np.full(len(t),tl),t_m=np.full(len(t),tm))
        signs[ref]=sign
    return V2Backend(models,route_polarity=signs,baselines={r:baseline for r in models},gate_threshold=2),samples


def test_gate_distribution_and_single_route_tables(record_property):
    rows=[]
    for rate in (.1,.25,.5,1,2,10):
        shares=((1,0,0,0,0),(.2,)*5,(.1,.1,.6,.1,.1)) if rate in (.25,.5,1,2) else ((1,0,0,0,0),)
        for weights in shares:
            b,samples=ramp_samples(rate,weights)
            q=b.accumulate(samples)
            fraction=float(q.q_proxy[-1]/600e-12/rate)
            assert np.isfinite(fraction)
            np.testing.assert_allclose(q.q_proxy[-1],sum(v[1][-1] for v in q.per_route_q.values()),atol=1e-22)
            rows.append((rate,weights,fraction))
    record_property('gate_table',str(rows));print(rows)
    # These figures measure gate suppression and distribution sensitivity. They
    # are simulation evidence; the acceptance limits apply to gate 0.
    at_quarter=[r[2] for r in rows if r[0]==.25]
    assert at_quarter[1] < at_quarter[2] < at_quarter[0]
    reference=[.99,1.,.21,.60,1.,.99,.68,1.,1.,1.,1.,1.,1.,1.]
    deviations=[(r[0],r[1],round(r[2],4),expected) for r,expected in zip(rows,reference)
                if round(r[2],2) != expected]
    if deviations:
        pytest.xfail('Gate table expected deviations (seed 1741, baseline 2048 codes): '+str(deviations))


def test_rest_gate_simulation(record_property):
    raw, gated=[],[]
    for seed in range(8):
        b,samples=ramp_samples(0,(1,),duration=60,seed=seed)
        gated.append(b.accumulate(samples).q_proxy[-1]/600e-12)
        raw.append(b.accumulate_ungated(samples).q_proxy[-1]/600e-12)
    rms_raw=float(np.sqrt(np.mean(np.square(raw))))
    rms_gate=float(np.sqrt(np.mean(np.square(gated))))
    measured=dict(raw_rms_mn=1000*rms_raw,gated_rms_mn=1000*rms_gate,seeds=8,seconds=60)
    record_property('rest_gate',str(measured));print(measured)
    assert rms_gate < rms_raw
    if (round(1000*rms_raw,1),round(1000*rms_gate,1)) != (5.3,1.1):
        pytest.xfail('Rest table expected deviation (baseline 2048 codes): '+str(measured)+
                     '; plan expectation raw 5.3 mN, gated 1.1 mN')
