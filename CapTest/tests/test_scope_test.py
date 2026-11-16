"""Scope Test (capscope, CapTest firmware 1.8.0): protocol, simulator, planning, files, scope
CSV import and alignment, and the GUI tab."""

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest

from captest import protocol, scope_test as st
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.sim import SimConfig, SimulatedDevice
from captest.simbase import SimLink


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))


def rig(version="1.8.0", **config):
    device = SimulatedDevice(SimConfig(firmware_version=version, **config), clock=VirtualClock())
    return CapTestClient(SimLink(device)), device


# ------------------------------------------------------------------------------ protocol

def test_format_and_parse():
    assert protocol.format_scope_command(2, 1, 5, 100, 1000, 200, 5_000_000, 8) == \
        "capscope 2 1 5 100 1000 200 5000000 8*"
    assert protocol.format_scope_command(2, 0, 15, 100, 0, 200, 0, 1, 25).endswith(" 25*")
    info = protocol.parse_scope_info("# capscope mode=2 commands=40 tail=8 hold_us=5 hold_hi=1 hold_lo=2")
    assert info["hold_cycles"] == (1 << 32) | 2 and info["cancelled"] == 0
    with pytest.raises(protocol.FormatError):
        protocol.parse_scope_info("# capoff prep=1")


@pytest.mark.parametrize("mode,channel", [(0, 15), (1, 5), (2, 5)])
def test_capscope_layout_tags_and_vinf(mode, channel):
    client, device = rig()
    scope, packet, info = client.scope_burst(2, mode, channel, 40, 1000, 200, 2_000_000, 8)
    burst = scope.burst
    assert scope.valid_layout() and burst.n_frames == 40 + 2 + 8
    assert burst.flags & protocol.FLAG_SCOPE
    assert bool(burst.flags & protocol.FLAG_ALTERNATE) == (mode == 2)
    assert burst.tag_errors == 0
    tags = burst.tags
    hold_input = 15 if mode == 0 else channel
    if mode == 2:
        assert list(tags[2:8]) == [channel, 15] * 3
    else:
        assert set(tags[2:42]) == {hold_input}
    assert set(tags[42:]) == {hold_input}                       # the whole tail is the held input
    assert abs(scope.hold_s - 2.0) < 1e-3
    volts = burst.codes * 2.5 / 4096
    assert abs(volts[42] - 1.25) < 0.003                        # held 2 s: settled at Vmid


def test_capscope_rejections():
    client, _ = rig()
    for args in ((2, 0, 5, 40, 0, 200, 0, 8),       # mode 0 needs channel 15
                 (2, 1, 15, 40, 0, 200, 0, 8),      # 15 is not a sensor channel
                 (1, 1, 12, 40, 0, 200, 0, 8),      # ADC1 routes 0..9
                 (2, 1, 5, 40, 0, 200, 0, 0),       # tail >= 1
                 (2, 1, 5, 40, 0, 0, 0, 8),         # 800 ns period at 20 MHz
                 (2, 3, 5, 40, 0, 200, 0, 8)):      # mode 0..2
        with pytest.raises(protocol.NotOkError):
            client.scope_burst(*args)


def test_old_firmware_has_no_capscope():
    client, _ = rig("1.7.0")
    with pytest.raises(protocol.NotOkError):
        client.scope_burst(2, 1, 5, 40, 0, 200, 0, 8)
    with pytest.raises(st.ScopeTestError, match="1.8.0"):
        st.run_scenario(client, st.ScopeTestSetup(length=0.1), 1, board_id="TestBoard_7953", vref=2.5)


# ---------------------------------------------------------------------------------- plan

