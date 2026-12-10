import copy
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from captest import force_display as fd, saved_drift, force_evidence as evidence, force_display_timing as timing
from captest.force_startup import StartupSettings


@pytest.fixture(params=['V1', 'V2'])
def fit(tmp_path, request):
    if request.param == 'V1':
        from test_force_session import make_rig, GID
        from captest import sensor_groups
        groups = sensor_groups.resolve('TestBoard_7953');rig = make_rig(groups, firmware_version='1.12.0')
        params = fd.parameters_from_calibration(rig[3], groups, GID, rig[2])
        client = rig[0]
    else:
        from test_force_display_v2 import fixture
        from test_capture import make
        params, _ = fixture();params.drift = None
        params.scan = timing.scan_for_rate(tuple(params.models), 600.)
        client, _, _ = make(version='1.12.0')
    run = fd.ForceDisplaySession(params, client, tmp_path / 'fits', simulated=True, mode='drift_fit',
        startup_settings=StartupSettings(fit_duration_s=10))
    run.start()
    while run.tick():pass
    assert run.finish().valid and not run.error
    return params, run.saved_path, client


def test_valid_saved_fit_is_rediscovered_without_changing_source(fit):
    params, path, _ = fit;before = path.read_bytes()
    for _ in range(2):
        archive = saved_drift.SavedDriftFits(path.parent)
        record = archive.get(params.backend(), params.d33, params.gain_source)
        assert record and record['source']['kind'] == 'saved'
        assert record['source']['file'] == str(path.resolve())
        assert record['source']['recording_id'] == evidence.digest(evidence.read_json(path))
        assert record['completed_wall_time_s'] > 0
        assert not archive.errors
    assert path.read_bytes() == before


@pytest.mark.parametrize('change', ['rate', 'gate', 'polarity', 'label', 'gain', 'gain_source', 'electrical'])
def test_changed_context_cannot_reuse_a_saved_fit(fit, change):
    params, path, _ = fit;p = copy.deepcopy(params)
    if change == 'rate':p.scan = replace(p.scan, lag_us=p.scan.lag_us + 1)
    elif change == 'gate':p.gate_threshold = 1
    elif change == 'polarity':p.polarity *= -1
    elif change == 'label':p.provenance['array_labels']['1'] = 'ANOTHER-ARRAY'
    elif change == 'gain':p.d33 *= 1.01
    elif change == 'gain_source':p.gain_source = 'another calibration'
    else:
        ref = next(iter(p.models));m = p.models[ref]
        p.models[ref] = (replace(m, c_total=m.c_total * 1.01) if p.method == 'V1'
            else replace(m, params=replace(m.params, c_pz_f=m.params.c_pz_f * 1.01)))
    assert saved_drift.SavedDriftFits(path.parent).get(p.backend(), p.d33, p.gain_source) is None


@pytest.mark.parametrize('fault', ['failed', 'cancelled', 'disabled', 'identity', 'corrupt', 'obsolete'])
def test_invalid_saved_fit_is_reported_and_never_attached(fit, fault):
    params, path, _ = fit
    body = evidence.read_json(path)
    if fault == 'failed':body['capture_valid'] = False
    elif fault == 'cancelled':body['display_start']['state'] = 'cancelled'
    elif fault == 'disabled':body['display_start']['correction_enabled'] = False
    elif fault == 'identity':body['display_start']['drift_key'] = 'wrong'
    elif fault == 'obsolete':body['format'] = 'captest-force-display-2'
    if fault in ('corrupt', 'obsolete'):
        path.write_text(json.dumps(body))
    else:evidence.write_json(path, body)
    before = path.read_bytes()
    archive = saved_drift.SavedDriftFits(path.parent)
    assert archive.get(params.backend(), params.d33, params.gain_source) is None
    assert archive.errors
    assert path.read_bytes() == before


def test_new_run_records_saved_fit_identity_age_and_exact_replay(fit, tmp_path):
    params, path, client = fit
    record = saved_drift.SavedDriftFits(path.parent).get(params.backend(), params.d33, params.gain_source)
    run = fd.ForceDisplaySession(params, client, tmp_path / 'display', simulated=True, drift_fit=record)
    run.start(max_sweeps=2500)
    while run.tick():pass
    assert run.finish().valid and not run.error
    restored, frame, body = fd.load_recording(run.saved_path)
    assert body['drift_fit_source'] == record['source']
    assert body['drift_fit_age_s'] >= 0
    assert restored.drift['source']['file'] == str(path.resolve())
    np.testing.assert_array_equal(frame.force, run.frame.force)
