"""Scope Test (capscope, CapTest firmware 1.10.0): protocol, simulator, planning, files, scope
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


def rig(version="1.10.0", **config):
    device = SimulatedDevice(SimConfig(firmware_version=version, **config), clock=VirtualClock())
    return CapTestClient(SimLink(device)), device


# ------------------------------------------------------------------------------ protocol

def test_format_and_parse():
    assert protocol.format_scope_command(2, 1, 5, 100, 1000, 200, 5_000_000, 8) == \
        "capscope 2 1 5 100 1000 200 5000000 8*"
    assert protocol.format_scope_command(2, 0, 15, 100, 0, 200, 0, 1, 25).endswith(" 25*")
    info = protocol.parse_scope_info("# capscope mode=2 commands=40 tail=8 settle_us=5 settle_hi=1 "
                                     "settle_lo=2 settle_frames=7 tail_first=50 preroll_frames=4 "
                                     "preroll_cycles=99 pause_max_cycles=12")
    assert info["settle_cycles"] == (1 << 32) | 2 and info["cancelled"] == 0 and not info["legacy_hold"]
    assert info["settle_frames"] == 7 and info["tail_first"] == 50
    assert (info["preroll_frames"], info["preroll_cycles"], info["pause_max_cycles"]) == (4, 99, 12)
    legacy = protocol.parse_scope_info("# capscope mode=1 commands=40 tail=8 hold_us=5 hold_hi=0 hold_lo=9")
    assert legacy["legacy_hold"] and legacy["settle_cycles"] == 9
    with pytest.raises(protocol.FormatError):
        protocol.parse_scope_info("# capoff prep=1")


@pytest.mark.parametrize("mode,channel", [(0, 15), (1, 5), (2, 5)])
def test_capscope_layout_tags_and_vinf(mode, channel):
    client, device = rig()
    scope, packet, info = client.scope_burst(2, mode, channel, 40, 1000, 200, 2_000_000, 64)
    burst = scope.burst
    assert scope.valid_layout() and burst.n_frames == 40 + 2 + 64 and not scope.legacy_hold
    assert burst.flags & protocol.FLAG_SCOPE
    assert bool(burst.flags & protocol.FLAG_ALTERNATE) == (mode == 2)
    assert burst.tag_errors == 0
    tags = burst.tags
    measured = 15 if mode == 0 else channel
    if mode == 2:
        assert list(tags[2:8]) == [channel, 15] * 3
        assert list(tags[42:48]) == [channel, 15] * 3             # the tail keeps the pattern
    else:
        assert set(tags[2:42]) == {measured} and set(tags[42:]) == {measured}
    assert abs(scope.settle_s - 2.0) < 1e-3 and scope.settle_frames > 1000
    assert scope.preroll_frames == 5000 and scope.pause_max_cycles > 0   # 5 ms at the nominal 1000 ns
    volts = burst.codes * 2.5 / 4096
    group = volts[42:][tags[42:] == measured]
    assert len(group) == (32 if mode == 2 else 64)
    assert abs(np.median(group) - 1.25) < 0.004                 # settled near Vmid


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
    with pytest.raises(st.ScopeTestError, match="1.10.0"):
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
    assert big.commands == 2048 - st.DEFAULT_VINF_SAMPLES and any("2048" in n for n in big.notes)
    assert big.tail_frames == st.DEFAULT_VINF_SAMPLES
    alt_big = st.plan_scenario(st.ScopeTestSetup(length=5000, length_unit="samples"), 2)
    assert alt_big.tail_frames == 2 * st.DEFAULT_VINF_SAMPLES and alt_big.commands == 2048 - alt_big.tail_frames
    slow_group = st.plan_scenario(st.ScopeTestSetup(spi_hz=100_000, vinf_samples=1024), 2)
    assert slow_group.vinf_samples < 1024 and any("V_inf samples reduced" in n for n in slow_group.notes)
    nominal = st.ScopeTestSetup(spi_hz=100_000).nominal_period_ns
    assert (2 * slow_group.vinf_samples + 12) * nominal / 1000 + 5000 <= 20000
    assert not st.plan_scenario(st.ScopeTestSetup(vinf_samples=4), 1).ok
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
    assert abs(md["vinf_settle_actual_s"] - 1.0) < 1e-3 and md["vinf_v"] == pytest.approx(run.vinf_v)
    assert md["vinf_n"] == setup.vinf_samples and md["vinf_v"] == pytest.approx(np.median(run.vinf_samples_v))
    assert md["vinf_sd_v"] == pytest.approx(np.std(run.vinf_samples_v, ddof=1)) and md["vinf_sd_v"] > 0
    assert "vinf_vmid_v" in md and abs(md["vinf_drift_v"]) < 0.005
    assert md["vinf_preroll_frames"] > 0 and md["vinf_preroll_ms"] > 4.0 and md["settle_pause_max_us"] > 0
    paths = st.save_run(run)
    folder = Path(paths["folder"])
    assert folder.parent.name == "GUI_Scope_Tests" and folder.parent.parent.name == "TestBoard_7953"
    name = Path(paths["json"]).name
    assert "vmid-switch_A2CH5_spi10000kHz_lag0p5us" in name and name.count(".") == 1
    document = json.loads(Path(paths["json"]).read_text())
    assert document["metadata"]["scenario_slug"] == "vmid-switch"
    rows = Path(paths["csv"]).read_text().strip().splitlines()
    assert len(rows) == 1 + run.n_burst_frames + 2 * setup.vinf_samples
    assert document["vinf_group"]["volts"] and len(document["vinf_group"]["input"]) == 2 * setup.vinf_samples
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
        assert panel.base_median.isVisible() and "SD" in panel.base_median.label.format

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


def test_legacy_18_file_keeps_single_sample_vinf(tmp_path):
    client, _ = rig()
    run = st.run_scenario(client, st.ScopeTestSetup(length=0.1, vinf_s=0.5), 1, board_id="TestBoard_7953",
                          vref=2.5)
    paths = st.save_run(run)
    document = json.loads(Path(paths["json"]).read_text())
    document["info_line"] = document["info_line"].replace("settle_", "hold_")
    document["setup"]["tail_frames"] = 8
    document["setup"].pop("vinf_samples")
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(document))
    again = st.load_run(legacy)
    assert again.scope.legacy_hold and again.vinf_v == pytest.approx(float(again.tail_volts[0]))
    assert again.metadata()["vinf_method"].startswith("legacy")


# ------------------------------------------------- 1.10.0: real SPI clock, long lag, warmup

def test_real_spi_clock():
    # Teensy LPSPI: 240 MHz / d, d = ceil(240 MHz / requested) capped at 257.
    floor = 240e6 / 257
    assert protocol.actual_spi_hz(100_000) == pytest.approx(floor)
    assert protocol.actual_spi_hz(500_000) == pytest.approx(floor)
    assert protocol.actual_spi_hz(2_000_000) == 2_000_000 and protocol.actual_spi_hz(20_000_000) == 20_000_000
    assert protocol.actual_spi_hz(7_000_000) == pytest.approx(240e6 / 35)
    for requested in (100_000, 933_000, 940_000, 1_000_000, 3_300_000, 7_000_000, 13_000_000, 20_000_000):
        sent = protocol.spi_command_hz(requested)
        assert protocol.spi_divider(sent) == protocol.spi_divider(requested)
        assert abs(sent - protocol.actual_spi_hz(requested)) < 1.0
    setup = st.ScopeTestSetup(spi_hz=100_000)
    assert setup.command_spi_hz == protocol.spi_command_hz(100_000)
    assert setup.nominal_period_ns == int(16e9 // setup.command_spi_hz) + 200      # 17133 + 200 ns
    plan = st.plan_scenario(setup, 1)
    assert plan.ok and any("933.85 kHz" in n and "lowest" in n for n in plan.notes)
    assert not any("SPI clock:" in n for n in st.plan_scenario(st.ScopeTestSetup(), 1).notes)


def test_real_clock_in_run_metadata_and_name():
    client, device = rig()
    setup = st.ScopeTestSetup(spi_hz=100_000, length=0.2, vinf_s=0.01, vinf_samples=8)
    run = st.run_scenario(client, setup, 1, board_id="TestBoard_7953", vref=2.5)
    md = run.metadata()
    assert md["spi_clock_hz"] == pytest.approx(240e6 / 257, abs=0.1)
    assert md["spi_clock_requested_hz"] == 100_000 and md["spi_divider"] == 257
    assert md["spi_clock_sent_hz"] == protocol.spi_command_hz(100_000)
    assert "spi933p852kHz" in st.base_name(run)
    paths = st.save_run(run)
    assert st.load_run(paths["json"]).metadata()["spi_clock_hz"] == md["spi_clock_hz"]


def test_format_with_warmup():
    assert protocol.format_scope_command(2, 1, 5, 100, 1000, 200, 0, 8, warmup_frames=20) == \
        "capscope 2 1 5 100 1000 200 0 8 25 20*"
    assert protocol.format_scope_command(2, 1, 5, 100, 1000, 200, 0, 8, 30, 20).endswith(" 30 20*")
    info = protocol.parse_scope_info("# capscope mode=1 commands=40 tail=8 settle_us=5 settle_hi=0 "
                                     "settle_lo=2 warmup=20 park_frames=730 long_lag=1")
    assert info["warmup"] == 20 and info["park_frames"] == 730 and info["long_lag"] == 1


def test_warmup_sets_minimum_park_frames():
    client, _ = rig()
    # A 1 ms lag at a 0 us park: without warmup the park would be 4 frames.
    scope, _, info = client.scope_burst(2, 1, 5, 8, 0, 1_000_000, 0, 4, 25, warmup_frames=50)
    assert scope.warmup_frames == 50 and scope.burst.park_frames >= 50 and scope.long_lag
    assert "long_lag=1" in info
    for bad in (3, 2001):
        with pytest.raises(protocol.NotOkError):
            client.scope_burst(2, 1, 5, 40, 1000, 200, 0, 8, 25, warmup_frames=bad)


def test_long_lag_limits_and_old_firmware():
    client, _ = rig()
    with pytest.raises(protocol.NotOkError):
        client.scope_burst(2, 1, 5, 8, 0, 1_000_001, 0, 4)                 # above 1 ms
    old, _ = rig("1.9.0")
    with pytest.raises(protocol.NotOkError):
        old.scope_burst(2, 1, 5, 8, 0, 200_000, 0, 4)                      # 1.9.0: 100 us limit
    with pytest.raises(protocol.NotOkError):
        old.scope_burst(2, 1, 5, 40, 1000, 200, 0, 8, 25, warmup_frames=20)  # no warmup token
    assert not st.validate_setup(st.ScopeTestSetup(lag_us=1000.0))
    assert st.validate_setup(st.ScopeTestSetup(lag_us=1000.5))
    assert st.validate_setup(st.ScopeTestSetup(warmup_frames=3))


def test_long_lag_plan_and_run():
    setup = st.ScopeTestSetup(lag_us=500.0, length=10.0, vinf_s=0.02, vinf_samples=8)
    assert setup.long_lag
    plan = st.plan_scenario(setup, 2)
    assert plan.ok and plan.commands >= 8 and any("long-lag" in n for n in plan.notes)
    assert not any("educed" in n for n in plan.notes)                      # no masked-time reduction
    client, _ = rig()
    run = st.run_scenario(client, setup, 2, board_id="TestBoard_7953", vref=2.5)
    md = run.metadata()
    assert md["long_lag"] and md["lag_us"] == 500.0 and md["warmup_frames"] == st.DEFAULT_WARMUP_FRAMES
    assert md["park_frames"] >= st.DEFAULT_WARMUP_FRAMES
    assert md["frame_period_measured_ns"] > 500_000


def test_warmup_counts_in_masked_limit():
    setup = st.ScopeTestSetup(lag_us=50.0, warmup_frames=300, length=20.0)
    assert setup.park_effective_us == pytest.approx(300 * setup.nominal_period_ns / 1000)
    plan = st.plan_scenario(setup, 1)
    limit = int((20000 - setup.park_effective_us) * 1000 // setup.nominal_period_ns) - 12
    assert plan.commands == max(limit, 8) and any("warmup" in n for n in plan.notes)


def test_gui_shows_real_spi_clock():
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from captest import gui

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = gui.MainWindow()
    try:
        timing = win.acquisition_controls['capacitance_manual']
        timing.spi_spin.setValue(0.1)
        assert "0.933852 MHz" in timing.actual_label.text()
        timing.spi_spin.setValue(20)
        assert timing.actual_label.text() == "runs at 20 MHz"
        panel = gui.ScopeTestPanel(win) if hasattr(gui, "ScopeTestPanel") else None
        if panel is None:
            from captest.scope_test_panel import ScopeTestPanel
            panel = ScopeTestPanel(win)
        panel.spi_spin.setValue(500)
        assert "933.85 kHz" in panel.spi_actual_label.text()
        assert "933.85 kHz" in panel.plan_label.text() and panel.warmup_spin.value() == 20
        panel.lag_spin.setValue(800)
        assert panel.lag_spin.value() == 800 and "long-lag" in panel.plan_label.text()
    finally:
        win.close()