def test_plan_units_limits_and_rates():
    setup = st.ScopeTestSetup(spi_hz=20_000_000, lag_us=0.2, length=0.5)
    held, alt = st.plan_scenario(setup, 1), st.plan_scenario(setup, 2)
    assert held.ok and held.commands == int(0.5e-3 / setup.expected_period_s)
    assert alt.commands % 2 == 0 and alt.channel_samples == alt.commands // 2
    assert alt.channel_rate_hz == pytest.approx(held.channel_rate_hz / 2)
    samples = st.ScopeTestSetup(length=300, length_unit="samples")
    assert st.plan_scenario(samples, 1).commands == 300 and st.plan_scenario(samples, 2).commands == 600
    big = st.plan_scenario(st.ScopeTestSetup(length=5000, length_unit="samples"), 1)
    assert big.commands == 2048 - st.DEFAULT_TAIL_FRAMES and any("2048" in n for n in big.notes)
    slow = st.plan_scenario(st.ScopeTestSetup(spi_hz=100_000, length=20.0), 1)
    assert slow.ok and any("20 ms" in n for n in slow.notes)
    assert 1000 + (slow.commands + 12) * st.ScopeTestSetup(spi_hz=100_000).nominal_period_ns / 1000 <= 20000
    bad = st.plan_scenario(st.ScopeTestSetup(lag_us=0.0), 1)
    assert not bad.ok and "0.200 us" in bad.notes[0]


def test_recommendations_and_instructions():
    setup = st.ScopeTestSetup(length=2.0)
    plans = [st.plan_scenario(setup, m) for m in (0, 1, 2)]
    rec = st.scope_recommendations(setup, plans[1])
    assert "us/div" in rec["timebase"] and "falling" in rec["trigger"]
    assert "CS" in st.scope_recommendations(setup, plans[0])["trigger"]
    text = st.instructions_text(setup, plans)
    assert "SINGLE" in text and "3. Channel with Vmid" in text


# --------------------------------------------------------------------------- run and files

def test_run_save_and_reload(tmp_path):
    client, device = rig()
    setup = st.ScopeTestSetup(adc=2, channel=5, length=0.2, vinf_s=1.0, spi_hz=10_000_000, lag_us=0.5)
    run = st.run_scenario(client, setup, 2, board_id="TestBoard_7953", vref=2.5, r_bias_ohm=470e3,
                          restore_spi_hz=20_000_000)
    assert device.spi_clock_hz == 20_000_000                       # restored
    md = run.metadata()
    assert md["spi_clock_hz"] == 10_000_000 and md["lag_us"] == 0.5 and md["vmid_between_samples"]
    assert md["num_samples"] == len(run.channel_volts) and len(run.diffs_v) == md["num_samples"] - 1
    assert md["channel_sample_rate_measured_hz"] == pytest.approx(
        1 / (2 * md["frame_period_measured_ns"] * 1e-9))
    assert abs(md["vinf_hold_actual_s"] - 1.0) < 1e-3 and md["vinf_v"] == pytest.approx(run.vinf_v)
    paths = st.save_run(run)
    folder = Path(paths["folder"])
    assert folder.parent.name == "GUI_Scope_Tests" and folder.parent.parent.name == "TestBoard_7953"
    name = Path(paths["json"]).name
    assert "vmid-switch_A2CH5_spi10000kHz_lag0p5us" in name and name.count(".") == 1
    document = json.loads(Path(paths["json"]).read_text())
    assert document["metadata"]["scenario_slug"] == "vmid-switch"
    rows = Path(paths["csv"]).read_text().strip().splitlines()
    assert len(rows) == 1 + run.n_burst_frames + setup.tail_frames
    again = st.load_run(paths["json"])
    assert np.allclose(again.volts, run.volts) and again.vinf_v == run.vinf_v and again.mode == 2
    assert md["r_bias_ohm"] == 470e3 and again.r_bias_ohm == 470e3 and "R_bias 470 kOhm" in run.summary()


# ---------------------------------------------------------------------------- scope CSV

def test_parse_dho_csv_forms():
    dho = "CH1(V),t0 = -1.552000e-05, tInc = 3.200000e-09,\n1.25e-01,\n1.26e-01,\n1.27e-01,\n"
    trace = st.parse_scope_csv(dho)
    assert trace.names == ["CH1(V)"] and trace.t_s[0] == pytest.approx(-1.552e-5)
    assert trace.t_s[2] - trace.t_s[0] == pytest.approx(6.4e-9)
    bare = "t0 =-1.552000e-05, tInc = 3.200000e-09,\n0.1,0.2,\n0.3,0.4,\n"
    trace = st.parse_scope_csv(bare)
    assert trace.names == ["CH1", "CH2"] and list(trace.channels["CH2"]) == [0.2, 0.4]
    ds = "X,CH1,Start,Increment,\nSequence,Volt,-6.000000e-03,2.000000e-06\n0,1.2,\n1,1.3,\n"
    trace = st.parse_scope_csv(ds)
    assert trace.t_s[1] == pytest.approx(-6e-3 + 2e-6) and list(trace.channels["CH1"]) == [1.2, 1.3]
    plain = "Time(s),CH1\n0.0,1.0\n1e-9,1.1\n"
    trace = st.parse_scope_csv(plain)
    assert trace.names == ["CH1"] and trace.t_s[1] == pytest.approx(1e-9)
    with pytest.raises(st.ScopeTestError):
        st.parse_scope_csv("hello\nworld\n")


