import copy
from dataclasses import replace
from types import SimpleNamespace
import numpy as np
import pytest
from captest import display_rl, display_baseline as db, force_display as fd
from test_force_display_v2 import fixture


def samples(parameters, t, values):
    return {r:dict(t=t,volts=values if np.ndim(values) else np.full(len(t),values),valid=np.ones(len(t),bool)) for r in parameters.models}


def test_r_l_is_per_route_copy_and_invalidates_drift():
    p,_=fixture();before=p.backend().basis_hash()
    altered=display_rl.apply(p,{'2:0':3e9})
    assert p.models[(2,0)].params.r_l_ohm==1e9 and p.drift
    assert altered.models[(2,0)].params.r_l_ohm==3e9
    assert altered.models[(2,1)].params.r_l_ohm==1e9
    assert altered.drift is None and altered.backend().basis_hash()!=before
    restored=display_rl.apply(altered,{'2:0':1e9})
    assert restored.backend().basis_hash()==before
    assert fd.DisplayParameters.from_json(altered.to_json()).r_l==altered.r_l


@pytest.mark.parametrize('value',[0,-1,float('nan'),float('inf')])
def test_invalid_r_l_refused(value):
    p,_=fixture()
    with pytest.raises(ValueError):display_rl.apply(p,{'2:0':value})


def test_replay_r_l_changes_force_without_touching_sources(tmp_path):
    p,data=fixture();frame=fd.calculate_frame(p,data)
    run=SimpleNamespace(parameters=p,frame=frame,error='',saved_path=None,backend=p.backend(),
        startup=SimpleNamespace(samples=data),drift_fit_age_s=12.,result=SimpleNamespace(raw_file='',
        samples=data,valid=True,reasons=lambda:[],sweeps=5000,duration_s=5.,config=p.scan))
    path=fd.save_recording(run,tmp_path/'test.force.json');before={f:f.read_bytes() for f in tmp_path.iterdir()}
    changed,replay,body=fd.load_recording(path,r_l_values={'2:0':3e9})
    assert body['replay']['differs_from_recording'] and changed.drift is None
    assert not np.array_equal(replay.force,frame.force)
    variant=fd.save_replay(path,tmp_path/'variant.force.json',r_l_values={'2:0':3e9})
    _,saved,saved_body=fd.load_recording(variant)
    np.testing.assert_array_equal(saved.force,replay.force)
    assert saved_body['replay']['differs_from_recording']
    with pytest.raises(ValueError,match='new name'):fd.save_replay(path,path,r_l_values={'2:0':3e9})
    assert all(f.read_bytes()==value for f,value in before.items())


def test_settling_default_windows_and_averaging_are_seconds_not_visits():
    p,_=fixture();t=np.arange(1,3001)/100;data=samples(p,t,1.25)
    for split in (1,73):
        observer=db.BaselineAcquisition(p)
        for ix in np.array_split(np.arange(len(t)),split):observer.feed({r:{k:v[ix] for k,v in d.items()} for r,d in data.items()})
        assert observer.done and observer.checked_end==20
        for row in observer.rows.values():
            assert row['status']=='settled' and row['value_v']==1.25
            assert row['settle_s']==10 and row['settle_visits']==1000 and row['averaging_visits']==1000


def test_slow_tail_delays_settling_and_timeout_is_partial():
    p,_=fixture();t=np.arange(.01,60.01,.01);lsb=p.provenance['span_volts']/4096
    data=samples(p,t,1.25+7*lsb*np.exp(-t/5))
    observer=db.BaselineAcquisition(p,db.SettlingSettings(timeout_s=60))
    observer.feed(data)
    assert observer.done and all(r['settle_s']>10 for r in observer.rows.values())
    data=samples(p,t,1.25);data[(2,0)]['volts']=1.25+.2*lsb*t
    partial=db.BaselineAcquisition(p,db.SettlingSettings(timeout_s=60));partial.feed(data)
    assert partial.rows['2:0']['status']=='not settled'
    assert all(v['status']=='settled' for k,v in partial.rows.items() if k!='2:0')


