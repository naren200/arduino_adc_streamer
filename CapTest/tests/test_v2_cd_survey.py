import copy
import json
from pathlib import Path
import pytest
from captest import v2_cd_survey as survey,v2_test as vt
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.sim import SimConfig,SimulatedDevice
from captest.simbase import SimLink
from captest.settings import routed_channels


@pytest.fixture(scope='module')
def surveyed(tmp_path_factory):
    root=tmp_path_factory.mktemp('cd-survey')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('CAPTEST_RESULTS_DIR',str(root))
        patch.setenv('CAPTEST_SETTINGS_DIR',str(root/'settings'))
        clock=VirtualClock();device=SimulatedDevice(SimConfig(),clock=clock)
        client=CapTestClient(SimLink(device))
        setup=vt.V2TestSetup(routes=[(1,c) for c in routed_channels(1)],repeats=1,pilot=False,rest_s=.5,
            conditions=[vt.Condition(20_000_000,lag,0,'production') for lag in (0,2,10,50)])
        session=vt.V2Session('TestBoard_7953',2.5,setup,array_labels={'1':'v12d 7/28/26','2':'TEST-2'},
            board_instance='survey-board',origin='simulated')
        vt.run_session(client,session,clock=clock,
            bias_lookup=lambda a,c:(device.r_actual['%d:%d'%(a,c)],'simulated R_m'),restore_spi_hz=20_000_000)
        before=(copy.deepcopy(session.analyses),list(session.snapshots))
        record=survey.build_survey(session,1)
        assert session.analyses==before[0] and list(session.snapshots)==before[1]
        yield session,record,root


def test_survey_fits_every_route_and_records_errors_settings_and_provenance(surveyed):
    session,record,root=surveyed
    assert record['adc']==1 and record['connector']==1 and record['array_label']=='v12d 7/28/26'
    assert record['origin']=='simulated' and record['coverage_complete']
    assert set(record['per_route'])=={'1:%d'%c for c in routed_channels(1)}
    for row in record['per_route'].values():
        assert row['c_d_f']>0 and row['c_d_se_f']>=0 and row['k_se_per_v']>=0
        assert row['rms_lsb']>=0 and row['records'] and row['acquired_at_range']
    assert record['shared']['c_d_se_f']>=0 and record['shared']['k_se_per_v']>=0
    assert record['verdict'] in ('SHARED_CONSISTENT','INDIVIDUAL_FIT_REJECTED','SHARED_REJECTED')
    assert record['firmware']['version']=='1.12.0' and record['spi_hz'] and record['timing']
    assert record['date']==record['acquired_at_range'][1][:10]
    assert record['phase']=='A' and record['c_d_source']=='route'
    assert record['settings']['baseline_estimator']['revision']=='clipped-mean-1'
    # The shared comparison never promotes ADC-wide parameter snapshots.
    assert not session.shared_cd


def test_survey_file_appends_preserves_arrays_and_filters_per_adc(surveyed,tmp_path):
    session,record,root=surveyed
    path=tmp_path/'surveys.json'
    survey.append_survey(record,path)
    assert survey.load_surveys(path,1)==[record] and not survey.load_surveys(path,2)
    survey.append_survey(record,path)
    assert len(survey.load_surveys(path))==1
    other=copy.deepcopy(record);other.update(id='another-array-day',date='2026-12-08',array_label='another array')
    other['array_labels']['1']='another array'
    survey.append_survey(other,path)
    data=json.loads(path.read_text())
    assert data['format']=='captest-7953-v2-cd-survey-1' and len(data['surveys'])==2
    assert data['surveys'][0]==record and survey.load_surveys(path)[1]==other
    assert survey.default_path('survey-board').name=='v2_cd_survey_survey-board.json'


def test_missing_routes_are_reported_and_cancel_does_not_append(surveyed,tmp_path):
    session,_,root=surveyed
    partial=copy.copy(session)
    partial.transients=[t for t in session.transients if t.route==(1,0)]
    record=survey.build_survey(partial,1)
    assert record['verdict']=='INCOMPLETE_COVERAGE' and not record['coverage_complete']
    assert record['per_route']['1:1']['status']==['NO_DATA']
    assert record['per_route']['1:1']['c_d_f'] is None
    with pytest.raises(vt.V2TestError,match='cancelled'):
        survey.build_survey(session,1,should_stop=lambda:True)
    assert not (tmp_path/'surveys.json').exists()


def test_wrong_format_is_refused_without_touching_file(tmp_path):
    path=tmp_path/'surveys.json';path.write_text(json.dumps(dict(format='captest-7953-v2-cd-survey-0')))
    before=path.read_bytes()
    with pytest.raises(ValueError,match='Obsolete'):survey.load_surveys(path)
    assert path.read_bytes()==before
