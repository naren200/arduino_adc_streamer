import copy
import json
import numpy as np
import pytest
from captest import v2_io, v2_test as vt, v2_metadata
from pzt_force_engine.boards.testboard_7953.v2 import sensor_params as sp
from pzt_force_engine.boards.testboard_7953.v2.forward import ModelError
from test_v2_io import ran, isolated_files


def document(ran,tmp_path):
    path=tmp_path/'parameters.json'
    v2_io.save_parameters(path,[ran[0].latest_snapshot((2,5))])
    return json.loads(path.read_text())


def test_every_file_and_route_metadata_field_is_required(ran,tmp_path):
    record=document(ran,tmp_path)
    for key in sp.FILE_METADATA:
        bad=copy.deepcopy(record);bad.pop(key)
        with pytest.raises(ModelError):sp.parse_v2_params(bad)
    for key in sp.ROUTE_METADATA:
        bad=copy.deepcopy(record);bad['routes']['2:5'].pop(key)
        with pytest.raises(ModelError):sp.parse_v2_params(bad)


def test_refit_keeps_acquisition_range_and_labels(ran):
    session=ran[0];before=copy.deepcopy(session.latest_snapshot((2,5)).metadata)
    loaded=v2_io.load_session(session.folder)
    _,snap=loaded.analyse_route((2,5),vt.fit_config_for(loaded,(2,5)),kind='refit')
    assert snap.metadata['acquired_at_range']==before['acquired_at_range']
    assert snap.metadata['array_labels']==before['array_labels']
    assert snap.metadata['fitted_at']>=before['fitted_at']
    assert snap.metadata['analysis_id']!=before['analysis_id']


def test_latest_failures_replace_success_and_bound_history(ran):
    session=ran[0];path=v2_io.save_latest(session,session.layout_hash)
    key='1/'+session.array_labels['1']
    holder=json.loads(path.read_text())['branches'][key]['routes']['2:5']
    assert holder['current']['availability']=='usable',holder
    for i in range(25):
        session.analyses.append(dict(id='failed-%d'%i,route=[2,5],snapshot_id=None,
            created=v2_metadata.utc(),fit=dict(status=['NO_DATA'])))
        v2_io.save_latest(session,session.layout_hash)
    holder=json.loads(path.read_text())['branches'][key]['routes']['2:5']
    assert holder['current']['availability']=='failed' and 'record' not in holder['current']
    assert len(holder['history'])==20
    assert 'c_pz_f' not in json.dumps(holder['current'])
    history=copy.deepcopy(holder['history'])
    v2_io.save_latest(session,session.layout_hash)
    assert json.loads(path.read_text())['branches'][key]['routes']['2:5']['history']==history


def test_incompatible_latest_is_archived_and_origins_have_separate_paths(ran):
    session=ran[0];path=v2_io.save_latest(session,session.layout_hash)
    before=path.read_bytes();session.vref=2.6
    v2_io.save_latest(session,session.layout_hash)
    archived=list(path.parent.glob(path.stem+'_*_archived.json'))
    assert len(archived)==1 and archived[0].read_bytes()==before
    assert 'Archived' in session.latest_notice
    assert v2_io.latest_path(session.board_instance,False)!=v2_io.latest_path(session.board_instance,True)
    assert v2_io.latest_path('bench',True).name=='v2_params_bench_latest_sim.json'


def test_old_analysis_is_obsolete_and_preserved(ran,tmp_path):
    from captest.result_files import obsolete_reason
    record=document(ran,tmp_path);record['analysis_revision']='earlier'
    path=tmp_path/'obsolete.json';path.write_text(json.dumps(record));before=path.read_bytes()
    with pytest.raises(ModelError,match='Obsolete'):sp.load_v2_params(path)
    assert obsolete_reason(path).startswith('Obsolete') and path.read_bytes()==before
    with pytest.raises(ModelError,match='Obsolete'):sp.save_v2_params(path,document(ran,tmp_path))
    assert path.read_bytes()==before


def test_v2_fit_clipped_baseline_and_spiky_settling():
    lsb=2.5/4096;rng=np.random.default_rng(18)
    values=np.round(2001.3+rng.normal(0,.5,10000));values[:100]+=20
    base=vt._baseline(values*lsb,np.arange(len(values))*.001,lsb,vt.SettlingCriteria(),rng,'test')
    assert abs(base.median_v/lsb-2001.3)<.05
    assert base.dropped_count==100 and base.estimator=='clipped-mean-1'
    values=np.full(128,2001.);values[:2]+=20
    settled,_=vt._settling(values*lsb,np.arange(128)*.001,np.ones(128,bool),lsb,vt.SettlingCriteria(),rng)
    assert settled.status=='NOT_SETTLED' and settled.reason=='spikes' and settled.dropped_1==2
