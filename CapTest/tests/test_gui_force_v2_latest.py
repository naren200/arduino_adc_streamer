"""The force tabs follow the latest V2 parameters, as they follow new V1 measurements."""
import copy
import json

import pytest

from captest import v2_io
from test_force_v2_sources import source_file
from test_gui_force_display import app, window
from test_gui_v2_test import configure_small, wait_for


def latest_document(doc, c_pz_f=100e-12):
    routes = {}
    for key, row in doc['routes'].items():
        row = copy.deepcopy(row)
        row['c_pz_f'] = c_pz_f
        routes[key] = dict(current=dict(availability='usable', record=row), history=[])
    return dict(format=v2_io.LATEST_FORMAT, board_type='TestBoard_7953', board_instance='b1',
                origin='simulated', layout_hash=doc['layout_hash'], voltage_span_v=2.5, mapping=doc['mapping'],
                array_labels=doc['array_labels'], model_revision_family=doc['model_revision'],
                branches={'1/TEST-1': dict(routes=routes)})


@pytest.fixture
def rig(window, tmp_path):
    cal = window.force_panel
    window.settings.array_labels = {'1': 'TEST-1', '2': 'TEST-2'}
    cal.instance_edit.setText('b1')
    user_file, _, _, doc = source_file(tmp_path)
    latest = v2_io.latest_path('b1', True)
    latest.parent.mkdir(parents=True, exist_ok=True)

    def write(c_pz_f=100e-12):
        latest.write_text(json.dumps(latest_document(doc, c_pz_f)))
        return latest

    return window, cal, user_file, write


def c_pz(source):
    values = {m.params.c_pz_f for m in source.route_models('A1_PZT1').values()}
    assert len(values) == 1
    return values.pop()


def test_new_acquisition_replaces_a_loaded_file_but_an_offline_refit_does_not(rig):
    window, cal, user_file, write = rig
    assert cal.load_method_source('V2', user_file)
    loaded = cal.source_for('V2')
    path = write(120e-12)
    cal.v2_latest_published(path, acquired=False)
    assert cal.source_for('V2') is loaded
    cal.v2_latest_published(path, acquired=True)
    current = cal.source_for('V2')
    assert current is not loaded and str(current.source_path) == str(path)
    assert current.source_selection == 'latest measurements'
    assert c_pz(current) == 120e-12
    # Now that the latest file is selected, a refit refreshes it.
    write(130e-12)
    cal.v2_latest_published(path, acquired=False)
    assert c_pz(cal.source_for('V2')) == 130e-12


def test_unchanged_electrical_content_keeps_the_source_after_a_gain_save(rig):
    window, cal, user_file, write = rig
    path = write()
    cal.v2_latest_published(path, acquired=True)
    source = cal.source_for('V2')
    source.set_d33_eff('A1_PZT1', 650e-12, {'status': 'validated'})
    source.save(path)
    cal.v2_latest_published(path, acquired=True)
    assert cal.source_for('V2') is source
    # A rewrite that only changes history does not block a later gain save.
    document = json.loads(path.read_text())
    next(iter(document['branches']['1/TEST-1']['routes'].values()))['history'] = [dict(availability='failed')]
    path.write_text(json.dumps(document))
    source.set_d33_eff('A1_PZT1', 660e-12, {'status': 'validated'})
    source.save(path)
    write(140e-12)
    with pytest.raises(ValueError):
        source.save(path)


def test_unsaved_newer_fit_drops_the_superseded_model_until_a_save_succeeds(rig):
    window, cal, user_file, write = rig
    path = write()
    cal.v2_latest_published(path, acquired=True)
    assert cal.source_for('V2') is not None
    cal.v2_latest_published(path, acquired=True, error='disk full')
    assert cal.source_for('V2') is None
    assert 'superseded' in cal.source_errors['V2'] and 'disk full' in cal.source_errors['V2']
    cal.restore_latest_if_available()
    assert cal.source_for('V2') is None
    write(150e-12)
    cal.v2_latest_published(path, acquired=False)
    assert c_pz(cal.source_for('V2')) == 150e-12


def test_a_result_published_during_a_force_capture_waits_for_it(rig, monkeypatch):
    window, cal, user_file, write = rig
    assert cal.load_method_source('V2', user_file)
    loaded = cal.source_for('V2')
    path = write(120e-12)
    with monkeypatch.context() as busy:
        busy.setattr(window, 'is_force_busy', lambda: True)
        cal.v2_latest_published(path, acquired=True)
        assert cal.source_for('V2') is loaded
    cal.refresh_state()
    assert c_pz(cal.source_for('V2')) == 120e-12


def test_v2_fit_run_selects_the_latest_parameters_in_the_force_tabs(window, app, tmp_path):
    cal = window.force_panel
    cal.instance_edit.setText('b1')
    panel = window.v2_panel
    window.tabs.setCurrentWidget(panel)
    configure_small(panel)
    assert cal.source_for('V2') is None
    assert panel.start()
    assert wait_for(window, lambda: window.worker is None and not panel.is_busy(), steps=12000)
    source = cal.source_for('V2')
    assert source is not None, panel.message_label.text()
    assert str(source.source_path) == str(v2_io.latest_path('b1', True))
    assert source.source_selection == 'latest measurements'
