"""Display uses calibration snapshots, never fits drift or consumes wizard trials."""
import copy
import json
from types import SimpleNamespace

import numpy as np
import pytest

from captest import force_display as fd, force_model as fm, force_evidence as evidence
from captest import sensor_groups
from test_force_session import make_rig, make_controller, GID


@pytest.fixture(scope="module")
def gm():
    return sensor_groups.resolve("TestBoard_7953")


def resolve(gm, rig, ctl=None, **kwargs):
    return fd.parameters_from_calibration(rig[3], gm, GID, rig[2], controller=ctl, **kwargs)


def drift_for(ctl):
    return {"status":"qualified", "correction_kind":"charge_rate",
        "signature":ctl.signature(), "model_basis":ctl.base_model_revision(),
        "routes":{"%d:%d"%r:{"bias_v":0.,"q_rate_c_per_s":(i+1)*1e-12}
                  for i,r in enumerate(ctl.models)}}


def test_no_session_drift_preserves_off_current_and_uses_current_gain(gm,tmp_path):
    rig=make_rig(gm,firmware_version="1.7.0")
    ctl=make_controller(gm,rig,tmp_path,off_leakage_pc_per_s=150,d33_initial=-450e-12)
    assert ctl.leakage_models
    before=evidence.digest(rig[3].data)
    params=resolve(gm,rig,ctl)
    assert params.drift is None and len(params.leakage)==5 and params.d33 == -450e-12
    assert params.gain_status=="initial" and params.correction_status=="none"
    assert evidence.digest(rig[3].data)==before and not ctl.trials
    assert params.scan.routes==tuple(gm.get(GID).refs) and len(ctl.scan.routes)==50


def test_calibration_drift_is_not_borrowed_and_off_state_is_frozen(gm,tmp_path):
    rig=make_rig(gm)
    ctl=make_controller(gm,rig,tmp_path,off_leakage_pc_per_s=150)
    ctl.unloaded_correction=drift_for(ctl)
    params=resolve(gm,rig,ctl)
    assert params.correction_status=="none" and params.drift is None
    assert len(params.leakage)==5
    ctl.unloaded_correction["routes"]["2:0"]["q_rate_c_per_s"]=999
    assert params.drift is None
    restored=fd.DisplayParameters.from_json(params.to_json())
    assert restored.scan==params.scan and restored.d33==params.d33
    assert restored.leakage==params.leakage and restored.drift==params.drift


def test_fitted_gain_is_used_even_when_not_yet_validated(gm,tmp_path):
    rig=make_rig(gm)
    ctl=make_controller(gm,rig,tmp_path)
    ctl.fit=SimpleNamespace(d33_eff=-320e-12)
    ctl._fit_basis=ctl._basis()
    params=resolve(gm,rig,ctl)
    assert params.d33==-320e-12 and params.gain_status=="provisional"
    assert not params.drift and not params.leakage
    ctl._fit_basis="old"
    assert resolve(gm,rig,ctl).d33==ctl.d33_initial
    assert resolve(gm,rig,ctl,current_d33=-450e-12).d33==-450e-12


def test_incremental_path_integrates_only_new_samples_and_keeps_bounded_live_views(gm,tmp_path,monkeypatch):
    rig=make_rig(gm,firmware_version="1.7.0")
    ctl=make_controller(gm,rig,tmp_path,off_leakage_pc_per_s=150)
    ctl.unloaded_correction=drift_for(ctl)
    params=resolve(gm,rig,ctl)
    sizes=[]
    from captest.force_method import V1Backend
    residual=V1Backend.residual
    def observed(self,ref,data,*args,**kwargs):
        sizes.append(len(data['t']))
        return residual(self,ref,data,*args,**kwargs)
    monkeypatch.setattr(V1Backend,'residual',observed)
    run=fd.ForceDisplaySession(params,rig[0],tmp_path,simulated=True)
    run.capture.max_chunks_per_poll=2
    run.start(max_sweeps=3200)
    while run.tick():
        assert len(run.frame.t)<=6001
    run.finish()
    assert max(sizes)<=17  # at most two 8-sweep chunks plus one preceding sample
    assert len(run.frame.t)==sum(result_count-seed["sample_index"] for seed in run.parameters.startup["seeds"].values() for result_count in [3200])
    expected=fd.calculate_frame(run.parameters,run.result.samples)
    np.testing.assert_allclose(run.frame.force,expected.force,atol=1e-12,rtol=1e-12)