def test_align_recovers_shift_and_offset():
    rng = np.random.default_rng(1)
    t_inc = 3.2e-9
    trace_t = -15.52e-6 + np.arange(12000) * t_inc
    true_shift, offset = 3.7e-6, -0.08
    adc_t = np.arange(25) * 1.1e-6

    def node(t):                     # charge-up from 0.25 V after the connection at scope t = shift
        return np.where(t < true_shift, 1.25, 1.25 - 1.0 * np.exp(-(t - true_shift) / 8e-6))

    trace_v = node(trace_t) + offset + rng.normal(0, 0.002, len(trace_t))
    adc_v = node(adc_t + true_shift)
    result = st.align(trace_t, trace_v, adc_t, adc_v)
    assert result.shift_s == pytest.approx(true_shift, abs=50e-9)     # noise-limited (2 mV, 1.1 us)
    assert result.offset_v == pytest.approx(offset, abs=0.003)


# --------------------------------------------------------------------------------- GUI

def test_gui_scope_tab_runs_three_scenarios(tmp_path):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6 import QtCore
    from captest import gui

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = gui.MainWindow()
    win.sim_virtual_clock = True
    win.sim_check.setChecked(True)
    win.connect_device()
    try:
        panel = win.scope_panel
        assert panel is not None and win.tabs.tabText(win.tabs.indexOf(panel)) == "Scope Test"
        win.tabs.setCurrentWidget(panel)
        assert win.right_stack.currentWidget() is panel.workspace
        panel.length_spin.setValue(0.1)
        panel.vinf_spin.setValue(0.05)
        panel._timer.setInterval(5)                     # the 3 s countdown, shortened for the test
        assert panel.start_button.isEnabled()
        assert panel.start()
        assert "Arm the scope" in panel.countdown_label.text()
        deadline = 400
        while (len(panel.runs) < 3 or panel.is_active()) and deadline:
            app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
            QtCore.QThread.msleep(10)
            deadline -= 1
        assert [r.mode for r in panel.runs] == [0, 1, 2]
        assert all(Path(r.paths["json"]).is_file() for r in panel.runs)
        assert win.sim_device.spi_clock_hz == win.settings.spi_clock_hz
        run = panel.current_run()
        assert run.mode == 2 and "V_inf" in panel.metadata_view.toPlainText()
        assert run.r_bias_ohm == win.settings.r_bias(run.setup.adc, run.setup.channel)
        assert "r_bias_ohm: " in panel.metadata_view.toPlainText()

        # Scope CSV import of a synthetic trace of the channel-held run (the first connection, so
        # the charge-up gives the alignment a shape), DHO form, then image and comparison.
        panel.run_combo.setCurrentIndex(1)
        run = panel.current_run()
        assert run.mode == 1
        t = run.channel_times_s
        dense = np.arange(t[0] - 2e-6, t[-1], 10e-9)
        values = np.interp(dense, t, run.channel_volts) - 0.05
        text = "CH1(V),t0 = %.6e, tInc = %.6e,\n" % (dense[0] + 1e-6, 10e-9) + \
            "".join("%.5f,\n" % v for v in values)
        csv_path = tmp_path / "RigolDS0.csv"
        csv_path.write_text(text)
        assert panel.import_scope_csv(str(csv_path))
        assert panel.shift_spin.value() == pytest.approx(1.0, abs=0.05)
        assert "median -50" in panel.align_label.text().replace("−", "-")
        png = panel.save_image(str(tmp_path / "shot.png"))
        assert png and Path(png).stat().st_size > 0
        compare = panel.save_comparison(str(tmp_path / "compare.csv"))
        assert compare and Path(compare).read_text().startswith("t_us,adc_v,scope_v")
        assert panel.open_run(run.paths["json"]) and len(panel.runs) == 4
    finally:
        win.disconnect_device()
        win.close()
