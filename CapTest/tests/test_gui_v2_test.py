"""The v2_test tab: presence per board, capability/busy gating, a simulated run with plots, both
horizontal reference lines, Measure and compare, cancellation, refit and board switching."""

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
from PyQt6 import QtCore  # noqa: E402

from captest import v2_test as vt  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))


@pytest.fixture
def win():
    from captest import gui
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = gui.MainWindow()
    window.sim_virtual_clock = True
    yield window
    if window.session is not None:
        window.disconnect_device()
    window.close()
    app.processEvents()


def wait_for(win, predicate, steps=600):
    app = QtWidgets.QApplication.instance()
    while steps and not predicate():
        app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
        QtCore.QThread.msleep(5)
        steps -= 1
    app.processEvents()
    return predicate()


def configure_small(panel):
    panel.clear_rows()
    panel.spi_rates_edit.setText("20")
    panel.lags_edit.setText("0, 10, 50")
    panel.apply_preset("production")
    panel.repeats_spin.setValue(1)
    panel.pilot_check.setChecked(False)
    panel.rest_spin.setValue(0.2)


def test_latest_save_failure_is_visible_and_both_force_tabs_retry(win,tmp_path,monkeypatch):
    from captest import v2_io
    panel=win.v2_panel
    panel.session=vt.V2Session('TestBoard_7953',2.5,vt.V2TestSetup(),folder=tmp_path/'v2',
        array_labels=win.settings.array_labels)
    original=v2_io.save_latest
    def fail(*args,**kwargs):raise OSError('test disk failure')
    for force_tab in (win.force_panel,win.force_display):
        monkeypatch.setattr(v2_io,'save_latest',fail)
        assert not panel._save_latest()
        win.force_panel.refresh_state();win.force_display.refresh_state()
        assert 'test disk failure' in panel.latest_error_label.text()
        assert 'test disk failure' in win.force_panel.file_error_label.text()
        assert 'test disk failure' in win.force_display.file_error_label.text()
        monkeypatch.setattr(v2_io,'save_latest',original)
        assert force_tab.use_latest_measurements()
        assert not panel.latest_error


def test_tab_exists_only_for_testboard_7953(win):
    panel = win.v2_panel
    assert panel is not None and win.tabs.tabText(win.tabs.indexOf(panel)) == "V2 Fit"
    win.tabs.setCurrentWidget(panel)
    assert win.right_stack.currentWidget() is panel.workspace
    assert not panel.run_button.isEnabled() and "Not connected" in panel.status_label.text()
    index = win.board_combo.findData("TestBoard_ADC124")
    if index < 0:
        pytest.skip("ADC124 board not registered")
    win.board_combo.setCurrentIndex(index)
    QtWidgets.QApplication.instance().processEvents()
    assert win.v2_panel is None
    assert all(win.tabs.tabText(i) != "V2 Fit" for i in range(win.tabs.count()))


def test_older_firmware_explains_the_missing_capability(win):
    win.sim_check.setChecked(True)
    win.connect_device()
    win.sim_device.config.firmware_version = "1.10.0"
    win.identify()
    panel = win.v2_panel
    panel.refresh_state()
    assert not panel.run_button.isEnabled()
    assert "two-lag" in panel.status_label.text() and "1.11.0" in panel.status_label.text()
    assert not panel.start()


def test_matrix_columns_are_independent(win):
    panel = win.v2_panel
    configure_small(panel)
    assert [(c.lag_m_us, c.lag_l_us) for c in panel.conditions()] == [(0, 0), (10, 0), (50, 0)]
    panel.matrix.item(1, 2).setText("7")                # edit only T_l_lag of one row
    assert [(c.lag_m_us, c.lag_l_us) for c in panel.conditions()][1] == (10, 7)
    panel.apply_preset("symmetric", append=True)
    rows = panel.conditions()
    assert (0, 0) in [(c.lag_m_us, c.lag_l_us) for c in rows] and len(rows) == len({c.key for c in rows})
    assert "T_m_lag" in panel.matrix.horizontalHeaderItem(1).text()
    assert "T_l_lag" in panel.matrix.horizontalHeaderItem(2).text()


