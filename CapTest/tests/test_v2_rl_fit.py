from dataclasses import replace
import numpy as np
import pytest
from captest import v2_rl_fit as rl,v2_fit
from pzt_force_engine.boards.testboard_7953.v2.forward import ElectricalParams,predict_next


def make_inputs(resistance,noise=1e-4):
    params=ElectricalParams(105e-12,6.7e-12,1e6,resistance,.65)
    rng=np.random.default_rng(7953);inputs=[]
    for lag in (0.,250.,500.,1000.,2000.,5000.,10000.,20000.):
        v=np.linspace(.4,2.1,300);tl=np.full(len(v),lag*1e-6+2e-6);tm=np.full(len(v),1.5e-6)
        y=predict_next(params,v,tl,tm,1.2)+rng.normal(0,noise,len(v))
        inputs.append(v2_fit.FitInput(str(lag),str(lag),v,y,tl,tm,1.2,noise/20,noise,lag_l_us=lag))
    return params,inputs


@pytest.mark.parametrize('truth',[1e9,6e9,10e9])
def test_exact_leak_recovers_sensor_resistance_at_long_lags(truth):
    params,inputs=make_inputs(truth)
    result=rl.fit(inputs,replace(params,r_l_ohm=10e9))
    assert result['status']=='FITTED',result
    assert result['r_l_ohm']==pytest.approx(truth,rel=.01)
    assert result['se_ohm']>0 and result['display_default_available']
    assert result['fixed_electrical']==rl.fixed_fields(params)
    assert result['lag_l_range_us']==[0.,20000.]
    assert len(result['per_lag'])==8


def test_unresolved_resistance_reports_profile_lower_bound_not_fake_value():
    params,inputs=make_inputs(1e300)
    result=rl.fit(inputs,params)
    assert result['status']=='LOWER_BOUND',result
    assert result['r_l_origin']=='fitted lower bound'
    assert result['r_l_ohm']>10e9
    assert result['all_lags']['infinity_in_profile']
    assert result['display_effect_mn_per_s_per_lsb'] is not None


def test_inconsistent_short_and_long_lags_select_short_result():
    params,short=make_inputs(1e9,noise=1e-5);_,long=make_inputs(10e9,noise=1e-5)
    inputs=[a if a.lag_l_us<=2000 else b for a,b in zip(short,long)]
    result=rl.fit(inputs,params)
    assert 'SHORT_LONG_INCONSISTENT' in result['flags']
    assert result['selection']=='short_lag' and result['r_l_ohm']==pytest.approx(1e9,rel=.02)


def test_early_window_and_residual_model_flags_are_reported():
    params,inputs=make_inputs(1e9);_,late=make_inputs(10e9)
    result=rl.fit(inputs,params,late_inputs=late)
    assert 'EARLY_WINDOW_SENSITIVE' in result['flags']
    assert not result['display_default_available']


def test_no_force_leak_limit_is_applied_to_voltage_fit():
    params,inputs=make_inputs(1e8,noise=1e-5)
    assert .02/(params.r_l_ohm*params.c_pz_f)>.02
    result=rl.fit(inputs,params)
    assert result['status']=='FITTED' and result['r_l_ohm']==pytest.approx(1e8,rel=.02)


def test_fitted_default_requires_evidence_and_unchanged_electrical():
    from captest import force_evidence
    params,inputs=make_inputs(6e9);result=rl.fit(inputs,params)
    result['content_sha256']=force_evidence.digest(result)
    assert rl.validated_default(dict(r_l_fit=result),params)
    assert not rl.validated_default(dict(r_l_fit=result),replace(params,c_pz_f=110e-12))
    result['r_l_ohm']=1e9
    assert not rl.validated_default(dict(r_l_fit=result),params)


