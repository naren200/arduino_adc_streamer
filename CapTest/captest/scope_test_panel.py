"""Scope Test tab (TestBoard_7953): settings, scope instructions and countdown on the left,
plots, metadata and scope-CSV comparison in the right-hand workspace. The board work runs as
an ordinary MainWindow job (one job per scenario); see captest/scope_test.py."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

import numpy as np
import pyqtgraph as pg
from PyQt6 import QtCore, QtGui, QtWidgets

from . import scope_test as st
from . import settings as settings_module


class ScopeTestPanel(QtWidgets.QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.runs: List[st.ScopeRun] = []
        self.queue: List[int] = []
        self.countdown_left = 0
        self.running_mode: Optional[int] = None
        self.trace: Optional[st.ScopeTrace] = None
        self.trace_run: Optional[st.ScopeRun] = None
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._build_controls()
        self._build_workspace()
        self.update_plan()

    # ---------------------------------------------------------------------------- left side
    def _build_controls(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QtWidgets.QWidget()
        scroll.setWidget(body)
        layout = QtWidgets.QVBoxLayout(body)

        box = QtWidgets.QGroupBox("Test setup")
        form = QtWidgets.QFormLayout(box)
        self.adc_combo = QtWidgets.QComboBox()
        for adc in settings_module.ADC_NUMBERS:
            self.adc_combo.addItem("ADC %d" % adc, adc)
        self.channel_combo = QtWidgets.QComboBox()
        self.spi_spin = QtWidgets.QDoubleSpinBox()
        self.spi_spin.setRange(st.MIN_SPI_HZ / 1e3, st.MAX_SPI_HZ / 1e3)
        self.spi_spin.setDecimals(0)
        self.spi_spin.setSingleStep(100)
        self.spi_spin.setSuffix(" kHz")
        self.spi_spin.setValue(20000)
        self.spi_actual_label = QtWidgets.QLabel("")
        self.spi_actual_label.setToolTip(
            "The clock the board actually runs: 240 MHz / d, with the Teensy SPI divider d = "
            "ceil(240 MHz / requested), at most 257 (lowest clock 933.85 kHz). It is the clock used "
            "for the plan, the metadata and the file name.")
        spi_row = QtWidgets.QHBoxLayout()
        spi_row.addWidget(self.spi_spin, 1)
        spi_row.addWidget(self.spi_actual_label)
        self.lag_spin = QtWidgets.QDoubleSpinBox()
        self.lag_spin.setRange(0.0, st.MAX_LAG_US)
        self.lag_spin.setDecimals(3)
        self.lag_spin.setSingleStep(0.1)
        self.lag_spin.setSuffix(" us")
        self.lag_spin.setValue(0.2)
        self.fcd_spin = QtWidgets.QSpinBox()
        self.fcd_spin.setRange(0, 1000);self.fcd_spin.setValue(25);self.fcd_spin.setSuffix(" ns")
        self.length_spin = QtWidgets.QDoubleSpinBox()
        self.length_spin.setDecimals(3)
        self.length_unit = QtWidgets.QComboBox()
        self.length_unit.addItem("ms", "ms")
        self.length_unit.addItem("samples", "samples")
        length_row = QtWidgets.QHBoxLayout()
        length_row.addWidget(self.length_spin, 1)
        length_row.addWidget(self.length_unit)
        self.vinf_spin = QtWidgets.QDoubleSpinBox()
        self.vinf_spin.setRange(0.0, st.MAX_VINF_S)
        self.vinf_spin.setDecimals(2)
        self.vinf_spin.setSuffix(" s")
        self.vinf_spin.setValue(5.0)
        self.park_spin = QtWidgets.QSpinBox()
        self.park_spin.setRange(0, st.MAX_PARK_US)
        self.park_spin.setSuffix(" us")
        self.park_spin.setValue(1000)
        self.vinf_samples_spin = QtWidgets.QSpinBox()
        self.vinf_samples_spin.setRange(st.MIN_VINF_SAMPLES, st.MAX_VINF_SAMPLES)
        self.vinf_samples_spin.setSingleStep(64)
        self.vinf_samples_spin.setValue(st.DEFAULT_VINF_SAMPLES)
        self.warmup_spin = QtWidgets.QSpinBox()
        self.warmup_spin.setRange(st.MIN_WARMUP_FRAMES, st.MAX_WARMUP_FRAMES)
        self.warmup_spin.setSuffix(" frames")
        self.warmup_spin.setValue(st.DEFAULT_WARMUP_FRAMES)
        form.addRow("ADC", self.adc_combo)
        form.addRow("Channel", self.channel_combo)
        form.addRow("SPI clock", spi_row)
        form.addRow("Gap between samples", self.lag_spin)
        form.addRow("First-clock delay", self.fcd_spin)
        form.addRow("Burst length", length_row)
        form.addRow("V_inf time", self.vinf_spin)
        form.addRow("Park on Vmid before", self.park_spin)
        form.addRow("Vmid warmup", self.warmup_spin)
        form.addRow("V_inf samples", self.vinf_samples_spin)
        tips = {
            self.spi_spin: "Requested SPI clock for the test (100 kHz - 20 MHz). The board runs 240 MHz / d "
                           "(shown next to it); below 933.85 kHz it runs at 933.85 kHz. Each tab sets its own clock.",
            self.lag_spin: "Extra time between frames (firmware gap_ns, 0-1000 us). Frame period = 16 / SPI clock "
                           "+ lag (+ about 0.58 us of overhead, measured). Above 100 us the firmware runs in "
                           "long-lag mode: interrupts are enabled during each lag wait, so the 20 ms "
                           "masked-time limits do not apply.",
            self.warmup_spin: "Minimum number of Vmid frames in the park before the pattern starts (ADC sampling "
                              "warmup, firmware 1.10.0). The park lasts the park time and at least this many "
                              "frames. In scenario 1 it only lengthens the park.",
            self.length_spin: "Burst length in ms, or in samples of the measured input. Scenario 3 needs two "
                              "frames per channel sample.",
            self.vinf_spin: "After the burst the same pattern keeps running for this time, so the input settles "
                            "to its baseline; then the V_inf samples are recorded.",
            self.park_spin: "Vmid frames before the burst (as in every CapTest burst).",
            self.vinf_samples_spin: "Samples of the measured input recorded after the V_inf time. V_inf is their "
                                    "median and the noise their standard deviation. Scenario 3 records two "
                                    "frames per sample (channel and Vmid).",
        }
        for widget, tip in tips.items():
            widget.setToolTip(tip)
        layout.addWidget(box)

        scen = QtWidgets.QGroupBox("Scenarios (each starts parked on Vmid, input 15)")
        scen_layout = QtWidgets.QVBoxLayout(scen)
        self.scenario_checks = {}
        for mode, scenario in st.SCENARIOS.items():
            check = QtWidgets.QCheckBox(scenario.title)
            check.setChecked(True)
            check.setToolTip(scenario.detail)
            check.toggled.connect(self.update_plan)
            scen_layout.addWidget(check)
            self.scenario_checks[mode] = check
        layout.addWidget(scen)

        self.plan_label = QtWidgets.QLabel("")
        self.plan_label.setWordWrap(True)
        layout.addWidget(self.plan_label)

        buttons = QtWidgets.QHBoxLayout()
        self.start_button = QtWidgets.QPushButton("Start")
        self.start_button.clicked.connect(self.start)
        self.stop_button = QtWidgets.QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        layout.addLayout(buttons)
        self.countdown_label = QtWidgets.QLabel("")
        font = self.countdown_label.font()
        font.setPointSize(font.pointSize() + 6)
        font.setBold(True)
        self.countdown_label.setFont(font)
        self.countdown_label.setWordWrap(True)
        layout.addWidget(self.countdown_label)
        for label in (self.plan_label, self.countdown_label):
            # Long texts wrap instead of widening the column.
            label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
            label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)

        guide = QtWidgets.QGroupBox("Scope instructions")
        guide_layout = QtWidgets.QVBoxLayout(guide)
        self.instructions = QtWidgets.QPlainTextEdit()
        self.instructions.setReadOnly(True)
        self.instructions.setMinimumHeight(260)
        guide_layout.addWidget(self.instructions)
        layout.addWidget(guide, 1)

        files = QtWidgets.QGridLayout()
        self.import_button = QtWidgets.QPushButton("Import scope CSV...")
        self.import_button.clicked.connect(lambda: self.import_scope_csv())
        self.image_button = QtWidgets.QPushButton("Save image...")
        self.image_button.clicked.connect(lambda: self.save_image())
        self.open_run_button = QtWidgets.QPushButton("Open saved run...")
        self.open_run_button.clicked.connect(lambda: self.open_run())
        self.folder_button = QtWidgets.QPushButton("Open results folder")
        self.folder_button.clicked.connect(self.open_folder)
        files.addWidget(self.import_button, 0, 0)
        files.addWidget(self.image_button, 0, 1)
        files.addWidget(self.open_run_button, 1, 0)
        files.addWidget(self.folder_button, 1, 1)
        layout.addLayout(files)

        self.adc_combo.currentIndexChanged.connect(self._adc_changed)
        self.length_unit.currentIndexChanged.connect(self._unit_changed)
        for spin in (self.spi_spin, self.lag_spin, self.length_spin, self.vinf_spin, self.park_spin,
                     self.vinf_samples_spin, self.warmup_spin, self.fcd_spin):
            spin.valueChanged.connect(self.update_plan)
        for spin in (self.spi_spin, self.lag_spin, self.park_spin, self.fcd_spin):
            spin.valueChanged.connect(self._remember_timing)
        self.channel_combo.currentIndexChanged.connect(self.update_plan)
        self.adc_combo.setCurrentIndex(1)
        self._adc_changed()
        self._unit_changed()

    def _adc_changed(self) -> None:
        adc = self.adc_combo.currentData()
        current = self.channel_combo.currentData()
        self.channel_combo.blockSignals(True)
        self.channel_combo.clear()
        for channel in settings_module.routed_channels(adc):
            self.channel_combo.addItem("Channel %d" % channel, channel)
        index = self.channel_combo.findData(current if current is not None else 5)
        self.channel_combo.setCurrentIndex(max(index, 0))
        self.channel_combo.blockSignals(False)
        self.update_plan()

    def _unit_changed(self) -> None:
        self.length_spin.blockSignals(True)
        if self.length_unit.currentData() == "samples":
            self.length_spin.setDecimals(0)
            self.length_spin.setRange(8, 2048)
            self.length_spin.setSingleStep(64)
            self.length_spin.setValue(512)
        else:
            self.length_spin.setDecimals(3)
            self.length_spin.setRange(0.01, 20.0)
            self.length_spin.setSingleStep(0.1)
            self.length_spin.setValue(2.0)
        self.length_spin.blockSignals(False)
        self.update_plan()

    # ---------------------------------------------------------------------------- workspace
    def _build_workspace(self) -> None:
        self.workspace = QtWidgets.QWidget()
        right = QtWidgets.QVBoxLayout(self.workspace)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Run:"))
        self.run_combo = QtWidgets.QComboBox()
        self.run_combo.currentIndexChanged.connect(self.show_selected)
        top.addWidget(self.run_combo, 1)
        right.addLayout(top)

        self.image_area = QtWidgets.QWidget()
        image_layout = QtWidgets.QVBoxLayout(self.image_area)
        image_layout.setContentsMargins(0, 0, 0, 0)
        self.title_label = QtWidgets.QLabel("No scope test yet.")
        self.title_label.setWordWrap(True)
        self.title_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        image_layout.addWidget(self.title_label)
        self.graphs = pg.GraphicsLayoutWidget()
        image_layout.addWidget(self.graphs, 1)
        self.volt_plot = self.graphs.addPlot(row=0, col=0, title="Samples")
        self.volt_plot.setLabel("left", "Voltage", units="V")
        self.volt_plot.setLabel("bottom", "Time from the first burst frame", units="s")
        self.volt_plot.showGrid(x=True, y=True, alpha=0.25)
        self.volt_plot.addLegend()
        self.scope_curve = self.volt_plot.plot(pen=pg.mkPen("#38bdf8", width=1), name="Scope CSV")
        self.other_curve = self.volt_plot.plot(pen=None, symbol="o", symbolSize=4, symbolBrush="#9ca3af",
                                               symbolPen=None, name="Other input (Vmid)")
        self.channel_curve = self.volt_plot.plot(pen=pg.mkPen("#facc15", width=1.5), symbol="o",
                                                 symbolSize=4, symbolBrush="#facc15", symbolPen=None,
                                                 name="Measured input")
        self.vinf_line = pg.InfiniteLine(angle=0, movable=False,
                                         pen=pg.mkPen("#f87171", width=1.5, style=QtCore.Qt.PenStyle.DashLine),
                                         label="V_inf", labelOpts={"position": 0.95, "color": "#f87171"})
        self.volt_plot.addItem(self.vinf_line)
        self.vinf_line.hide()
        self.diff_plot = self.graphs.addPlot(row=1, col=0, title="Difference between adjacent samples")
        self.diff_plot.setLabel("left", "Step", units="V")
        self.diff_plot.setLabel("bottom", "Time of the later sample", units="s")
        self.diff_plot.showGrid(x=True, y=True, alpha=0.25)
        self.diff_plot.setXLink(self.volt_plot)
        self.diff_curve = self.diff_plot.plot(pen=pg.mkPen("#a78bfa", width=1.2), symbol="o", symbolSize=3,
                                              symbolBrush="#a78bfa", symbolPen=None)
        self.base_plot = self.graphs.addPlot(row=2, col=0, title="V_inf: baseline group after the V_inf time")
        self.base_plot.setLabel("left", "Voltage", units="V")
        self.base_plot.setLabel("bottom", "Time from the first V_inf frame", units="s")
        self.base_plot.showGrid(x=True, y=True, alpha=0.25)
        self.base_curve = self.base_plot.plot(pen=pg.mkPen("#facc15", width=1), symbol="o", symbolSize=3,
                                              symbolBrush="#facc15", symbolPen=None)
        self.base_other = self.base_plot.plot(pen=None, symbol="o", symbolSize=3, symbolBrush="#9ca3af",
                                              symbolPen=None)
        dash = QtCore.Qt.PenStyle.DashLine
        self.base_median = pg.InfiniteLine(angle=0, movable=False, pen=pg.mkPen("#f87171", width=1.5),
                                           label="median", labelOpts={"position": 0.95, "color": "#f87171"})
        self.base_sd = [pg.InfiniteLine(angle=0, movable=False, pen=pg.mkPen("#f87171", width=1, style=dash))
                        for _ in range(2)]
        for line in (self.base_median, *self.base_sd):
            self.base_plot.addItem(line)
            line.hide()
        self.graphs.ci.layout.setRowStretchFactor(0, 3)
        self.graphs.ci.layout.setRowStretchFactor(1, 2)
        self.graphs.ci.layout.setRowStretchFactor(2, 2)
        right.addWidget(self.image_area, 3)

        scope_row = QtWidgets.QHBoxLayout()
        scope_row.addWidget(QtWidgets.QLabel("Scope channel"))
        self.trace_channel = QtWidgets.QComboBox()
        self.trace_channel.currentIndexChanged.connect(self._draw_trace)
        scope_row.addWidget(self.trace_channel)
        scope_row.addWidget(QtWidgets.QLabel("time shift"))
        self.shift_spin = QtWidgets.QDoubleSpinBox()
        self.shift_spin.setRange(-1e6, 1e6)
        self.shift_spin.setDecimals(4)
        self.shift_spin.setSuffix(" us")
        self.shift_spin.setToolTip("Scope time = ADC sample time + shift.")
        self.shift_spin.valueChanged.connect(self._draw_trace)
        scope_row.addWidget(self.shift_spin)
        scope_row.addWidget(QtWidgets.QLabel("offset"))
        self.offset_spin = QtWidgets.QDoubleSpinBox()
        self.offset_spin.setRange(-2000, 2000)
        self.offset_spin.setDecimals(2)
        self.offset_spin.setSuffix(" mV")
        self.offset_spin.setToolTip("Subtracted from the scope trace before drawing (0 = as measured).")
        self.offset_spin.valueChanged.connect(self._draw_trace)
        scope_row.addWidget(self.offset_spin)
        self.align_button = QtWidgets.QPushButton("Auto align")
        self.align_button.clicked.connect(self.auto_align)
        scope_row.addWidget(self.align_button)
        self.save_compare_button = QtWidgets.QPushButton("Save comparison CSV")
        self.save_compare_button.clicked.connect(lambda: self.save_comparison())
        scope_row.addWidget(self.save_compare_button)
        scope_row.addStretch()
        right.addLayout(scope_row)
        self.align_label = QtWidgets.QLabel("No scope CSV imported.")
        self.align_label.setWordWrap(True)
        right.addWidget(self.align_label)

        self.metadata_view = QtWidgets.QPlainTextEdit()
        self.metadata_view.setReadOnly(True)
        right.addWidget(self.metadata_view, 1)
        self.refresh_state()

    # ------------------------------------------------------------------------------- setup
    def setup(self) -> st.ScopeTestSetup:
        return st.ScopeTestSetup(
            adc=int(self.adc_combo.currentData()), channel=int(self.channel_combo.currentData() or 0),
            spi_hz=int(round(self.spi_spin.value() * 1000)), lag_us=float(self.lag_spin.value()),
            length=float(self.length_spin.value()), length_unit=self.length_unit.currentData(),
            vinf_s=float(self.vinf_spin.value()), park_us=int(self.park_spin.value()),
            vinf_samples=int(self.vinf_samples_spin.value()), warmup_frames=int(self.warmup_spin.value()),
            first_clock_delay_ns=int(self.fcd_spin.value()))

    def selected_modes(self) -> List[int]:
        return [mode for mode, check in self.scenario_checks.items() if check.isChecked()]

    def apply_settings(self, settings) -> None:
        saved = settings.acquisition_timing.get('scope_test', {})
        for widget, key, default, scale in ((self.spi_spin, 'spi_clock_hz', 20_000_000, 1000),
                (self.lag_spin, 'gap_ns', 200, 1000), (self.park_spin, 'park_us', 1000, 1),
                (self.fcd_spin, 'first_clock_delay_ns', 25, 1)):
            widget.blockSignals(True);widget.setValue(saved.get(key, default) / scale if scale != 1 else int(saved.get(key, default)));widget.blockSignals(False)
        self.update_plan()

    def _remember_timing(self, *_):
        setup = self.setup()
        self.window.settings.acquisition_timing['scope_test'] = dict(spi_clock_hz=setup.spi_hz,
            gap_ns=setup.gap_ns, park_us=setup.park_us, first_clock_delay_ns=setup.first_clock_delay_ns)

    def update_plan(self) -> None:
        if self.channel_combo.currentData() is None:
            return
        setup = self.setup()
        actual = setup.actual_spi_hz
        exact = abs(actual - setup.spi_hz) <= 1e-3 * setup.spi_hz
        self.spi_actual_label.setText("runs at %s" % st.format_hz(actual))
        self.spi_actual_label.setStyleSheet("" if exact else "color: #b35900; font-weight: bold;")
        plans = [st.plan_scenario(setup, mode) for mode in self.selected_modes()]
        # Notes shared by every scenario (SPI clock, long-lag mode) are shown once, at the top.
        common = [n for n in plans[0].notes if all(n in p.notes for p in plans)] if plans else []
        lines = list(common)
        for plan in plans:
            lines.append("%s: %d frames, %d samples, about %s, channel %.1f kSa/s%s" % (
                plan.scenario.title, plan.commands, plan.channel_samples, st.format_time(plan.duration_s),
                plan.channel_rate_hz / 1e3, "" if plan.ok else " - NOT POSSIBLE"))
            lines.extend("   " + note for note in plan.notes if note not in common)
        if not plans:
            lines.append("Select at least one scenario.")
        self.plan_label.setText("\n".join(lines))
        self.instructions.setPlainText(st.instructions_text(setup, plans))
        self.refresh_state()

    # ------------------------------------------------------------------------------- state
    def is_active(self) -> bool:
        """A countdown or a scenario of this tab is in progress."""
        return self._timer.isActive() or self.running_mode is not None

    def _board_ready(self) -> bool:
        w = self.window
        busy = w.worker is not None and w.worker.isRunning()
        return bool(w.session is not None and w.firmware_is_ready() and not busy and not w.is_force_busy())

    def refresh_state(self, _ready=None) -> None:
        if not hasattr(self, "align_button"):        # still building the widgets
            return
        active = self.is_active()
        plans_ok = bool(self.selected_modes()) and all(
            st.plan_scenario(self.setup(), m).ok for m in self.selected_modes()) \
            if self.channel_combo.currentData() is not None else False
        self.start_button.setEnabled(not active and plans_ok and self._board_ready())
        self.stop_button.setEnabled(active)
        for widget in (self.adc_combo, self.channel_combo, self.spi_spin, self.lag_spin, self.length_spin,
                       self.length_unit, self.vinf_spin, self.park_spin, self.vinf_samples_spin,
                       self.warmup_spin, self.fcd_spin, *self.scenario_checks.values(), self.open_run_button):
            widget.setEnabled(not active and not (self.window.worker is not None and self.window.worker.isRunning())
                              and not self.window.is_force_busy())
        run = self.current_run()
        self.import_button.setEnabled(run is not None)
        self.image_button.setEnabled(run is not None)
        has_trace = self.trace is not None and run is not None
        for widget in (self.align_button, self.save_compare_button, self.shift_spin, self.offset_spin,
                       self.trace_channel):
            widget.setEnabled(has_trace)

    # ------------------------------------------------------------------------------- run
    def start(self) -> bool:
        if self.window.driver.id == "TestBoard_7953" and not self.window.connected_arrays.ready(
                [(self.setup().adc, self.setup().channel)]):
            return False
        if self.is_active() or not self._board_ready():
            return False
        modes = self.selected_modes()
        setup = self.setup()
        bad = [p for p in (st.plan_scenario(setup, m) for m in modes) if not p.ok]
        if not modes or bad:
            self.countdown_label.setText("Cannot start: " + ("; ".join(bad[0].notes) if bad else "no scenario"))
            return False
        version = getattr(getattr(self.window.firmware, "status", None), "version", "")
        if st.firmware_version_tuple(version) < (1, 8, 0):
            self.countdown_label.setText("The scope test needs CapTest firmware 1.8.0 (the board runs %s). "
                                         "Use 'Flash test firmware'." % (version or "unknown"))
            return False
        self.queue = list(modes)
        self._begin_countdown()
        return True

    def _begin_countdown(self) -> None:
        self.countdown_left = st.COUNTDOWN_S
        self._show_countdown()
        self._timer.start()
        self.refresh_state()

    def _show_countdown(self) -> None:
        mode = self.queue[0]
        self.countdown_label.setText("Arm the scope (SINGLE). %s starts in %d s ..."
                                     % (st.SCENARIOS[mode].title, self.countdown_left))

    def _tick(self) -> None:
        self.countdown_left -= 1
        if self.countdown_left > 0:
            self._show_countdown()
            return
        self._timer.stop()
        self._launch(self.queue.pop(0))

    def _launch(self, mode: int) -> None:
        setup = self.setup()
        w = self.window
        board_id = w.driver.id
        vref = float(w.settings.vref)
        try:
            r_bias = float(w.settings.r_bias(setup.adc, setup.channel))
        except (KeyError, ValueError, TypeError):
            r_bias = None

        def job(session):
            run = st.run_scenario(session.client, setup, mode, board_id=board_id, vref=vref,
                                  r_bias_ohm=r_bias, should_stop=session.should_stop,
                                  log=session.on_log)
            run.array_labels = dict(w.settings.array_labels)
            st.save_run(run)
            return run

        self.running_mode = mode
        self.countdown_label.setText("Running %s (burst, then the same pattern for %g s and the V_inf samples) ..."
                                     % (st.SCENARIOS[mode].title, setup.vinf_s))
        if not w.start_job(job, acquisition='scope_test'):
            self.running_mode = None
            self.queue = []
            self.countdown_label.setText("Could not start: the board is busy or not ready.")
        self.refresh_state()

    def stop(self) -> None:
        self.queue = []
        if self._timer.isActive():
            self._timer.stop()
            self.countdown_label.setText("Stopped before the start.")
        elif self.running_mode is not None:
            self.window.stop_job()
            self.countdown_label.setText("Stopping (the settling run is cancelled, the board parks on Vmid) ...")
        self.refresh_state()

    def owns_job(self) -> bool:
        return self.running_mode is not None

    def job_finished(self, value, error: str) -> None:
        """Called by MainWindow.on_job_finished for the jobs this tab started."""
        mode, self.running_mode = self.running_mode, None
        if isinstance(value, st.ScopeRun):
            self.add_run(value)
            where = value.paths.get("folder", "")
            self.countdown_label.setText("%s done: V_inf %.4f V. Saved in %s"
                                         % (value.scenario.title, value.vinf_v, where))
        else:
            self.queue = []
            title = st.SCENARIOS[mode].title if mode is not None else "Scope test"
            self.countdown_label.setText("%s did not complete: %s" % (title, error or "stopped"))
        if self.queue:
            self._begin_countdown()
        self.refresh_state()

    # ---------------------------------------------------------------------------- display
    def add_run(self, run: st.ScopeRun) -> None:
        self.runs.append(run)
        self.run_combo.addItem("%s  %s  ADC%d:%d" % (run.started.strftime("%H:%M:%S"), run.scenario.title,
                                                     run.setup.adc, run.measured_input))
        self.run_combo.setCurrentIndex(self.run_combo.count() - 1)

    def current_run(self) -> Optional[st.ScopeRun]:
        index = self.run_combo.currentIndex() if hasattr(self, "run_combo") else -1
        return self.runs[index] if 0 <= index < len(self.runs) else None

    def show_selected(self) -> None:
        run = self.current_run()
        if run is None:
            return
        self.title_label.setText(run.summary())
        measured = run.is_measured
        self.channel_curve.setData(run.channel_times_s, run.channel_volts)
        self.other_curve.setData(run.times_s[~measured], run.volts[~measured])
        self.diff_curve.setData(run.diff_times_s, run.diffs_v)
        self.vinf_line.setValue(run.vinf_v)
        self.vinf_line.label.setFormat("V_inf %.4f V (median after %.2f s)" % (run.vinf_v, run.scope.settle_s))
        self.vinf_line.show()
        tail_measured = run.tail_is_measured
        self.base_curve.setData(run.tail_times_s[tail_measured], run.tail_volts[tail_measured])
        self.base_other.setData(run.tail_times_s[~tail_measured], run.tail_volts[~tail_measured])
        sd = run.vinf_sd_v
        self.base_median.setValue(run.vinf_v)
        self.base_median.label.setFormat("median %.4f V, SD %.2f mV, n %d" % (
            run.vinf_v, sd * 1e3, len(run.vinf_samples_v)))
        self.base_median.show()
        for line, sign in zip(self.base_sd, (1, -1)):
            if sd == sd:
                line.setValue(run.vinf_v + sign * sd)
                line.show()
            else:
                line.hide()
        if run.mode == 2:
            # Show the channel's baseline; the Vmid readings would set the range.
            values = run.vinf_samples_v
            if len(values):
                pad = max(4 * (sd if sd == sd else 0.0), 0.002)
                self.base_plot.setYRange(float(values.min()) - pad, float(values.max()) + pad)
        self.volt_plot.setTitle("%s - ADC%d input %d" % (run.scenario.title, run.setup.adc, run.measured_input))
        md = run.metadata()
        lines = []
        for name, value in md.items():
            if name == "scope_recommendations":
                lines.append("recommended scope parameters:")
                lines.extend("   %s: %s" % item for item in value.items())
            elif isinstance(value, float):
                lines.append("%s: %.6g" % (name, value))
            elif isinstance(value, list) and value and isinstance(value[0], float):
                lines.append("%s: %s" % (name, ", ".join("%.4f" % v for v in value)))
            else:
                lines.append("%s: %s" % (name, value))
        if run.paths:
            lines.append("files: %s.json / .csv" % run.paths.get("stem", ""))
        self.metadata_view.setPlainText("\n".join(lines))
        if self.trace is not None and self.trace_run is not run:
            self.align_label.setText("The imported scope CSV belongs to another run; import one for this run.")
            self.scope_curve.setData([], [])
        else:
            self._draw_trace()
        self.volt_plot.enableAutoRange()
        self.diff_plot.enableAutoRange()
        self.base_plot.enableAutoRange(axis="x")
        if run.mode != 2:
            self.base_plot.enableAutoRange(axis="y")
        self.refresh_state()

    # ------------------------------------------------------------------------------- scope
    def import_scope_csv(self, path=None) -> bool:
        run = self.current_run()
        if run is None:
            return False
        if path is None:
            start = run.paths.get("folder", str(settings_module.results_dir(self.window.driver.id)))
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import scope CSV", start,
                                                            "CSV files (*.csv);;All files (*)")
        if not path:
            return False
        try:
            trace = st.load_scope_csv(path)
        except (OSError, st.ScopeTestError) as exc:
            self.align_label.setText("Could not read %s: %s" % (path, exc))
            return False
        self.trace, self.trace_run = trace, run
        self.trace_channel.blockSignals(True)
        self.trace_channel.clear()
        for name in trace.names:
            self.trace_channel.addItem(name, name)
        self.trace_channel.blockSignals(False)
        self.offset_spin.blockSignals(True)
        self.offset_spin.setValue(0.0)
        self.offset_spin.blockSignals(False)
        self.refresh_state()
        if not self.auto_align():
            self._draw_trace()
        return True

    def _trace_values(self):
        name = self.trace_channel.currentData()
        if self.trace is None or name is None:
            return None, None
        return self.trace.t_s, self.trace.channels[name]

    def auto_align(self) -> bool:
        run = self.current_run()
        t, v = self._trace_values()
        if run is None or t is None:
            return False
        try:
            result = st.align(t, v, run.channel_times_s, run.channel_volts)
        except st.ScopeTestError as exc:
            self.align_label.setText("Auto align failed: %s. Set the time shift by hand." % exc)
            return False
        self.shift_spin.blockSignals(True)
        self.shift_spin.setValue(result.shift_s * 1e6)
        self.shift_spin.blockSignals(False)
        self._draw_trace()
        return True

    def _draw_trace(self) -> None:
        run = self.current_run()
        t, v = self._trace_values()
        if run is None or t is None or self.trace_run is not run:
            self.scope_curve.setData([], [])
            return
        shift = self.shift_spin.value() * 1e-6
        offset = self.offset_spin.value() * 1e-3
        step = max(1, len(t) // 200_000)
        self.scope_curve.setData(t[::step] - shift, v[::step] - offset)
        _, adc, scope = st.compare(t, v, run.channel_times_s, run.channel_volts, shift)
        if len(adc):
            diff = scope - offset - adc
            self.align_label.setText(
                "%s, %s: %d samples inside the trace. Scope minus ADC after the shift and offset: median "
                "%.1f mV, median |difference - median| %.1f mV. Shift %.4f us." % (
                    self.trace.source, self.trace_channel.currentData(), len(adc), np.median(diff) * 1e3,
                    np.median(np.abs(diff - np.median(diff))) * 1e3, shift * 1e6))
        else:
            self.align_label.setText("No ADC sample falls inside the scope trace at this shift.")

    def save_comparison(self, path=None) -> Optional[str]:
        run = self.current_run()
        name = self.trace_channel.currentData()
        if run is None or self.trace is None or name is None or self.trace_run is not run:
            return None
        if path is None:
            stem = run.paths.get("stem") or str(st.output_dir(run.board_id, run.started) / st.base_name(run))
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save comparison CSV",
                                                            stem + "_scope_compare.csv", "CSV (*.csv)")
        if not path:
            return None
        Path(path).write_text(st.comparison_csv_text(run, self.trace, name, self.shift_spin.value() * 1e-6,
                                                     self.offset_spin.value() * 1e-3), encoding="utf-8")
        self.align_label.setText(self.align_label.text() + "  Saved " + str(path))
        return str(path)

    # ------------------------------------------------------------------------------- files
    def save_image(self, path=None) -> Optional[str]:
        run = self.current_run()
        if run is None:
            return None
        if path is None:
            stem = run.paths.get("stem") or str(st.output_dir(run.board_id, run.started) / st.base_name(run))
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save image", stem + ".png",
                                                            "PNG image (*.png)")
        if not path:
            return None
        if not self.image_area.grab().save(str(path)):
            self.countdown_label.setText("The image could not be written to %s." % path)
            return None
        self.countdown_label.setText("Image saved: %s" % path)
        return str(path)

    def open_run(self, path=None) -> bool:
        if path is None:
            start = str(settings_module.results_dir(self.window.driver.id) / st.SUBFOLDER)
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open saved scope test", start,
                                                            "Scope test (*.json)")
        if not path:
            return False
        try:
            run = st.load_run(path)
        except (OSError, ValueError, KeyError, st.ScopeTestError, Exception) as exc:
            self.countdown_label.setText("Could not open %s: %s" % (path, exc))
            return False
        self.add_run(run)
        return True

    def open_folder(self) -> None:
        run = self.current_run()
        folder = Path(run.paths["folder"]) if run is not None and run.paths else \
            settings_module.results_dir(self.window.driver.id) / st.SUBFOLDER
        folder.mkdir(parents=True, exist_ok=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(folder)))

    def shutdown(self) -> None:
        self._timer.stop()
        self.queue = []