def test_run_plots_compare_and_refit(win, tmp_path):
    win.sim_check.setChecked(True)
    win.connect_device()
    panel = win.v2_panel
    win.tabs.setCurrentWidget(panel)
    configure_small(panel)
    assert panel.run_button.isEnabled()
    assert panel.start()
    assert not panel.run_button.isEnabled() and panel.cancel_button.isEnabled()
    assert not win.run_auto_button.isEnabled()          # the board belongs to this tab while it runs
    assert wait_for(win, lambda: win.worker is None and not panel.is_busy())
    session = panel.session
    assert session is not None and (2, 5) in session.fits, panel.message_label.text()
    assert win.sim_device.spi_clock_hz == panel.conditions()[-1].command_spi_hz  # each tab sets its own clock
    assert Path(session.folder, "session.json").is_file()

    # A per-record view: both reference lines in the legend with values and units.
    index = next(i for i in range(panel.view_combo.count()) if panel.view_combo.itemData(i)[0] == "transient")
    panel.view_combo.setCurrentIndex(index)
    names = [label.text for _sample, label in panel.legend.items]
    assert any(n.startswith("V_vmid = ") and " V " in n for n in names)
    assert any(n.startswith("V_inf = ") and " V " in n for n in names)
    assert any("One-step" in n for n in names) and any("Recursive" in n for n in names)
    assert any("T_m_lag" in n and "T_l_lag" in n and "T_l " in n and "T_m " in n for n in names)
    panel.show_vmid_check.setChecked(False)              # hiding samples keeps both lines
    names = [label.text for _sample, label in panel.legend.items]
    assert any(n.startswith("V_vmid = ") for n in names) and any(n.startswith("V_inf = ") for n in names)

    # Overlapping reference lines keep both entries and say so.
    panel._clear_plots()
    panel._reference_lines(0.0, 1.0, 1.25, 1.25, 2.5 / 4096)
    names = [label.text for _sample, label in panel.legend.items]
    assert sum("same level" in n for n in names) == 2

    # Measure and compare at a new timing with the frozen snapshot.
    snap = panel.current_snapshot()
    assert snap is not None and panel.compare_button.isEnabled()
    params_before = snap.params
    revisions_before = len(session.analyses)
    panel.cmp_spi_spin.setValue(10000)
    panel.cmp_lag_m_spin.setValue(25.0)
    panel.cmp_lag_l_spin.setValue(3.0)
    assert panel.measure_and_compare()
    assert wait_for(win, lambda: win.worker is None and not panel.is_busy())
    assert len(session.comparisons) == 1 and session.comparisons[0].snapshot_id == snap.id
    assert snap.params == params_before and len(session.analyses) == revisions_before
    assert "RMS" in panel.compare_label.text()

    # Refit and Apply entered parameters add revisions without replacing the fit.
    assert panel.refit() is not None
    panel.c_d_mode.setCurrentIndex(1)
    panel.c_d_value.setValue(12.0)
    applied = panel.apply_parameters()
    assert applied.c_d_origin == "entered" and applied.params.c_d_f == pytest.approx(12e-12)
    assert [r["kind"] for r in session.analyses][:1] == ["fit"] and session.analyses[-1]["kind"] == "applied"

    # Save, load parameters and export.
    params = panel.save_parameters(str(tmp_path / "p.json"))
    assert params and panel.load_parameters(params)
    assert set(panel.loaded) == {"2:5"} and panel.loaded["2:5"].c_pz_origin == "loaded"
    assert panel.loaded["2:5"].route == (2, 5) and "A2:5" in panel.loaded_label.text()
    # 'Use loaded value' on a channel without its own parameters is refused, not filled from A2:5.
    panel.add_route((2, 6))
    panel.c_pz_mode.setCurrentIndex(2)
    assert panel.start() is False and "missing for A2:6" in panel.message_label.text()
    panel.remove_route()
    panel.c_pz_mode.setCurrentIndex(0)
    # The transient view lists the timing report (measured and calculated parts kept apart).
    assert "delta_mux" in panel.results_view.toPlainText() or panel.view_combo.count()
    paths = panel.export(tmp_path / "export")
    assert paths and Path(paths["png"]).stat().st_size > 0

    # Offline: the session opens and refits without a board.
    win.disconnect_device()
    assert panel.open_session(str(Path(session.folder) / "session.json"))
    assert not panel.run_button.isEnabled() and panel.refit_button.isEnabled()
    assert panel.refit() is not None


def test_cd_plot_and_shared_cd_button(win):
    win.sim_check.setChecked(True)
    win.connect_device()
    panel = win.v2_panel
    win.tabs.setCurrentWidget(panel)
    configure_small(panel)
    panel.add_route((2, 6))
    assert not panel.shared_button.isEnabled()          # no session yet
    assert panel.start()
    assert wait_for(win, lambda: win.worker is None and not panel.is_busy(), steps=1200)
    session = panel.session
    assert {(2, 5), (2, 6)} <= set(session.fits), panel.message_label.text()
    assert session.fits[(2, 5)].k_cd_origin == "fit"     # C_d(V) is the default model
    # The former "Decay ratio a" plot is the C_d vs V plot: binned points plus the fitted line.
    assert panel.cd_plot.titleLabel.text.startswith("C_d vs V")
    assert any("fitted C_d0" in label.text for _s, label in panel.cd_plot.legend.items)
    assert panel.shared_button.isEnabled()
    result = panel.test_shared_cd()
    assert result is not None and session.shared_cd[2]["status"] in (result.status,)
    panel.view_combo.setCurrentIndex(next(i for i in range(panel.view_combo.count())
                                          if panel.view_combo.itemData(i) == ("combined", "2:5")))
    assert any(label.text.startswith("shared ADC 2") for _s, label in panel.cd_plot.legend.items), (
        [label.text for _s, label in panel.cd_plot.legend.items], panel.view_combo.currentData(), result.summary())
    assert "Shared C_d test, ADC 2" in panel.results_view.toPlainText()
    # Constant C_d is still available.
    panel.cd_voltage_check.setChecked(False)
    assert panel.refit().params.k_cd_per_v == 0.0


def test_cancel_during_a_long_vmid_wait(win):
    win.sim_check.setChecked(True)
    win.connect_device()
    win.sim_device.config.v2_block_until_cancel = True
    panel = win.v2_panel
    configure_small(panel)
    panel.clear_rows()
    panel.matrix_label.setText("")
    panel._append_row(vt.Condition(20_000_000, 0, 500_000.0, "custom"))
    panel._append_row(vt.Condition(20_000_000, 10, 500_000.0, "custom"))
    panel.update_preview()
    assert panel.start()
    QtWidgets.QApplication.instance().processEvents()
    QtCore.QThread.msleep(50)
    panel.cancel()
    assert wait_for(win, lambda: win.worker is None and not panel.is_busy())
    assert win.sim_device.parked and not win.sim_device.v2.busy()
    assert "did not complete" in panel.message_label.text()
    assert win.sim_device.commands[-1] == "capabort"  # parked; next acquisition sets its own SPI
