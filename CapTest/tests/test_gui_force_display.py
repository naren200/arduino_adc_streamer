"""Real Qt workers: continuous display, board ownership, recording export/reopen."""
import os
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")

import json
import time
import numpy as np
import pytest

QtWidgets=pytest.importorskip("PyQt6.QtWidgets")
from captest import gui, force_export as fx


@pytest.fixture(scope="module")
def app():return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app,tmp_path,monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR",str(tmp_path))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR",str(tmp_path/"settings"))
    win=gui.MainWindow();win.save_board_state=lambda:None
    win.sim_virtual_clock=True;win.sim_check.setChecked(True);win.connect_device()
    yield win
    win.force_display.stop_capture() if win.force_display else None
    win.disconnect_device();win.close();app.processEvents()


def pump(app,predicate,timeout=20):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        app.processEvents()
        if predicate():return True
        time.sleep(.01)
    return False


def calculate_vinf(window,app):
    # These existing GUI scenarios test acquisition/plots, not the provisional
    # seconds thresholds; test_display_remaining covers default settling physics.
    panel=window.force_display
    for key,value in dict(window_s=.2,averaging_s=.2,timeout_s=5,
            minimum_change_lsb=1,maximum_slope_lsb_per_s=20,consistency_lsb=2).items():
        panel.settling_spins[key].setValue(value)
    assert panel.start(mode='calc_vinf')
    assert pump(app,lambda:not panel.worker.isRunning(),timeout=30);app.processEvents()
    assert panel.parameters.vinf,panel.status_label.text()


def measured(window,app,tmp_path):
    cal=window.force_panel
    assert cal.measure_package() and window.wait_idle()
    assert cal.add_results_to_file(str(tmp_path/"inputs.json"))
    window.tabs.setCurrentWidget(window.force_display)
    app.processEvents();window.force_display.refresh_state()
    calculate_vinf(window,app)
    return cal


def test_tab_has_six_synchronized_plots_and_only_7953_support(window,app):
    panel=window.force_display
    assert window.tabs.tabText(window.tabs.indexOf(panel))=="Force Display"
    assert set(panel.plots)=={"SUM","B","L","C","R","T"}
    assert not panel.start_button.isEnabled()
    window.tabs.setCurrentWidget(panel);app.processEvents()
    assert window.right_stack.currentWidget() is panel.workspace
    for name,plot in panel.plots.items():
        if name!="SUM":assert plot.getViewBox().linkedView(0) is panel.plots["SUM"].getViewBox()
    window.tabs.setCurrentIndex(0)
    assert window.right_stack.currentIndex()==0
    window.disconnect_device();assert window.select_board("TestBoard_ADC124")
    assert window.force_display is None


def test_start_stop_save_and_reopen_preserve_raw_and_all_six_curves(window,app,tmp_path):
    cal=measured(window,app,tmp_path)
    panel=window.force_display
    assert panel.start_button.isEnabled()
    assert "none" in panel.correction_label.text()
    # Off-state parameters remain in parameter force even without a drift fit.
    assert cal.forces.off_leakage_pc_per_s(panel.group_id())==150
    assert panel.start()
    assert pump(app,lambda:panel.frame is not None and len(panel.frame.t)>20)
    assert len(panel.run_session.parameters.leakage)==5 and panel.run_session.parameters.drift is None
    assert not window.run_auto_button.isEnabled() and not window.flash_test_button.isEnabled()
    assert not cal.start_trial() and not window.tau_results.run_selected(False)
    assert not window.start_job(lambda session:None)
    assert not window.select_board("TestBoard_ADC124")
    panel.request_stop()
    assert pump(app,lambda:not panel.worker.isRunning())
    app.processEvents()
    assert panel.run_session.result.valid and panel.save_button.isEnabled()
    assert len(panel.curves["SUM"].getData()[0])>0
    assert all(len(panel.curves[name].getData()[0])>0 for name in ("B","L","C","R","T"))
    saved=panel.run_session.saved_path
    assert saved.exists() and not window.sim_device.scan.streaming and window.sim_device.parked
    assert cal.controller is None  # display does not create calibration trials or gains
    original=panel.frame.force.copy()
    assert panel.save_display(str(saved))
    assert pump(app,lambda:not panel.operation_worker.isRunning())
    app.processEvents()
    body=json.loads(saved.read_text());assert "graph_png" in body and "graph_view" in body
    assert (saved.parent/body["graph_png"]["file"]).exists()
    assert panel.open_recording(str(saved))
    assert pump(app,lambda:not panel.operation_worker.isRunning())
    app.processEvents()
    np.testing.assert_allclose(panel.frame.force,original,atol=1e-12,rtol=1e-12)
    assert "saved parameters" in panel.status_label.text()


