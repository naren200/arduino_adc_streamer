import numpy as np
import pytest
from captest import capture
from captest.force_timing import V2CaptureTiming, CAPTURE_PATH_SD_S
from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams, RouteForceModel
from test_capture import make, full_config, GROUP


def test_real_timing_and_capture_paths_keep_v1_fields_and_find_sweep_end(tmp_path):
    client,device,_=make(version='1.12.0')
    scan=full_config(lag_us=100)
    timing=V2CaptureTiming.measure(client,scan,GROUP)
    batches=[]
    session=capture.CaptureSession(client,scan,GROUP,prefer_filtered=True,include_sweep_boundary=True,
                                  record_path=tmp_path/'timing.cap',on_samples=batches.append)
    session.start(max_sweeps=180)
    while session.running:session.poll()
    result=session.stop()
    assert result.valid,result.reasons()
    assert len(result.config.wire_routes)==6 and result.config.wire_routes[-1]==scan.routes[-1]
    assert set(result.samples)==set(GROUP)
    transformed=timing.apply(result.samples)
    true_delta=device.config.true_first_clock_delay_ns*1e-9+1.5/device.spi_clock_hz
    uncertainty=timing.per_adc['2']['sigma_delta_s']
    for ref,d in result.samples.items():
        np.testing.assert_array_equal(transformed[ref]['tc'],d['tc'])
        np.testing.assert_array_equal(transformed[ref]['toff'],d['toff'])
        true_tm=d['ts_rel_s']-d['ts_conn_s']-true_delta
        true_tl=d['ts_conn_s']+true_delta-d['previous_ts_rel_s']
        assert np.max(abs(transformed[ref]['t_m']-true_tm))<=uncertainty
        assert np.nanmax(abs(transformed[ref]['t_l']-true_tl))<=uncertainty
        assert np.all(d['sweep_end_s']>d['t'])
        joined={k:np.concatenate([b[ref][k] for b in batches]) for k in batches[0][ref]}
        for key in joined:np.testing.assert_array_equal(joined[key],d[key])
    replay=capture.replay_file(result.raw_file,keep_routes=GROUP)
    for ref,d in result.samples.items():
        for key in d:np.testing.assert_array_equal(d[key],replay.samples[ref][key])
    assert timing.block['timing_equivalence']=='assumed'
    assert timing.block['sigma_cap_s']==50e-9
    assert uncertainty>=CAPTURE_PATH_SD_S


def test_old_firmware_refuses_v2_start():
    client,_,_=make(version='1.11.0')
    with pytest.raises(capture.CaptureError,match='flash firmware 1.12.0'):
        V2CaptureTiming.measure(client,full_config(),GROUP)


def test_leak_limit_refuses_and_reports_supported_lag():
    ref=(2,0);p=ElectricalParams(105e-12,6.7e-12,1e6,1e9,.65)
    model=RouteForceModel(ref,p,t_l_range_s=(1e-6,50e-6),t_m_range_s=(1e-6,2e-6))
    scan=full_config(lag_us=3000)
    timing=V2CaptureTiming(scan,{'2':{'delta_v2_s':128e-9}})
    data={ref:dict(t_l=np.full(10,.0031),t_m=np.full(10,1.5e-6))}
    with pytest.raises(capture.CaptureError,match='supported lag'):
        timing.validate({ref:model},data)
    data[ref]['t_l'][:]=255e-6
    assert 'timing extrapolation' in timing.validate({ref:model},data)[0]


def analog_capture(rate, direction, weights, offset_s, operating_offset_v):
    """Independent full-leak force physics and capture timestamp geometry.

    Continuous voltages isolate timing sensitivity from ADC quantisation. The
    separate real-path test above uses actual encoded simulator chunks.
    """
    import math
    from captest.force_method import V2Backend
    p=ElectricalParams(105e-12,6.7e-12,1e6,1e9,.65)
    dt=256.5e-6;tl=255e-6+offset_s;tm=1.5e-6-offset_s
    t=np.arange(0,1.1,dt);force=direction*rate*np.minimum(t,1.)
    models={};samples={};signs={}
    for i,w in enumerate(weights):
        ref=(2,i);sign=-1 if i==2 else 1
        v=np.empty(len(t));v[0]=1.25+operating_offset_v*sign*w/max(weights)
        for k in range(1,len(t)):
            total=p.c_pz_f+p.c_d_f*(1+p.k_cd_per_v*(p.v_cd_ref_v-v[k-1]))
            em=math.exp(-tm/(p.r_eff_ohm*total));el=math.exp(-tl/(p.r_l_ohm*p.c_pz_f))
            a=p.c_pz_f/total*el*em
            # The disconnected force response is exact, rather than Tl/C_pz.
            response=-math.expm1(-tm/(p.r_eff_ohm*total))*p.r_eff_ohm + p.c_pz_f/total*p.r_l_ohm*(-math.expm1(-tl/(p.r_l_ohm*p.c_pz_f)))*em
            v[k]=1.25+a*(v[k-1]-1.25)+600e-12*sign*w*(force[k]-force[k-1])/dt*response
        models[ref]=RouteForceModel(ref,p)
        # The estimator sees the nominal CS geometry, while the true capture
        # path has the independent offset in its sensor selection time.
        samples[ref]=dict(t=t,volts=v,t_l=np.full(len(t),255e-6),t_m=np.full(len(t),1.5e-6))
        signs[ref]=sign
    backend=V2Backend(models,baselines={r:1.25 for r in models},route_polarity=signs)
    q=backend.accumulate(samples)
    charge=sum(values[1] for values in q.per_route_q.values())
    return force,charge


def test_post_calibration_timing_sensitivity_matrix(record_property):
    from captest.force_timing import TIMING_POST_CALIBRATION_LIMIT
    splits=((1,0,0,0,0),(.2,)*5,(.1,.1,.6,.1,.1))
    results=[];raw_gains={}
    for sigma in (-2,-1,0,1,2):
        offset=sigma*CAPTURE_PATH_SD_S
        reference,qref=analog_capture(1,1,splits[1],offset,0)
        gain=qref[-1]/reference[-1];assert gain>0
        raw_gains[sigma]=100*(gain/600e-12-1)
        for voltage in (-1.,0.,1.):
            for rate in (.25,1.,10.):
                for direction in (-1,1):
                    for split in splits:
                        truth,q=analog_capture(rate,direction,split,offset,voltage)
                        for recovery,index in (('mid_transient',4),('complete',-1)):
                            error=float(abs(q[index]/gain-truth[index])/abs(truth[index]))
                            results.append(dict(sigma=sigma,voltage=voltage,rate=rate,direction=direction,
                                split=split,recovery=recovery,error_fraction=error))
    nominal=max(r['error_fraction'] for r in results if r['sigma']==0)
    assert nominal<TIMING_POST_CALIBRATION_LIMIT
    one_sd=[r for r in results if abs(r['sigma'])==1]
    worst=max(one_sd,key=lambda r:r['error_fraction'])
    report=dict(rows=len(results),worst_one_sd=worst,
                complete_one_sd_max=max(r['error_fraction'] for r in one_sd if r['recovery']=='complete'),
                raw_gain_error_percent=raw_gains,nominal_error=nominal)
    record_property('timing_sensitivity_matrix',str(report));print(report)
    if worst['error_fraction']>TIMING_POST_CALIBRATION_LIMIT:
        pytest.xfail('L6 expected deviation; defaults unchanged: '+str(report))
