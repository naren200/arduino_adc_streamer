"""Regression: electrical remeasurement must replace the force calculation source."""
import copy
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
from captest import gui, force_export as fx, force_sources


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))
    win = gui.MainWindow()
    win.save_board_state = lambda: None
    win.sim_virtual_clock = True
    win.sim_check.setChecked(True)
    win.connect_device()
    yield win
    win.force_display.stop_capture()
    win.disconnect_device()
    win.close()
    app.processEvents()


def measure(window):
    window.session.clock.sleep(.5)  # let the simulated floating sensors discharge
    assert window.force_panel.measure_package()
    assert window.wait_idle()
    window.force_display.refresh_state()


def test_fresh_measurement_saves_selects_and_replaces_loaded_model(window, app, tmp_path):
    cal, display = window.force_panel, window.force_display
    measure(window)
    gid = cal.group_id()
    path = cal.forces_path
    assert path.exists() and cal.forces.sensor_params_path.exists()
    initial = fx.ForceInputs.load(path)
    old = fx.ForceInputs(copy.deepcopy(initial.data))
    old_path = old.save(tmp_path / "older.json")
    old_bytes = old_path.read_bytes()
    old_total = initial.latest(gid)["routes"][0]["c_total_f"]
    assert display.load_inputs(str(old_path))
    assert "user override" in cal.source_label.text()
    assert cal.prepare()
    previous_controller = cal.controller
    previous_controller.unloaded_correction = {"status": "qualified"}
    for ref in cal.group_map.get(gid).refs:
        window.sim_device.c_sensor["%d:%d" % ref] *= 1.7
    measure(window)  # actual board-worker path, without clicking Export
    assert cal.forces_path == path and cal.controller is None and not cal._controllers
    assert cal.forces.latest(gid)["routes"][0]["c_total_f"] > old_total * 1.4
    assert fx.ForceInputs.load(path).latest(gid) == fx.sanitize(cal.forces.latest(gid))
    params = display._resolve()
    assert params.models == cal.forces.route_models(gid)
    assert params.drift is None
    assert cal.prepare() and cal.controller.models == params.models
    assert cal.controller is not previous_controller
    meta = params.provenance
    assert meta["captest_at"] == cal.forces.latest(gid)["measured_at"]
    assert meta["source_selection"] == "latest measurements"
    assert "Electrical measurement (UTC)" in display.context_label.text()
    assert force_sources.measurement_text(meta) in cal.source_label.text()
    assert old_path.read_bytes() == old_bytes  # no write to the explicitly loaded file
    # A later explicit file choice wins, even while revisiting either force tab.
    assert display.load_inputs(str(old_path))
    window.tabs.setCurrentWidget(cal); app.processEvents()
    window.tabs.setCurrentWidget(display); app.processEvents()
    display.refresh_state()
    assert display._resolve().models == old.route_models(gid)
    assert "user override" in display.source_label.text()
    assert display.use_latest_measurements()
    assert display._resolve().models == params.models


def test_single_channel_remeasure_preserves_other_routes_times_and_failed_replacement(window, monkeypatch):
    measure(window)
    cal = window.force_panel
    gid = cal.group_id()
    previous = copy.deepcopy(cal.forces.latest(gid))
    ref = tuple(previous["routes"][0]["ref"])
    window.sim_device.c_sensor["%d:%d" % ref] *= 1.5
    window.session.clock.sleep(.5)
    assert window.measure_one(ref) and window.wait_idle()
    current = cal.forces.latest(gid)
    assert current["status"] == fx.COMPLETE and len(current["routes"]) == 5
    assert current["routes"][0]["c_total_f"] > previous["routes"][0]["c_total_f"] * 1.3
    assert current["routes"][1:] == previous["routes"][1:]
    # A transport failure is a new failed measurement, not permission to reuse
    # the last successful fit. There are no raw packets for this case.
    from captest import protocol
    def fail(*args, **kwargs):
        raise protocol.ProtocolError("test acquisition failure")
    monkeypatch.setattr(window.session, "measure_connection", fail)
    assert window.measure_one(ref) and window.wait_idle()
    assert cal.forces.latest(gid)["routes"][0]["status"] == "failed"
    assert cal.forces.quality_issues(gid)
    window.force_display.refresh_state()
    assert not window.force_display.start_button.isEnabled()