def test_display_reuses_gain_and_off_state_but_measures_new_baselines(window,app,tmp_path):
    cal=measured(window,app,tmp_path)
    assert cal.prepare()
    ctl=cal.controller
    ctl.d33_initial=-250e-12
    cal.d33_spin.blockSignals(True);cal.d33_spin.setValue(-250);cal.d33_spin.blockSignals(False)
    ctl.unloaded_correction={"status":"qualified","signature":ctl.signature(),
        "model_basis":ctl.base_model_revision(),"correction_kind":"charge_rate",
        "routes":{"%d:%d"%ref:{"bias_v":0.,"q_rate_c_per_s":0.} for ref in ctl.models}}
    panel=window.force_display;panel.refresh_state()
    assert "none" in panel.correction_label.text() and not panel.drift_check.isEnabled()
    assert "-250.000" in panel.gain_label.text()
    assert panel.start()
    assert pump(app,lambda:panel.frame is not None and len(panel.frame.t)>0)
    assert len(panel.run_session.parameters.leakage)==5
    window.disconnect_device()
    app.processEvents()
    assert window.session is None and not panel.worker.isRunning()
    assert panel.run_session.saved_path.exists() and not ctl.trials


def test_array_selection_is_independent_of_calibration_and_missing_package_is_clear(window,app,tmp_path):
    cal=measured(window,app,tmp_path)
    before=cal.group_id()
    panel=window.force_display
    panel.array_combo.setCurrentIndex(panel.array_combo.findData(2));app.processEvents()
    assert panel.group_id().startswith("A2_") and cal.group_id()==before
    assert not panel.start_button.isEnabled()
    assert "not usable" in panel.gain_label.text() or "not_measured" in panel.gain_label.text()


def test_hardware_worker_does_not_sleep_and_coalesces_queued_frames(window, app, monkeypatch):
    from types import SimpleNamespace
    from captest import force_display_panel
    panel = window.force_display
    frames = [object() for _ in range(100)]
    class FastSession:
        simulated = False
        frame = None
        error = ""
        capture = SimpleNamespace(config=SimpleNamespace(routes=(), wire_routes=()))
        def start(self):
            self.remaining = iter(frames)
        def tick(self):
            self.frame = next(self.remaining)
            return self.frame is not frames[-1]
        def finish(self):
            pass
    session = FastSession()
    worker = force_display_panel.DisplayWorker(session, panel)
    def forbidden_sleep(milliseconds):
        pytest.fail("hardware processing must not sleep after a fixed packet count")
    monkeypatch.setattr(worker, "msleep", forbidden_sleep)
    rendered = []
    def draw(frame):
        panel.frame = frame
        rendered.append(frame)
    monkeypatch.setattr(panel, "_draw", draw)
    panel.worker, panel.run_session = worker, session
    worker.frame_ready.connect(panel._draw_live)
    worker.start()
    assert worker.wait(5000)  # deliberately leave the GUI event queue unprocessed
    app.processEvents()
    assert not session.error
    assert rendered == [frames[-1]]  # newest state, not 100 stale intermediate graphs
    panel.worker = panel.run_session = None


def test_hidden_display_does_not_rebuild_models_during_calibration(window, monkeypatch):
    panel, cal = window.force_display, window.force_panel
    calls = []
    monkeypatch.setattr(panel, "_resolve", lambda **kwargs: calls.append(True))
    monkeypatch.setattr(cal, "is_busy", lambda: True)
    panel.refresh_state()
    assert not calls and not panel.start_button.isEnabled()
    monkeypatch.setattr(cal, "is_busy", lambda: False)
    panel.refresh_state()
    assert calls  # the idle view still resolves and refreshes its inputs
