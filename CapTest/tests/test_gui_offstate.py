"""Selected-ADC/channel tau_off workflow through real Qt workers and the simulator."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json

import pytest

QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

from captest import gui, force_export as fx, force_model as fm, offstate as off, offstate_run as run
from captest import settings as settings_module


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setattr(fm, "DEFAULT_OFF_LEAKAGE_PC_PER_S", 0)  # simulator has only exponential leakage
    monkeypatch.setattr(settings_module, "results_dir", lambda *a: tmp_path)
    win = gui.MainWindow()
    win.sim_virtual_clock = True
    win.sim_check.setChecked(True)
    win.connect_device()
    yield win
    win.disconnect_device()
    win.close()


def select(window, refs):
    window.select_all(False)
    for ref in refs:
        window.channel_boxes[ref].setChecked(True)


def measure(window, refs):
    select(window, refs)
    assert window.measure_selected()
    assert window.wait_idle()


def test_automatic_tau_measures_only_checked_adcs_and_displays_every_result(window, tmp_path):
    refs = window.driver.channels([1])
    measure(window, refs)
    for adc, check in window.auto_adc_checks.items():
        check.setChecked(adc == 1)
    window.tau_results.controls[True][3].click()
    assert not window.tau_results.controls[False][3].isEnabled()
    assert window.tau_results.controls[False][4].isEnabled()
    assert not window.run_auto_button.isEnabled()
    assert not window.force_panel.tau_measure_button.isEnabled()
    assert not window.tau_results.run_selected(False)
    assert window.wait_idle()
    assert not window.tau_results.controls[False][4].isEnabled()
    assert set(window.session.off_state_records) == set(refs)
    assert window.tau_results.controls[True][5].value() == 100
    assert all(controls[1].currentIndex() == 2 for controls in window.tau_results.controls.values())
    assert all(r.settings["adaptive"] and r.settings["adaptive_decisions"]
               for r in window.session.off_state_records.values())
    assert all(r.settings["prep_hold_us"] == 100000 for r in window.session.off_state_records.values())
    assert all(c.prep_hold_s >= .1 for r in window.session.off_state_records.values() for c in r.conditions)
    assert window.tau_results.table.rowCount() == len(refs)
    assert all(window.tau_results.table.item(row, window.tau_results.APPLICATION_COL).text() == "not_applied" for row in range(len(refs)))
    assert all(window.tau_results.table.item(row, 4).text() for row in range(len(refs)))
    assert all(window.tau_results.table.item(row, 5).text() for row in range(len(refs)))
    assert list((tmp_path / "force_calibration").glob("tau_off_comparison_*.csv"))
    first = window.session.off_state_records[refs[0]].fit.comparison
    assert first["status"] == "fitted"
    assert len(window.tau_results.exp_residuals.getData()[0]) == len(first["medians"])
    assert len(window.tau_results.exp_curve.getData()[0]) > 10
    assert window.tau_results.residual_plot.getViewBox().linkedView(0) is window.tau_results.voltage_plot.getViewBox()
    assert len(list((tmp_path / "force_calibration").glob("offstate_*.json"))) == len(refs)
    assert window.progress_bar.value() == window.progress_bar.maximum()
    assert window.sim_device.parked
    assert window.bottom_tabs.currentWidget() is window.tau_results
    assert window.electrical_plots.isHidden()
    window.bottom_tabs.setCurrentIndex(0)
    assert not window.electrical_plots.isHidden()


def test_manual_tau_first_export_reload_and_explicit_force_application(window, tmp_path, app):
    refs = list(window.force_panel.group_map.get("A1_PZT1").refs)
    measure(window, refs)
    assert window.tau_results.run_selected(False)
    assert window.wait_idle()
    assert set(window.session.off_state_records) == set(refs)
    assert window.force_panel.tau_apply_button.isEnabled()
    path = tmp_path / "full.json"
    assert window.force_panel.add_results_to_file(str(path))
    forces = fx.ForceInputs.load(path)
    assert len(forces.off_state("A1_PZT1")) == 5
    compact = json.loads(forces.sensor_params_path.read_text())
    assert all(c["off_state"]["tau_off_s"] for c in compact["groups"]["A1_PZT1"]["channels"])
    assert window.force_panel.load_inputs(path)
    assert window.force_panel.controller is None
    assert window.tau_results.table.rowCount() == 5
    assert all(window.tau_results.table.item(i, 2).text() for i in range(5))
    assert window.force_panel.tau_apply_button.isEnabled()
    assert window.force_panel.apply_tau_off()
    worker = window.force_panel._offline_worker
    assert worker.wait(30000)
    app.processEvents()
    ctl = window.force_panel.controller
    assert len(ctl.leakage_models) == 5
    assert all(m.needs_toff for m in ctl.leakage_models.values())
    assert ctl.unloaded_correction is None
    assert all(e["application_status"] == "applied" for e in fx.ForceInputs.load(path).off_state("A1_PZT1").values())


def test_manual_tau_can_use_loaded_electrical_inputs_and_updates_companion(window, tmp_path):
    refs = list(window.force_panel.group_map.get("A1_PZT1").refs)
    measure(window, refs)
    path = tmp_path / "loaded.json"
    assert window.force_panel.add_results_to_file(str(path))
    window.session.results.clear()
    select(window, [refs[1], refs[3]])
    assert window.tau_results.run_selected(False)
    assert window.wait_idle()
    assert set(window.session.off_state_records) == {refs[1], refs[3]}
    forces = fx.ForceInputs.load(path)
    assert set(forces.off_state("A1_PZT1")) == {"%d:%d" % r for r in (refs[1], refs[3])}
    assert not window.force_panel.tau_apply_button.isEnabled()  # needs the whole package
    assert json.loads(forces.sensor_params_path.read_text())["groups"]["A1_PZT1"]["channels"][1]["off_state"]["tau_off_s"]


def test_missing_electrical_fit_is_visible_and_never_becomes_zero_leakage(window, tmp_path):
    select(window, [(2, 0)])
    assert window.tau_results.run_selected(False)
    assert window.wait_idle()
    record = window.session.off_state_records[(2, 0)]
    assert record.acquisition_status == off.ACQ_FAILED and record.model() is None
    assert "electrical inputs first" in window.tau_results.table.item(0, window.tau_results.REASON_COL).text()
    assert window.tau_results.table.item(0, 2).text() == ""
    assert list((tmp_path / "force_calibration").glob("offstate_*.json"))


def test_stop_retains_completed_channel_and_does_not_start_the_next(window, tmp_path):
    refs = [(2, 0), (2, 1)]
    measure(window, refs)
    models = {}
    for ref in refs:
        window.tau_results._add_model(models, fx.route_record(window.session.results[ref], "", window.settings, {}))
    session = window.session
    stopped = False

    def progress(p):
        nonlocal stopped
        if p.message == "tau_off channel complete":
            stopped = True
    session.on_progress = progress
    session.should_stop = lambda: stopped
    output = run.run_channels(session, refs, models, run.OffStateSettings.from_settings(window.settings),
                              tmp_path, window.force_panel.group_map)
    assert set(output.records) == {refs[0]}
    assert len(list(tmp_path.glob("offstate_*.json"))) == 1
    assert session.off_state_records[refs[0]].model() is not None
    assert window.sim_device.parked


def test_empty_selection_and_other_board_do_not_start_tau(window):
    window.select_all(False)
    assert not window.tau_results.run_selected(False)
    for check in window.auto_adc_checks.values():
        check.setChecked(False)
    assert not window.tau_results.run_selected(True)
    window.disconnect_device()
    assert window.select_board("TestBoard_ADC124")
    assert all(box.isHidden() for box, *_ in window.tau_results.controls.values())
    assert not window.tau_results.run_selected(False)


def test_transport_failure_says_stopped_and_exposes_the_actual_error(window):
    from captest import protocol
    refs = [(2, 0), (2, 1), (2, 2)]
    measure(window, refs)
    original = window.session.client.offstate_burst
    calls = []

    def fail_second(adc, channel, *args, **kwargs):
        calls.append((adc, channel))
        if channel == 1:
            raise protocol.ProtocolError("no reply to capoff within 5.0 s")
        return original(adc, channel, *args, **kwargs)

    window.session.client.offstate_burst = fail_second
    assert window.tau_results.run_selected(False)
    assert window.wait_idle()
    assert refs[2] not in calls and calls.count(refs[1]) == 1
    assert window.tau_results.table.rowCount() == 2
    assert window.tau_results.table.item(1, window.tau_results.ACQUISITION_COL).text() == "failed"
    assert window.tau_results.table.item(1, window.tau_results.QUALIFICATION_COL).text() == "not_identified"
    assert not window.tau_results.table.item(1, 2).text()
    assert "no reply to capoff" in window.tau_results.table.item(1, window.tau_results.REASON_COL).text()
    assert "stopped" in window.tau_results.summary.text() and "2/3" in window.tau_results.summary.text()
    assert "ADC2:1" in window.progress_label.text()
    assert "Stopped" in window.progress_bar.format()
    assert not window.tau_results.controls[False][4].isEnabled()


def test_legacy_firmware_explains_the_upgrade_and_allows_explicit_zero_preparation(window):
    measure(window, [(2, 0)])
    window.sim_device.config.firmware_version = "1.5.1"
    count = window.sim_device.bursts_served
    assert window.tau_results.run_selected(False)
    assert window.wait_idle()
    assert "1.6.0" in window.tau_results.summary.text()
    assert window.sim_device.bursts_served == count
    window.tau_results.controls[False][5].setValue(0)
    assert window.tau_results.run_selected(False)
    assert window.wait_idle()
    record = window.session.off_state_records[(2, 0)]
    assert record.acquisition_complete and record.settings["prep_hold_us"] == 0
    assert record.fit.aggregation == "median_per_wait"


def test_rejected_model_still_shows_tau_current_rms_and_both_residual_curves(window):
    from test_offstate_compare import conditions, MODEL, CS
    cs = conditions("linear")
    record = off.OffStateRecord((2, 0), conditions=cs, plan=[{"order": c.order} for c in cs],
                               acquisition_status=off.ACQ_ACQUIRED, settings={"sensor_capacitance": CS})
    run.qualify_record(record, MODEL)
    assert record.model() is None
    window.tau_results.display_results(run.BatchResult({(2, 0): record}, {(2, 0): {"file": "test.json"}}))
    table = window.tau_results.table
    assert float(table.item(0, 2).text()) > 0
    assert float(table.item(0, 3).text()) == pytest.approx(-2.5)
    assert float(table.item(0, 7).text()) == pytest.approx(40.)
    assert float(table.item(0, 8).text()) == pytest.approx(100e-12)
    assert float(table.item(0, 4).text()) > float(table.item(0, 5).text())
    assert table.item(0, 6).text() == "linear"
    assert table.item(0, window.tau_results.QUALIFICATION_COL).text() == "rejected"
    assert "capacitance" in window.tau_results.details.text() or "C_total" in window.tau_results.details.text()
    assert len(window.tau_results.exp_residuals.getData()[0]) == 8
    assert max(abs(value) for value in window.tau_results.linear_residuals.getData()[1]) < 1e-6
    # An older C_total proxy must not survive migration as a sensor-charge result.
    record.settings.clear()
    record.read_map = off.read_map_json(MODEL)
    record.fit.comparison["format"] = "captest-offstate-comparison-1"
    window.tau_results.display_results(run.BatchResult({(2, 0): record}, {(2, 0): {"file": "old.json"}}))
    assert "Obsolete" in window.tau_results.summary.text()
    assert table.rowCount() == 0
    assert window.tau_results.exp_residuals.getData()[0] is None


def test_loaded_board_baseline_supplies_cs_for_sensor_charge_conversion(window, tmp_path):
    refs = list(window.force_panel.group_map.get("A1_PZT1").refs)
    measure(window, refs)
    path = tmp_path / "sensor-capacitance.json"
    assert window.force_panel.add_results_to_file(str(path))
    forces = window.force_panel.forces
    for route in forces.latest("A1_PZT1")["routes"]:
        route["baseline"] = {"c_board_pf": 12., "method": route["method"], "flags": "", "note": ""}
    forces.save(path)
    assert window.force_panel.load_inputs(path)
    window.session.results.clear()
    select(window, [refs[0]])
    assert window.tau_results.run_selected(False) and window.wait_idle()
    record = window.session.off_state_records[refs[0]]
    cs = record.read_map["c_total"] - 12e-12
    assert record.settings["sensor_capacitance"]["value_f"] == pytest.approx(cs)
    comparison = record.fit.comparison
    assert comparison["linear"]["charge_loss_c_per_s"] == pytest.approx(-cs * comparison["linear"]["slope_v_per_s"])
    assert float(window.tau_results.table.item(0, 7).text()) == pytest.approx(cs * 1e12, rel=1e-4)
    assert window.tau_results.table.item(0, 8).text()