def test_remeasurement_invalidates_persisted_drift_and_validated_gain(window):
    measure(window)
    cal, display = window.force_panel, window.force_display
    gid = cal.group_id()
    assert cal.prepare()
    ctl = cal.controller
    ctl.unloaded_correction = {"status": "qualified", "signature": ctl.signature(),
        "model_basis": ctl.base_model_revision(), "correction_kind": "charge_rate",
        "routes": {"%d:%d" % ref: {"bias_v": 0., "q_rate_c_per_s": 0.} for ref in ctl.models}}
    ctl.publish_sensor_params()
    cal.forces.set_d33_eff(gid, -300e-12, {"status": "validated"})
    cal.forces.save(cal.forces_path)
    before = display._resolve()
    assert before.drift is None and before.gain_status == "calibrated"
    measure(window)
    after = display._resolve()
    assert after.drift is None and after.gain_status == "initial"
    assert cal.forces.data["force_inputs"]["d33_eff_c_per_n"][gid]["status"] == "stale"
    assert fx.ForceInputs.load(cal.forces_path).electrical_hash() != before.provenance["electrical_manifest_sha256"]


def test_save_failure_disables_stale_calculation_and_latest_button_retries(window, monkeypatch):
    measure(window)
    cal = window.force_panel
    real_save = fx.ForceInputs.save
    def fail(*args, **kwargs):
        raise OSError("test disk full")
    monkeypatch.setattr(fx.ForceInputs, "save", fail)
    measure(window)
    assert cal.forces is None and cal.controller is None
    assert "could not be saved" in cal.source_label.text()
    assert not cal.start_button.isEnabled() and not window.force_display.start_button.isEnabled()
    assert not cal.prepare() and not window.force_display.start()
    monkeypatch.setattr(fx.ForceInputs, "save", real_save)
    assert cal.use_latest_measurements()
    assert cal.forces is cal._latest_inputs and cal.forces_path.exists()
    assert cal.prepare()


def test_automatic_measurement_saves_partial_groups_and_vmid_does_not_override(window, tmp_path):
    for adc, check in window.auto_adc_checks.items():
        check.setChecked(adc == 2)
    window.auto_bursts.setValue(1)
    assert window.run_auto() and window.wait_idle()
    cal = window.force_panel
    assert cal.forces.ready_groups() == ["A1_PZT1", "A1_PZT3", "A1_PZT5"]
    chosen = cal.forces.save(tmp_path / "chosen.json")
    assert cal.load_inputs(chosen)
    selected = cal.forces
    assert window.read_vmid() and window.wait_idle()
    assert cal.forces is selected and "user override" in cal.source_label.text()


def test_saved_recording_keeps_its_measurement_label_after_new_acquisition(window, app):
    measure(window)
    display = window.force_display
    from test_gui_force_display import calculate_vinf
    calculate_vinf(window,app)
    assert display.start()
    deadline = time.monotonic() + 10
    while display.frame is None and time.monotonic() < deadline:
        app.processEvents(); time.sleep(.01)
    assert display.frame is not None
    display.stop_capture(); app.processEvents()
    label = display.measurement_label.text()
    params = copy.deepcopy(display.parameters.provenance)
    measure(window)
    assert display.parameters.provenance == params
    assert display.measurement_label.text() == label
    assert window.force_panel.forces.latest(window.force_panel.group_id())["revision"] > params["captest_revision"]