def test_spike_flag_prevents_settling():
    p,_=fixture();t=np.arange(.01,60.01,.01);v=np.full(len(t),1.25);v[::20]+=.1
    observer=db.BaselineAcquisition(p,db.SettlingSettings(timeout_s=60));observer.feed(samples(p,t,v))
    assert observer.done and all(r['status']=='not settled' for r in observer.rows.values())


def test_saved_vinf_minimal_keys_history_and_restart_check(tmp_path):
    p,_=fixture();t=np.arange(.01,30.01,.01);observer=db.BaselineAcquisition(p);observer.feed(samples(p,t,1.25))
    store=db.BaselineStore(tmp_path/'vinf_latest.json');assert store.put(p,observer.rows)=={}
    rows=store.get(p);assert len(rows)==5
    altered=display_rl.apply(p,{'2:0':3e9});altered.d33*=2;altered.gate_threshold=2;altered.method='V1'
    assert store.get(altered)==rows
    altered.scan=replace(p.scan,lag_us=p.scan.lag_us+1);assert store.get(altered)=={}
    check=db.BaselineAcquisition(p,saved=rows);check.feed(samples(p,t,1.25));assert check.done
    assert all(r['status']=='settled' for r in check.rows.values())
    wrong=db.BaselineAcquisition(p,saved=rows);wrong.feed(samples(p,t,1.25+2*p.provenance['span_volts']/4096))
    assert all(r['status']=='mismatch' for r in wrong.rows.values())
    comparison=store.put(p,observer.rows)
    assert len(comparison)==5 and all(r['delta_lsb']==0 for r in comparison.values())
    assert all(len(r['history'])==1 for r in store._read()['records'].values())


def test_partial_source_is_display_only(tmp_path):
    from test_force_v2_sources import source_file,load
    from captest.display_package import models_and_reasons
    path,gm,settings,_=source_file(tmp_path,failed='2:2');source=load(path,gm,settings)
    with pytest.raises(ValueError):source.route_models('A1_PZT1')
    models,reasons=models_and_reasons(source,'A1_PZT1')
    assert len(models)==4 and '2:2' in reasons
    p=fd.parameters_from_calibration(source,gm,'A1_PZT1',settings,partial=True)
    assert len(p.models)==4 and len(p.scan.routes)==5 and not p.measured['2:2']['measured']


def test_failed_new_baseline_supersedes_old_valid_baseline(tmp_path):
    p,_=fixture();t=np.arange(1,3001)/100;observer=db.BaselineAcquisition(p);observer.feed(samples(p,t,1.25))
    store=db.BaselineStore(tmp_path/'vinf_latest.json');store.put(p,observer.rows)
    rows=copy.deepcopy(observer.rows);rows['2:0']=dict(status='not settled',check=dict(slope_lsb_per_s=.2))
    store.put(p,rows)
    assert '2:0' not in store.get(p) and len(store.get(p))==4
    assert len(store._read()['records'][db.key(p,(2,0))]['history'])==1


def test_product_session_requires_vinf_and_uses_default_settling(tmp_path):
    from test_capture import make
    p,_=fixture();client,_,_=make(version='1.12.0',noise=0.)
    from captest import force_display_timing as timing
    p.scan=timing.scan_for_rate(tuple(p.models),600.);p.sampling=timing.prediction(p.scan,'V2',600.)
    with pytest.raises(ValueError,match='Calculate V_inf first'):
        fd.SettledForceDisplaySession(p,client,tmp_path/'start',simulated=True)
    run=fd.SettledForceDisplaySession(p,client,tmp_path/'calc',simulated=True,mode='calc_vinf')
    run.start()
    while run.tick():pass
    assert run.finish().valid and not run.error
    assert run.settler.checked_end==20 and all(r['status']=='settled' for r in run.parameters.vinf.values())
    live=fd.SettledForceDisplaySession(p,client,tmp_path/'live',simulated=True,baseline_records=run.parameters.vinf)
    live.start(max_sweeps=15000)
    while live.tick():pass
    assert live.finish().valid and not live.error
    assert live.force_started and live.parameters.startup['t0']>=17
    assert live.parameters.startup['stored_vinf_used']
    assert all(live.parameters.baselines[r]==run.parameters.vinf['%d:%d'%r]['value_v'] for r in p.models)