def test_saved_tau_off_predictor_is_restored_with_its_drift(gm,tmp_path):
    rig=make_rig(gm)
    ctl=make_controller(gm,rig,tmp_path)
    ctl.leakage_models={r:fm.LeakageModel.from_tau_off(.3,0.,"tau-test") for r in ctl.models}
    ctl.unloaded_correction=drift_for(ctl)
    state={"electrical_manifest_sha256":rig[3].electrical_hash(GID),"route_polarity":ctl.route_polarity_json(),
        "off_leakage_pc_per_s":0,"capture_signature":ctl.signature(),"unloaded_correction":ctl.unloaded_correction,
        "leakage":{"kind":"tau_off","channels":{"%d:%d"%r:{"tau_off_s":.3,"target_v":0.,"revision":"tau-test"}
                                                   for r in ctl.models}}}
    rig[3].update_sensor_params(GID,state)
    params=resolve(gm,rig)
    assert params.drift is None and all(m.tau_off_s==.3 for m in params.leakage.values())


def test_saved_gain_and_leakage_are_restored_but_display_owns_its_scan(gm,tmp_path):
    rig=make_rig(gm)
    ctl=make_controller(gm,rig,tmp_path,off_leakage_pc_per_s=150,d33_initial=-600e-12,scan_lag_us=500)
    ctl.unloaded_correction=drift_for(ctl)
    forces=rig[3]
    forces.set_d33_eff(GID,-330e-12,{"status":"validated"})
    state={"electrical_manifest_sha256":forces.electrical_hash(GID),
        "route_polarity":ctl.route_polarity_json(),"off_leakage_pc_per_s":150,
        "capture_signature":ctl.signature(),"force_status":"calibrated",
        "initial_d33_c_per_n":-600e-12,"unloaded_correction":ctl.unloaded_correction,
        "leakage":ctl._leakage_snapshot()}
    forces.update_sensor_params(GID,state)
    params=resolve(gm,rig)
    assert params.scan.lag_us==1638 and params.d33==-330e-12
    assert params.gain_status=="calibrated" and params.drift is None and len(params.leakage)==5
    state["route_polarity"]["2:2"]=-1
    forces.update_sensor_params(GID,state)
    params=resolve(gm,rig)
    assert not params.drift and len(params.leakage)==5


def test_incomplete_or_stale_drift_is_never_partially_applied(gm,tmp_path):
    rig=make_rig(gm)
    ctl=make_controller(gm,rig,tmp_path,off_leakage_pc_per_s=150)
    ctl.unloaded_correction=drift_for(ctl)
    ctl.unloaded_correction["model_basis"]="old"
    assert resolve(gm,rig,ctl).drift is None
    ctl.unloaded_correction=drift_for(ctl)
    ctl.unloaded_correction["routes"].pop("2:0")
    assert resolve(gm,rig,ctl).drift is None


def test_live_recording_and_portable_replay_reproduce_group_and_channels(gm,tmp_path):
    rig=make_rig(gm,firmware_version="1.7.0")
    ctl=make_controller(gm,rig,tmp_path,off_leakage_pc_per_s=150)
    ctl.unloaded_correction=drift_for(ctl)
    params=resolve(gm,rig,ctl)
    before=evidence.digest(rig[3].data)
    run=fd.ForceDisplaySession(params,rig[0],tmp_path/"recordings",simulated=True)
    run.capture.max_chunks_per_poll=2
    run.start(max_sweeps=3200)
    while run.tick():pass
    result=run.finish()
    assert result.valid and run.saved_path.exists() and result.sweeps==3200
    assert len(result.config.routes)==5 and len(result.config.wire_routes)==5
    seeded={r:{k:v[run.parameters.startup['seeds']['%d:%d'%r]['sample_index']:] for k,v in d.items()} for r,d in result.samples.items()}
    expected=fm.accumulate(params.models,seeded,polarity=params.polarity,leakage=params.leakage,route_polarity=params.route_polarity)
    np.testing.assert_allclose(run.frame.force,expected.force(params.d33),atol=1e-12,rtol=1e-12)
    loaded,frame,body=fd.load_recording(run.saved_path)
    np.testing.assert_allclose(frame.force,run.frame.force,atol=1e-12,rtol=1e-12)
    for ref in params.models:np.testing.assert_allclose(frame.channels[ref][1],run.frame.channels[ref][1],atol=1e-12,rtol=1e-12)
    assert body["parameters"]["correction_status"]=="none"
    assert fd.save_recording(run,run.saved_path)==run.saved_path
    exported=fd.save_recording(run,tmp_path/"export"/"example.v1.force.json")
    assert fd.load_recording(exported)[2]["capture_valid"]
    assert (exported.parent/"example.v1.npz").exists()
    assert evidence.digest(rig[3].data)==before and not ctl.trials
    sample_path=exported.parent/json.loads(exported.read_text())["samples"]["file"]
    with sample_path.open("ab") as handle:handle.write(b"bad")
    with pytest.raises(Exception,match="hash"):
        fd.load_recording(exported)


