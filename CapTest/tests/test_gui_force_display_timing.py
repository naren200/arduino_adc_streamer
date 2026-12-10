"""The display owns timing controls; the calibration and Settings retain theirs."""
from dataclasses import replace

from captest import force_display_timing as timing
from test_gui_force_display import app, window, measured, pump, calculate_vinf
from test_force_v2_sources import source_file


def test_v1_readonly_schedule_rate_control_and_persistence(window, app, tmp_path):
    cal = measured(window, app, tmp_path);panel = window.force_display
    assert panel.rate_spin.minimum() == timing.MIN_RATE_HZ / 1e3
    assert panel.rate_spin.maximum() == timing.MAX_RATE_HZ / 1e3
    assert panel.rate_spin.value() == .6
    for control in (panel.spi_spin, panel.gap_spin, panel.first_clock_spin):
        assert control.isReadOnly() and not control.isEnabled()
    assert 'runs at 20 MHz' in panel.spi_actual_label.text()
    assert 'unverified on hardware' in panel.timing_label.text()
    assert 'predicted T_m' in panel.timing_label.text()
    assert '20 kHz' in panel.timing_label.text() and '500 Hz' in panel.timing_label.text()
    before = window.settings.spi_clock_hz, window.settings.gap_ns, window.settings.first_clock_delay_ns
    original = panel.parameters.scan.lag_us
    cal.lag_spin.setValue(700)
    panel.refresh_state()
    assert panel.parameters.scan.lag_us == original
    panel.rate_spin.setValue(3.)
    assert panel.parameters.scan.lag_us == 305
    assert window.settings.force_views['display']['sampling_rate_hz'] == 3000.
    assert (window.settings.spi_clock_hz, window.settings.gap_ns, window.settings.first_clock_delay_ns) == before
    calculate_vinf(window,app)
    assert panel.start()
    assert not panel.rate_spin.isEnabled()
    assert pump(app, lambda: panel.frame is not None and len(panel.frame.t) > 10)
    panel.request_stop();assert pump(app, lambda: not panel.worker.isRunning());app.processEvents()
    assert 'measured median T_m' in panel.timing_label.text()
    assert panel.run_session.parameters.scan.routes == tuple(cal.group_map.get(panel.group_id()).refs)


def v2_source(window, tmp_path):
    path, _, _, _ = source_file(tmp_path)
    cal = window.force_panel;cal.instance_edit.setText('b1')
    assert cal.load_method_source('V2', path)
    panel = window.force_display
    panel.method_combo.setCurrentText('V2');panel.pzt_combo.setCurrentIndex(0);panel.refresh_state()
    return panel, cal.source_for('V2')


def test_v2_editable_timing_actual_clock_warning_and_method_roundtrip(window, tmp_path):
    panel, source = v2_source(window, tmp_path)
    for row in source._entries.values():row['spi_hz_range'] = [15_000_000, 20_000_000]
    assert panel.spi_spin.isEnabled() and not panel.spi_spin.isReadOnly()
    panel.spi_spin.setValue(19.)
    assert '18.4615' in panel.spi_actual_label.text()
    assert panel.parameters.scan.spi_clock_hz == 19_000_000
    panel.spi_spin.setValue(10.)
    assert any('SPI extrapolation' in n for n in panel.parameters.notes)
    assert 'SPI extrapolation' in panel.quality_label.text()
    panel.gap_spin.setValue(250);panel.first_clock_spin.setValue(50)
    assert window.settings.force_views['display']['gap_ns'] == 250
    panel.method_combo.setCurrentText('V1')
    panel.method_combo.setCurrentText('V2');panel.pzt_combo.setCurrentIndex(0);panel.refresh_state()
    assert panel.spi_spin.value() == 10. and panel.gap_spin.value() == 250
    assert panel.first_clock_spin.value() == 50
    panel.rate_spin.setValue(20.)
    panel.spi_spin.setValue(1.)
    assert not panel.start_button.isEnabled() and 'zero-lag sweep limit' in panel.timing_label.text()


def test_v2_leak_refuses_before_start_and_names_center(window, app, tmp_path):
    panel, source = v2_source(window, tmp_path)
    source._models[(2, 2)] = replace(source._models[(2, 2)],
        params=replace(source._models[(2, 2)].params, r_l_ohm=100_000_000))
    panel.refresh_state()
    assert not panel.start_button.isEnabled()
    assert 'C (2:2): lowest valid rate' in panel.timing_label.text()
    assert not panel.start()
    assert window.sim_device.scan.sessions_started == 0
    assert 'lowest valid rate' in panel.status_label.text()
    panel.rate_spin.setValue(10.)
    calculate_vinf(window,app)
    assert panel.start_button.isEnabled()


def test_high_rate_gap_is_visible_to_user(window, app, tmp_path):
    measured(window, app, tmp_path);panel = window.force_display
    panel.rate_spin.setValue(20.)
    calculate_vinf(window,app)
    window.sim_device.scan.faults.drop_chunk_seq = 1
    assert panel.start()
    assert pump(app, lambda: not panel.worker.isRunning());app.processEvents()
    assert 'GAP' in panel.status_label.text()
    assert 'capture/recording error' in panel.status_label.text()
    assert not panel.run_session.result.valid


def test_open_v2_recording_displays_its_clock_and_new_start_uses_shown_controls(window, app, tmp_path):
    from test_force_display_v2 import fixture
    from test_capture import make
    from captest import force_display as fd
    panel, _ = v2_source(window, tmp_path)
    params, _ = fixture()
    params.scan = timing.scan_for_rate(tuple(params.models), 3000., spi_clock_hz=10_000_000,
        gap_ns=250, first_clock_delay_ns=50)
    params.sampling = timing.prediction(params.scan, 'V2', 3000.)
    client, _, _ = make(version='1.12.0')
    run = fd.ForceDisplaySession(params, client, tmp_path / 'recording', simulated=True)
    run.start(max_sweeps=64)
    while run.tick():pass
    run.finish()
    assert panel.open_recording(str(run.saved_path))
    assert pump(app, lambda: not panel.operation_worker.isRunning());app.processEvents()
    assert panel.spi_spin.value() == 10.
    assert 'runs at 10 MHz' in panel.spi_actual_label.text()
    assert 'measured median T_m' in panel.timing_label.text()
    fresh = panel._resolve()
    assert fresh.scan == params.scan
    assert fresh.sampling['sampling_rate_requested_hz'] == 3000.