def test_optional_simulator_slow_process_delays_default_baseline(tmp_path):
    from test_capture import make
    p,_=fixture();client,device,_=make(version='1.12.0',noise=0.)
    from captest import force_display_timing as timing
    p.scan=timing.scan_for_rate(tuple(p.models),600.);p.sampling=timing.prediction(p.scan,'V2',600.)
    device.config.display_slow_settling_lsb=20;device.config.display_slow_tau_s=5
    run=fd.SettledForceDisplaySession(p,client,tmp_path,simulated=True,mode='calc_vinf')
    run.start()
    while run.tick():pass
    assert run.finish().valid and not run.error
    assert run.settler.checked_end>20
    assert all(row['settle_s']>10 for row in run.parameters.vinf.values())


def test_invalid_sensor_values_do_not_abort_other_baselines():
    p,_=fixture();t=np.arange(1,6001)/100;data=samples(p,t,1.25)
    data[(2,0)]['valid'][:]=False
    observer=db.BaselineAcquisition(p,db.SettlingSettings(timeout_s=60));observer.feed(data)
    assert observer.rows['2:0']['status']=='not settled'
    assert sum(row['status']=='settled' for row in observer.rows.values())==4


def test_product_session_refuses_stored_value_from_different_acquisition(tmp_path):
    from captest import force_display_timing as timing
    from test_capture import make
    p,_=fixture();p.scan=timing.scan_for_rate(tuple(p.models),600.);p.sampling=timing.prediction(p.scan,'V2',600.)
    t=np.arange(1,3001)/100;observer=db.BaselineAcquisition(p);observer.feed(samples(p,t,1.25))
    store=db.BaselineStore(tmp_path/'values.json');store.put(p,observer.rows);records=store.get(p)
    changed=copy.deepcopy(p);changed.scan=replace(p.scan,lag_us=p.scan.lag_us+1)
    client,_,_=make(version='1.12.0')
    with pytest.raises(ValueError,match='key differs'):
        fd.SettledForceDisplaySession(changed,client,tmp_path/'display',simulated=True,baseline_records=records)


def test_r_l_preference_identity_is_physical_and_manual_override_has_no_fitted_se(tmp_path):
    from test_force_v2_sources import source_file,load
    path,gm,settings,_=source_file(tmp_path);source=load(path,gm,settings)
    original=display_rl.selection_key(source,'A1_PZT1')
    source.data['array_labels']['1']='OTHER'
    assert display_rl.selection_key(source,'A1_PZT1')!=original
    p,_=fixture();p.r_l['2:0']=dict(r_l_ohm=1e9,fit_r_l_ohm=1e9,fit_source='fitted',se_ohm=1e7)
    changed=display_rl.apply(p,{'2:0':3e9});assert changed.r_l['2:0']['se_ohm'] is None
    reset=display_rl.apply(changed,{'2:0':1e9});assert reset.r_l['2:0']['se_ohm']==1e7


def test_corrupt_vinf_is_reported_and_preserved_when_remeasured(tmp_path):
    p,_=fixture();t=np.arange(1,3001)/100;observer=db.BaselineAcquisition(p);observer.feed(samples(p,t,1.25))
    store=db.BaselineStore(tmp_path/'vinf_latest.json');store.put(p,observer.rows)
    store.path.write_bytes(b'{broken');before=store.path.read_bytes()
    assert store.get(p)=={} and store.last_notice
    store.put(p,observer.rows)
    backups=list(tmp_path.glob('*_invalid_*.json'))
    assert len(backups)==1 and backups[0].read_bytes()==before
    assert len(store.get(p))==5
