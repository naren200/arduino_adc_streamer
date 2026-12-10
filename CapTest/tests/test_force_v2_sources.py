import copy
import json
import pytest
from captest import sensor_groups, v2_metadata, force_display as fd
from captest.settings import Settings
from captest.v2_force_inputs import V2ForceInputs
from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams, sensor_params as sp
from pzt_force_engine.boards.testboard_7953.v2.switch_delay import METHODS


def source_file(tmp_path, *, failed=None):
    gm=sensor_groups.resolve('TestBoard_7953')
    settings=Settings(array_labels={'1':'TEST-1','2':'TEST-2'})
    routes={}
    for r in gm.get('A1_PZT1').refs:
        routes['%d:%d'%r]=sp.build_route_entry(*r,ElectricalParams(100e-12,15e-12,470e3,1e10,.1),
            r_m_source='board',c_pz_origin='fit',c_d_origin='fit',status='ACCEPTED',extra=dict(snapshot_id='s',analysis_id='a',session='run',
            acquired_at_range=['2026-12-01T00:00:00Z','2026-12-01T00:01:00Z'],
            fitted_at='2026-12-01T00:02:00Z',v_fit_range_v=[.1,2.4],
            delta_mux=dict(value_s=200e-9,uncertainty_s=10e-9,method=METHODS[0])))
    if failed:routes[failed]['status']='FAILED'
    document=sp.build_v2_params_record(routes,board_instance='b1',array_labels=settings.array_labels,
        origin='simulated',layout_hash=gm.layout_hash,mapping=v2_metadata.context()[1])
    path=tmp_path/'v2_params.json';path.write_text(json.dumps(document))
    return path,gm,settings,document


def load(path,gm,settings,**kw):
    return V2ForceInputs.load(path,gm,settings,board_instance='b1',simulated=True,**kw)


def test_v2_sources_use_physical_models_and_method_local_gain(tmp_path):
    path,gm,settings,doc=source_file(tmp_path)
    source=load(path,gm,settings)
    assert not source.quality_issues('A1_PZT1')
    params=fd.parameters_from_calibration(source,gm,'A1_PZT1',settings)
    assert params.method=='V2' and not params.leakage and params.drift is None
    assert all(m.params.c_pz_f==100e-12 for m in params.models.values())
    basis=source.package_fingerprint('A1_PZT1')
    source.set_d33_eff('A1_PZT1',650e-12,{'status':'validated'})
    source.save(path)
    restored=load(path,gm,settings)
    assert restored.package_fingerprint('A1_PZT1')==basis
    assert restored.data['force_inputs']['d33_eff_c_per_n']['A1_PZT1']['value']==650e-12
    assert json.loads(path.read_text())['routes']==doc['routes']


def test_v2_gain_branches_survive_label_swaps_and_ignore_other_connector(tmp_path):
    path,gm,settings,doc=source_file(tmp_path)
    source=load(path,gm,settings)
    source.set_d33_eff('A1_PZT1',650e-12,{'status':'validated'})
    source.save(path)
    original=source.package_fingerprint('A1_PZT1')
    source.activate_labels({'1':'different / 26','2':'TEST-2'})
    assert source.quality_issues('A1_PZT1')
    assert 'A1_PZT1' not in source.data['force_inputs']['d33_eff_c_per_n']
    source.activate_labels({'1':'TEST-1','2':'other connector'})
    assert source.package_fingerprint('A1_PZT1')==original
    assert not source.quality_issues('A1_PZT1')
    entry=source.data['force_inputs']['d33_eff_c_per_n']['A1_PZT1']
    assert entry['value']==650e-12 and entry['status']=='validated'
    settings.array_labels=dict(source.data['array_labels'])
    assert fd.parameters_from_calibration(source,gm,'A1_PZT1',settings).method=='V2'
    assert json.loads(path.read_text())['routes']==doc['routes']


