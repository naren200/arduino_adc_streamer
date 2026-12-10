from captest import saved_drift
from test_gui_force_display import app, window, measured, pump


def test_saved_fit_reloads_after_reconnect_and_can_be_disabled(window, app, tmp_path):
    measured(window, app, tmp_path)
    panel = window.force_display;panel.fit_duration_spin.setValue(10)
    assert panel.start(mode='drift_fit')
    assert pump(app, lambda: not panel.worker.isRunning(), timeout=30);app.processEvents()
    assert panel.drift_check.isEnabled()
    source = next(iter(panel.drift_fits.records.values()))['source']['file']
    from pathlib import Path
    before = Path(source).read_bytes()
    panel.drift_fits.clear();panel.refresh_state()
    assert panel.parameters.drift['source']['kind'] == 'saved'
    assert 'saved fit' in panel.correction_label.text()
    assert Path(source).name in panel.correction_label.text()
    panel.reuse_drift_check.setChecked(False)
    assert panel.parameters.drift is None and not panel.drift_check.isEnabled()
    panel.reuse_drift_check.setChecked(True)
    window.disconnect_device();window.connect_device();app.processEvents()
    panel.refresh_state()
    assert panel.drift_check.isEnabled(), panel.gain_label.text()
    assert panel.parameters.drift['source']['kind'] == 'saved'
    assert Path(source).read_bytes() == before