def test_gap_freezes_force_before_missing_samples_and_reopens_only_intact_prefix(gm,tmp_path):
    rig=make_rig(gm,firmware_version="1.7.0")
    ctl=make_controller(gm,rig,tmp_path)
    params=resolve(gm,rig,ctl)
    rig[1].scan.faults.drop_chunk_seq=1
    run=fd.ForceDisplaySession(params,rig[0],tmp_path,simulated=True)
    run.capture.max_chunks_per_poll=1
    run.start(max_sweeps=64)
    assert run.tick()
    original=run.frame
    assert len(original.t)==0  # fault during the 3 s settle produces no force
    assert not run.tick()
    np.testing.assert_array_equal(run.frame.force,original.force)
    assert not run.finish().valid
    _,frame,body=fd.load_recording(run.saved_path)
    assert not body["capture_valid"] and "GAP" in body["error"]
    np.testing.assert_allclose(frame.force,original.force,atol=1e-12,rtol=1e-12)


def test_missing_raw_off_times_is_an_error_when_saved_current_is_active(gm,tmp_path):
    rig=make_rig(gm)
    ctl=make_controller(gm,rig,tmp_path,off_leakage_pc_per_s=150)
    ctl.unloaded_correction=drift_for(ctl)
    params=resolve(gm,rig,ctl)
    samples={r:{"t":np.arange(3)*.001,"volts":np.full(3,1.2),"tc":np.full(3,1.4e-6)} for r in params.models}
    params.startup=dict(state="completed",mode="display_start",t0=0.,seeds={"%d:%d"%r:dict(sample_index=0,timestamp_s=0.) for r in params.models})
    with pytest.raises(fm.ModelError,match="off time"):
        fd.calculate_frame(params,samples)


def test_hardware_one_sweep_packets_at_50us_preserve_all_force_and_stop_cleanly(gm, tmp_path):
    from captest import capture as cap
    from test_capture_receiver import StreamingClient
    rig = make_rig(gm, firmware_version="1.7.0")
    ctl = make_controller(gm, rig, tmp_path, scan_lag_us=50)
    params = resolve(gm, rig, ctl, sampling_rate_hz=1 / (28.44e-6 + 50e-6))
    class FilteredClient(StreamingClient):
        def capture_require(self):
            return {"route_filter": 1}
        def capture_configure(self, config):
            self.config = config
            return {"record_routes": len(config.wire_routes)}
        def chunk(self, seq, final=False):
            n = 0 if final else 1
            refs = self.config.wire_routes
            conn = np.array([[seq * 124200 + i * 1800 for i in range(len(refs))]], dtype=np.uint32)[:n]
            words = np.array([[(ch << 12) | 2048 for _, ch in refs]], dtype=np.uint16)[:n]
            return cap.encode_chunk(cap.Chunk(1, 2, seq, seq, len(refs),
                cap.FLAG_FINAL | cap.FLAG_STOPPED if final else 0, 0, 600_000_000,
                conn, conn + 840, words, np.full(words.shape, (15 << 12) | 2048, dtype=np.uint16)))
    client = FilteredClient(count=18000)
    run = fd.ForceDisplaySession(params, client, tmp_path, simulated=False)
    run.start()
    try:
        assert client.produced.wait(3)
        assert client.producer_error is None
        while run.capture.assembler.sweeps < client.count:
            assert run.tick(), run.error
        result = run.finish()
    finally:
        if not run.capture.closed:
            run.finish()
    assert result.valid, result.reasons()
    assert result.config.lag_us == 50 and len(result.config.wire_routes) == 5
    assert result.sweeps == client.count
    assert len(run.frame.t) == sum(client.count-seed["sample_index"] for seed in run.parameters.startup["seeds"].values())
    expected = fd.calculate_frame(run.parameters, result.samples)
    np.testing.assert_allclose(run.frame.force, expected.force, atol=1e-12, rtol=1e-12)
    assert not run.capture._receiver.thread.is_alive()
    assert cap.replay_file(result.raw_file, keep_routes=list(params.models)).valid
