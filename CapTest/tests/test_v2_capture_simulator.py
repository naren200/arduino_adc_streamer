"""Known-mass V2 calibration and force recording against independent physics."""
import json
import numpy as np
import pytest
from captest import force_display as fd, sensor_groups, v2_metadata
from captest.v2_force_inputs import V2ForceInputs
from pzt_force_engine.boards.testboard_7953.v2 import sensor_params as sp, ElectricalParams
from pzt_force_engine.boards.testboard_7953.v2.switch_delay import METHODS
from test_force_session import make_rig,make_controller,drive_trial,GID


@pytest.mark.parametrize('shares',[(1.,0.,0.,0.,0.),(.2,)*5])
def test_v2_physical_calibration_and_display_l1(tmp_path,shares,record_property):
    gm=sensor_groups.resolve('TestBoard_7953')
    rig=list(make_rig(gm,noise=0,measure=False,firmware_version='1.12.0',
        c_pzt_pf=100,c_pzt_spread=0,r_bias_tolerance=0,frame_jitter_ns=0,
        v2_capture_k_cd_per_v=.05))
    dev=rig[1];settings=rig[2];refs=gm.get(GID).refs
    # Ground truth is taken from the independent simulated device, not a force inversion.
    rows={}
    for r in refs:
        p=ElectricalParams(dev.c_sensor['%d:%d'%r],dev.c_d(r[0]),dev.r_actual['%d:%d'%r],dev.config.v2_r_l_ohm,.05)
        rows['%d:%d'%r]=sp.build_route_entry(*r,p,r_m_source='simulated truth',c_pz_origin='fit',c_d_origin='fit',status='ACCEPTED',
            t_l_range_s=[0.,.01],t_m_range_s=[.1e-6,10e-6],extra=dict(snapshot_id='truth',analysis_id='truth',session='physics',
            acquired_at_range=['2026-12-01T00:00:00Z','2026-12-01T00:01:00Z'],fitted_at='2026-12-01T00:02:00Z',
            v_fit_range_v=[0.,2.5],delta_mux=dict(value_s=200e-9,uncertainty_s=10e-9,method=METHODS[0])))
    doc=sp.build_v2_params_record(rows,board_instance='b1',origin='simulated',array_labels=settings.array_labels,
        layout_hash=gm.layout_hash,mapping=v2_metadata.context()[1])
    path=tmp_path/'physical_v2.json';path.write_text(json.dumps(doc))
    rig[3]=V2ForceInputs.load(path,gm,settings,board_instance='b1',simulated=True)
    dev.scan.d33_true=600e-12
    dev.scan.weights={r:w for r,w in zip(refs,shares)}
    controller=make_controller(gm,rig,tmp_path,d33_initial=600e-12,masses=(50,100),repeats=1)
    drive_trial(controller,dev)
    drive_trial(controller,dev)
    assert all(t.accepted for t in controller.trials),[t.reasons for t in controller.trials]
    gain=controller.fit_gain().d33_eff
    record_property('recovered_d33_c_per_n',gain)
    assert gain==pytest.approx(600e-12,rel=.05)
    parameters=fd.parameters_from_calibration(rig[3],gm,GID,settings,controller=controller,current_d33=gain)
    parameters.d33=gain;parameters.gain_status='provisional';parameters.gain_source='known simulated masses'
    def force(t):
        return min(max(t-4.,0.)*1.5,.6)-min(max(t-6.,0.)*1.5,.6)
    dev.scan.force=force
    run=fd.ForceDisplaySession(parameters,rig[0],tmp_path,simulated=True)
    run.start(max_sweeps=5200)
    while run.tick():pass
    run.finish()
    assert not run.error and run.result.valid
    truth=np.minimum(np.maximum(run.frame.t-4.,0.)*1.5,.6)-np.minimum(np.maximum(run.frame.t-6.,0.)*1.5,.6)
    errors=np.abs(run.frame.force-truth)
    assert np.all(errors<=np.maximum(.05*np.abs(truth),.02)),float(errors.max())
    record_property('maximum_force_error_n',float(errors.max()))
    observations=[]
    for t in (4.2,4.5,5.5,6.2,6.5,8.):
        expected=force(t);observed=np.interp(t,run.frame.t,run.frame.force)
        observations.append(dict(t=t,expected=expected,observed=float(observed),error_n=float(observed-expected)))
        assert abs(observed-expected)<=max(.05*abs(expected),.02),(t,observed,expected)
    print(dict(shares=shares,d33_c_per_n=gain,observations=observations))
    _,reopened,_=fd.load_recording(run.saved_path)
    np.testing.assert_array_equal(run.frame.force,reopened.force)
    assert dev.scan.force_method=='V2'


def test_v1_default_capture_is_byte_identical_after_method_switch():
    import hashlib
    from captest.sim import SimConfig,SimulatedDevice,SimLink
    from captest.link import VirtualClock
    from captest.client import CapTestClient
    from captest.settings import all_channels
    from captest.force_method import configure_simulated_capture
    device=SimulatedDevice(SimConfig(),clock=VirtualClock())
    client=CapTestClient(SimLink(device))
    assert device.scan.force_method=='V1'
    configure_simulated_capture(client,'V2')
    configure_simulated_capture(client,'V1')
    scan=device.scan
    scan.cfg=dict(routes=all_channels(),gap_ns=200,fcd_ns=25,lag_us=1500)
    scan._prepare()
    rows=[]
    for i in range(128):
        rows.append(scan._sweep());scan.sweep+=1
    # Captured on slice 9, before adding opt-in V2 physics.
    assert hashlib.sha256(np.asarray(rows,dtype='<u4').tobytes()).hexdigest()==(
        'c02ae8e9398f687b63cbaf1af6201672c7d4969907753654708d0d75cd66b8d1')
