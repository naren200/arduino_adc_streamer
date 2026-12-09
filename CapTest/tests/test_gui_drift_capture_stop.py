"""The reported 4.8 kHz / 60 s V2 workflow retains a usable session correction."""
from captest import force_display as fd
from test_gui_force_display import app, window, pump
from test_force_v2_sources import source_file


def test_sixty_second_v2_fit_at_4800_hz_enables_correction(window, app, tmp_path):
    path, _, _, _ = source_file(tmp_path)
    cal = window.force_panel;cal.instance_edit.setText('b1')
    assert cal.load_method_source('V2', path)
    panel = window.force_display
    window.tabs.setCurrentWidget(panel)
    panel.method_combo.setCurrentText('V2');panel.pzt_combo.setCurrentIndex(0)
    panel.rate_spin.setValue(4.8);panel.fit_duration_spin.setValue(60)
    from test_gui_display_settled import fast_settings
    fast_settings(panel)
    panel.refresh_state()
    assert panel.start(mode='drift_fit')
    assert pump(app, lambda: not panel.worker.isRunning(), timeout=90)
    app.processEvents()
    assert panel.drift_fits.records, panel.status_label.text()
    assert panel.drift_check.isEnabled() and panel.drift_check.isChecked()
    fit = next(iter(panel.drift_fits.records.values()))
    assert fit['state'] == 'completed' and fit['fit_duration_s'] == 60
    assert fit['correction_enabled']
    records = list((tmp_path / 'TestBoard_7953' / 'force_display').glob('*.force.json'))
    assert len(records) == 1
    _, _, body = fd.load_recording(records[0])
    assert body['capture_valid'] and body['force_valid']
    assert body['capture_stop']['acknowledged']
    assert body['capture_stop']['ack_wait_s'] >= 0
    assert body['capture_stop']['decode_s'] >= 0
    assert panel.start()
    assert pump(app, lambda: panel.frame is not None and len(panel.frame.t) > 20, timeout=30)
    panel.request_stop();assert pump(app, lambda: not panel.worker.isRunning());app.processEvents()
    assert panel.drift_check.isEnabled()
    assert panel.run_session.parameters.drift['drift_key'] == fit['drift_key']