def test_acquisition_times_survive_exports_and_legacy_time_is_not_claimed_as_verified(window, tmp_path):
    measure(window)
    cal = window.force_panel
    gid = cal.group_id()
    before = copy.deepcopy(cal.forces.latest(gid))
    assert cal.add_results_to_file(str(tmp_path / "export.json"))
    entry = cal.forces.latest(gid)
    assert entry["measured_at"] == before["measured_at"]
    assert entry["measurement_started_at"] == before["measurement_started_at"]
    for row in entry["routes"]:
        raw = window.session.results[tuple(row["ref"])].raw_bursts
        from datetime import datetime
        assert datetime.fromisoformat(row["measured_at"]).timestamp() == pytest.approx(max(r.wall_time for r in raw))
    legacy = {"captest_at": "2026-11-11T12:34:56+00:00"}
    assert "unavailable" in force_sources.measurement_text(legacy)
    legacy["captest_route_times"] = {position: None for position in "BLCRT"}
    assert "unavailable" in force_sources.measurement_text(legacy)
    assert "unavailable" in force_sources.measurement_text({})


def test_restart_restores_default_latest_snapshot_on_connection(window, app):
    measure(window)
    path = window.force_panel.forces_path
    models = window.force_display._resolve().models
    window.disconnect_device()
    reopened = gui.MainWindow(board_id="TestBoard_7953")
    reopened.save_board_state = lambda: None
    try:
        reopened.sim_virtual_clock = True
        reopened.sim_check.setChecked(True)
        reopened.connect_device()
        app.processEvents()
        assert reopened.force_panel.forces_path == path
        assert reopened.force_display._resolve().models == models
        assert "latest measurements" in reopened.force_panel.source_label.text()
    finally:
        reopened.disconnect_device()
        reopened.close()


def test_interrupted_measurement_saves_acquired_channels_and_keeps_honest_coverage(window, monkeypatch):
    refs = window.force_panel.group_map.get(window.force_panel.group_id()).refs
    original = window.session.measure_connection
    count = 0
    def stop_after_two(*args, **kwargs):
        nonlocal count
        result = original(*args, **kwargs)
        count += 1
        if count == 2:
            window.worker.request_stop()
        return result
    monkeypatch.setattr(window.session, "measure_connection", stop_after_two)
    assert window.start_job(lambda session: session.run_manual(refs, 1, False))
    assert window.wait_idle()
    cal = window.force_panel
    assert cal.forces_path.exists()
    assert len(cal.forces.latest(cal.group_id())["routes"]) == 2
    assert cal.forces.status(cal.group_id()) == fx.INCOMPLETE
    assert not cal.start_button.isEnabled()


@pytest.mark.parametrize("tab", ["calibration", "display"])
@pytest.mark.parametrize("keep_existing", [False, True])
def test_load_buttons_explain_compact_rejection_then_accept_full_inputs(
        window, app, monkeypatch, tab, keep_existing):
    measure(window)
    cal, display = window.force_panel, window.force_display
    full, compact = cal.forces_path, cal.forces.sensor_params_path
    previous = cal.forces if keep_existing else None
    if not keep_existing:
        cal.forces = cal.forces_path = None
        cal.refresh_state()
    panel, button = ((cal, cal.load_inputs_button) if tab == "calibration"
                     else (display, display.load_button))
    window.tabs.setCurrentWidget(panel)
    monkeypatch.setattr("captest.force_%s_panel.open_result_file" % ("calibration" if tab == "calibration" else "display"),
                        lambda *a, **kw: (str(compact), ""))
    button.click(); app.processEvents()
    assert cal.forces is previous
    for view in (cal, display):
        assert not view.file_error_label.isHidden()
        text = view.file_error_label.text()
        assert "compact SensorParams" in text and full.name in text
        assert "simulated test data" in text
        if keep_existing:
            assert "Current source unchanged" in text
    monkeypatch.setattr("captest.force_%s_panel.open_result_file" % ("calibration" if tab == "calibration" else "display"),
                        lambda *a, **kw: (str(full), ""))
    button.click(); app.processEvents()
    assert cal.forces_path == full
    assert not cal._input_load_error
    assert cal.file_error_label.isHidden() and display.file_error_label.isHidden()
    assert "user override" in cal.source_label.text()
    assert "user override" in display.source_label.text()
    from test_gui_force_display import calculate_vinf
    calculate_vinf(window,app)
    assert display.start_button.isEnabled()