def test_simulator_sweep_saves_raw_records_and_reports_frame_limits(tmp_path,monkeypatch):
    from captest import v2_test as vt,v2_io
    from captest.client import CapTestClient
    from captest.link import VirtualClock
    from captest.sim import SimConfig,SimulatedDevice
    from captest.simbase import SimLink
    monkeypatch.setenv('CAPTEST_RESULTS_DIR',str(tmp_path))
    clock=VirtualClock();device=SimulatedDevice(SimConfig(noise_lsb=.05,v2_r_l_ohm=6e9),clock=clock)
    truth=device.v2.truth(2,0);truth.pop('v_vmid')
    params=ElectricalParams(**truth)
    setup=vt.V2TestSetup(routes=[(2,0)],max_record_s=600.,pilot=False)
    session=vt.V2Session('TestBoard_7953',2.5,setup,board_instance='sim',
        array_labels={'1':'TEST-1','2':'TEST-2'},origin='simulated')
    result=rl.run(CapTestClient(SimLink(device)),session,{(2,0):params},clock=clock)
    assert len(session.transients)==18 and device.parked
    row=result['routes']['2:0']
    assert any(r['status']=='NOT_SETTLED' for r in row['records'])
    assert row['vinf_vs_lag']
    assert row['status'] in ('FITTED','LOWER_BOUND','MODEL_MISFIT'),row
    if row['display_default_available']:
        assert row['r_l_ohm']==pytest.approx(6e9,rel=.25)
    restored=v2_io.load_session(session.folder/'session.json')
    assert len(restored.transients)==18
    assert restored.analyses[-1]['result']['status']==row['status']


def test_latest_publication_and_display_default_keep_capacitances(tmp_path,monkeypatch):
    import json
    from captest import v2_test as vt,v2_io,display_rl,force_display as fd
    from test_force_v2_sources import source_file,load
    monkeypatch.setenv('CAPTEST_RESULTS_DIR',str(tmp_path))
    path,gm,settings,_=source_file(tmp_path)
    source=load(path,gm,settings);source.set_d33_eff('A1_PZT1',650e-12,{'status':'validated'});source.save(path)
    original_hash=source.electrical_hash('A1_PZT1')
    model=source._models[(2,0)];_,inputs=make_inputs(6e9)
    # Synthetic transitions use this test source's fixed electrical model.
    rng=np.random.default_rng(9);actual=replace(model.params,r_l_ohm=6e9)
    inputs=[replace(row,v_next=predict_next(actual,row.v_t,row.t_l,row.t_m,row.v_inf)+rng.normal(0,1e-4,row.n)) for row in inputs]
    result=rl.fit(inputs,model.params)
    assert result['display_default_available']
    session=vt.V2Session('TestBoard_7953',settings.vref,vt.V2TestSetup(routes=[(2,0)]),board_instance='b1',
        array_labels=settings.array_labels,origin='simulated')
    latest=rl.publish(session,{'2:0':result},source._entries,force_state=source.document.get('force_state'))
    loaded=load(latest,gm,settings)
    assert loaded.electrical_hash('A1_PZT1')==original_hash
    assert loaded.data['force_inputs']['d33_eff_c_per_n']['A1_PZT1']['value']==650e-12
    original=(model.params.c_pz_f,model.params.c_d_f,model.params.k_cd_per_v)
    fitted=loaded._models[(2,0)].params
    assert (fitted.c_pz_f,fitted.c_d_f,fitted.k_cd_per_v)==original
    assert fitted.r_l_ohm==pytest.approx(6e9,rel=.02)
    params=fd.parameters_from_calibration(loaded,gm,'A1_PZT1',settings,partial=True)
    displayed=display_rl.with_fitted_defaults(params,loaded._entries)
    assert displayed.r_l['2:0']['source']=='fitted'
    before=latest.read_bytes();bad=dict(result,fixed_electrical=dict(result['fixed_electrical'],c_pz_f=999e-12))
    with pytest.raises(ValueError,match='changed'):rl.publish(session,{'2:0':bad},{'2:0':source._entries['2:0']})
    assert latest.read_bytes()==before
    tampered=json.loads(latest.read_text());entry=tampered['branches']['1/TEST-1']['routes']['2:0']['current']['record']
    entry['r_l_fit']['r_l_ohm']=1e9;latest.write_text(json.dumps(tampered))
    rejected=load(latest,gm,settings)
    assert rejected._models[(2,0)].params.r_l_ohm==model.params.r_l_ohm


def test_inconsistent_short_lower_bound_selects_the_bound():
    params,short=make_inputs(1e300);_,long=make_inputs(1e9)
    result=rl.fit([a if a.lag_l_us<=2000 else b for a,b in zip(short,long)],params)
    assert result['selection']=='short_lag'
    assert result['r_l_origin']=='fitted lower bound' and result['r_l_ohm']>10e9
    assert 'SHORT_LONG_INCONSISTENT' in result['flags']


def test_obsolete_r_l_result_is_not_a_default_even_with_a_valid_hash():
    from captest import force_evidence
    params,inputs=make_inputs(6e9);result=rl.fit(inputs,params)
    result['format']='captest-v2-r-l-fit-0';result['content_sha256']=force_evidence.digest(result)
    assert rl.validated_default(dict(r_l_fit=result),params) is None