def test_all_five_accepted_and_compatible_identity_required(tmp_path):
    path,gm,settings,doc=source_file(tmp_path,failed='2:2')
    source=load(path,gm,settings)
    assert any('2:2' in r for r in source.quality_issues('A1_PZT1'))
    with pytest.raises(ValueError):source.route_models('A1_PZT1')
    for field,value in [('origin','hardware'),('layout_hash','other'),('voltage_span_v',3.3)]:
        bad=copy.deepcopy(doc);bad[field]=value;path.write_text(json.dumps(bad))
        with pytest.raises(ValueError,match=field):load(path,gm,settings)
    path.write_text(json.dumps(doc));settings.array_labels['1']='other'
    source=load(path,gm,settings)
    assert any('fitted on array' in r for r in source.quality_issues('A1_PZT1'))


def test_latest_failure_invalidates_old_success_without_numbers(tmp_path):
    from captest.v2_io import LATEST_FORMAT
    path,gm,settings,doc=source_file(tmp_path)
    latest=dict(format=LATEST_FORMAT,board_type='TestBoard_7953',board_instance='b1',origin='simulated',layout_hash=gm.layout_hash,
        voltage_span_v=2.5,mapping=doc['mapping'],array_labels=doc['array_labels'],
        model_revision_family=doc['model_revision'],branches={'1/TEST-1':dict(routes={})})
    latest['branches']['1/TEST-1']['routes']={key:dict(current=dict(availability='usable',record=row))
                                           for key,row in doc['routes'].items()}
    latest['branches']['1/TEST-1']['routes']['2:2']['current']=dict(availability='failed',reason='fit failed')
    path.write_text(json.dumps(latest))
    source=load(path,gm,settings)
    assert '2:2: fit failed' in source.quality_issues('A1_PZT1')
    for holder in latest['branches']['1/TEST-1']['routes'].values():
        holder['current']=dict(availability='failed',reason='no fit')
    path.write_text(json.dumps(latest))
    assert len(load(path,gm,settings).quality_issues('A1_PZT1'))==5


def test_v2_controller_qualifies_new_run_and_listener_timeout_starts_at_t0(tmp_path):
    from test_force_session import make_rig,make_controller,advance_to
    path,gm,settings,document=source_file(tmp_path)
    rig=list(make_rig(gm,noise=0,measure=False,firmware_version='1.12.0'))
    rig[3]=load(path,gm,settings)
    controller=make_controller(gm,rig,tmp_path)
    controller.start_trial()
    advance_to(controller,33)
    assert controller.startup.record['qualified']
    assert controller.startup.record['t0']>=30
    assert controller.timing.block['timing_equivalence']=='assumed'
    assert len(controller.session.config.wire_routes)==6
    assert controller.live_view().t[0]<=controller.startup.record['t0']
    assert controller.live_view().force_n[0]==0
    controller.cancel_trial()
    # Each V2 trial fits afresh; it never verifies the previous trial's correction.
    controller.start_trial()
    assert not controller._checking_frozen_drift and controller.unloaded_correction is None
    controller.cancel_trial()
    controller.start_trial(polarity_test=True)
    advance_to(controller,2.)
    assert controller._polarity_progress['phase']=='quiet' and not controller._run_baselines
    advance_to(controller,3.5)
    assert controller._run_baselines and controller.startup.record['t0']>=3
    assert controller.session is not None
    advance_to(controller,24)
    assert controller.session is None
    assert 23<=controller.last_polarity_result.duration_s<24
    assert controller._evidence['startup']['mode']=='polarity'


def test_v2_trial_replay_uses_its_own_baselines_and_correction(tmp_path):
    from test_force_session import make_rig,make_controller,drive_trial,advance_to
    from captest.force_evidence import replay_trial
    path,gm,settings,document=source_file(tmp_path)
    rig=list(make_rig(gm,noise=0,measure=False,firmware_version='1.12.0'))
    rig[3]=load(path,gm,settings)
    controller=make_controller(gm,rig,tmp_path)
    drive_trial(controller,rig[1])
    old=controller.trials[0]
    before=old.to_json()
    from pathlib import Path
    evidence=Path(old.sidecar).read_bytes()
    body,result,replayed,models=replay_trial(old.sidecar)
    assert body['method']=='V2' and body['analyses'][-1]['baselines']
    assert replayed.to_json()['events']==before['events']
    rig[1].scan.force=lambda t:0.
    controller.start_trial()
    advance_to(controller,33)
    assert controller.startup.record['qualified']
    assert controller.trials[0].to_json()==before
    assert Path(old.sidecar).read_bytes()==evidence
    controller.cancel_trial()
