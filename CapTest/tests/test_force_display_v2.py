import csv
from types import SimpleNamespace
import numpy as np
from captest import force_display as fd
from captest.capture import ScanConfig
from captest.force_startup import drift_key
from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams,RouteForceModel
from pzt_force_engine.boards.testboard_7953.v2.force import charge_factor,retained_fraction


def fixture():
    refs=[(2,i) for i in range(5)];p=ElectricalParams(105e-12,6.7e-12,1e6,1e9,.65)
    t=np.arange(5000)*.001
    samples={r:dict(t=t+i*1e-7,volts=1.25+.2*np.sin(t*3+i*.2),tc=np.full(len(t),1.5e-6),
        t_l=np.full(len(t),.0009985),t_m=np.full(len(t),1.5e-6),valid=np.ones(len(t),bool)) for i,r in enumerate(refs)}
    seeds={'%d:%d'%r:dict(sample_index=3000,timestamp_s=float(samples[r]['t'][3000])) for r in refs}
    parameters=fd.V2DisplayParameters('A1_PZT1',{r:RouteForceModel(r,p,(.1,2.2)) for r in refs},
        dict(zip(refs,('B','L','C','R','T'))),{r:-1 if r==(2,2) else 1 for r in refs},1,
        ScanConfig(tuple(refs)),600e-12,'initial','initial',None,{},'none',[],
        dict(span_volts=2.5,array_labels={'1':'v12d 7/28/26','2':None},origin='simulated',layout_hash='test',board_instance='sim'),
        startup=dict(mode='display_start',state='completed',t0=float(samples[refs[-1]]['t'][3000]),seeds=seeds),
        baselines={r:1.25+.05*2.5/4096 for r in refs})
    backend=parameters.backend()
    parameters.drift=dict(format='captest-startup-drift-1',mode='drift_fit',status='fitted',correction_enabled=True,
        drift_key=drift_key(backend,parameters.d33,parameters.gain_source),
        routes={'%d:%d'%r:dict(q_rate_c_per_s=1e-13,baseline_v=1.25) for r in refs})
    return parameters,samples


def test_dual_sums_chunking_seeds_and_per_visit_v2_rebasing_are_exact():
    parameters,samples=fixture()
    whole=fd.calculate_frame(parameters,samples)
    chunked=fd.ForceAccumulator(parameters)
    for ix in np.array_split(np.arange(5000),73):
        chunked.append({r:{k:v[ix] for k,v in d.items()} for r,d in samples.items()})
    frame=chunked.frame(full=True)
    for field in ('force','param_force','drift_force'):
        np.testing.assert_array_equal(getattr(frame,field),getattr(whole,field))
    np.testing.assert_array_equal(frame.force,frame.param_force-frame.drift_force)
    np.testing.assert_array_equal(frame.for_correction(False).force,frame.param_force)
    for ref,(t,force) in frame.channels.items():
        assert force[0]==0 and t[0]==parameters.startup['seeds']['%d:%d'%ref]['timestamp_s']
        d=samples[ref];p=parameters.models[ref].params;start=3000
        c=charge_factor(p,d['t_l'][start+1:],d['t_m'][start+1:],d['volts'][start:-1])
        a=retained_fraction(p,d['t_l'][start+1:],d['t_m'][start+1:],d['volts'][start:-1])
        terms=1e-13*np.diff(d['t'])[start:] - parameters.route_polarity[ref]*c*(1-a)*(parameters.baselines[ref]-1.25)
        expected=np.r_[0.,np.cumsum(terms)]/parameters.d33
        np.testing.assert_array_equal(frame.drift_channels[ref][1],expected)
        assert np.std(np.diff(expected))>1e-10  # rebasing is not a straight line


def test_v2_recording_reopens_exactly_and_csv_starts_each_route_at_its_seed(tmp_path):
    parameters,samples=fixture();frame=fd.calculate_frame(parameters,samples)
    session=SimpleNamespace(parameters=parameters,frame=frame,error='',saved_path=None,backend=parameters.backend(),
        startup=SimpleNamespace(samples=samples),drift_fit_age_s=12.,
        result=SimpleNamespace(raw_file='',samples=samples,valid=True,reasons=lambda:[],sweeps=5000,
                               duration_s=5.,config=parameters.scan))
    path=fd.save_recording(session,tmp_path/'v2.force.json')
    restored,replayed,body=fd.load_recording(path)
    np.testing.assert_array_equal(replayed.force,frame.force)
    np.testing.assert_array_equal(replayed.drift_force,frame.drift_force)
    assert restored.startup['seeds']==parameters.startup['seeds']
    assert body['drift_fit_age_s']==12 and body['method']=='V2'
    with (tmp_path/'v2.csv').open(encoding='utf-8-sig') as stream:
        stream.readline();rows=list(csv.DictReader(stream))
    for ref,position in parameters.positions.items():
        seed=parameters.startup['seeds']['%d:%d'%ref]['timestamp_s']
        row=next(r for r in rows if float(r['device_time_s'])==seed)
        assert float(row[position+'_force_n'])==float(row[position+'_drift_n'])==0.
        times,values=frame.param_channels[ref]
        ix=np.searchsorted(times,[float(r['device_time_s']) for r in rows],side='right')-1
        reconstructed=np.array([float(r[position+'_force_n'])+float(r[position+'_drift_n']) for r in rows])
        np.testing.assert_allclose(reconstructed,np.where(ix>=0,values[np.maximum(ix,0)],0.),atol=1e-14)


def test_v2_real_capture_startup_and_reopen(tmp_path):
    from test_capture import make,full_config
    client,_,_=make(version='1.12.0',noise=.5)
    parameters,_=fixture();parameters.scan=ScanConfig(tuple(parameters.models),lag_us=1500)
    run=fd.ForceDisplaySession(parameters,client,tmp_path,simulated=True)
    run.start(max_sweeps=3200)
    while run.tick():pass
    assert run.finish().valid
    assert 3<=run.parameters.startup['t0']<3.01
    assert not run.parameters.startup['checks']
    assert run.parameters.timing['timing_equivalence']=='assumed'
    assert run.frame.t[0]<=run.parameters.startup['t0']
    _,replayed,_=fd.load_recording(run.saved_path)
    np.testing.assert_array_equal(replayed.force,run.frame.force)


def test_optional_drift_capture_reports_without_qualification(tmp_path):
    from test_force_session import make_rig,make_controller,GID
    from captest import sensor_groups
    from captest.force_startup import StartupSettings
    groups=sensor_groups.resolve('TestBoard_7953');rig=make_rig(groups,firmware_version='1.12.0')
    ctl=make_controller(groups,rig,tmp_path)
    parameters=fd.parameters_from_calibration(rig[3],groups,GID,rig[2],controller=ctl)
    run=fd.ForceDisplaySession(parameters,rig[0],tmp_path/'drift',simulated=True,mode='drift_fit',
        startup_settings=StartupSettings(fit_duration_s=10))
    run.start()
    while run.tick():pass
    run.finish()
    assert run.parameters.startup['status']=='fitted' and run.parameters.startup['report_only']
    assert run.parameters.startup['fit_duration_s']==10 and not len(run.frame.force)
    assert 'completed_wall_time_s' in run.parameters.startup
