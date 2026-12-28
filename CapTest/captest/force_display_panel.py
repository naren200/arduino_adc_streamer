"""Six live force plots, separate from the guided calibration workflow."""
from __future__ import annotations

from .result_files import open_result_file

from pathlib import Path
import threading

import numpy as np
from PyQt6 import QtCore, QtWidgets
import pyqtgraph as pg

from . import force_display as fd, force_evidence, force_sources, settings as settings_module
from .force_calibration_panel import AnalysisWorker
from . import force_controls, force_display_timing as rate_timing, protocol, saved_drift
from .force_startup import StartupSettings,SessionDriftFits,MIN_DRIFT_FIT_S,MAX_DRIFT_FIT_S
from .link import VirtualClock
from . import display_rl, display_baseline


class DisplayWorker(QtCore.QThread):
    frame_ready = QtCore.pyqtSignal(object)
    status = QtCore.pyqtSignal(str)
    done = QtCore.pyqtSignal(str)

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self.stop_requested = threading.Event()
        link = getattr(getattr(getattr(session, 'capture', None), 'client', None), 'link', None)
        clock = getattr(getattr(link, 'device', None), 'clock', None)
        self.fast_virtual_fit = getattr(session, 'mode', '') in ('drift_fit','calc_vinf') and isinstance(clock, VirtualClock)

    def run(self):
        error = ""
        last_frame = None
        last_status = None
        try:
            self.session.start()
            cfg = self.session.capture.config
            self.status.emit("Recording: scanning %d routes, streaming %d. Force is relative to Start." %
                             (len(cfg.routes), len(cfg.wire_routes)))
            while not self.stop_requested.is_set():
                running = self.session.tick()
                if hasattr(self.session,"status") and self.session.status!=last_status:
                    last_status=self.session.status;self.status.emit(last_status)
                if self.session.frame is not last_frame:
                    last_frame = self.session.frame
                    self.frame_ready.emit(last_frame)
                if not running:
                    break
                # The hardware may deliver one chunk per sweep (~5,000/s at
                # 50 us added lag). Sleeping after every 32 chunks builds a
                # receive backlog, especially with Windows sleep granularity.
                # Capture.poll blocks for data and bounds each work slice.
                if self.session.simulated and not self.fast_virtual_fit:
                    self.msleep(2)  # the virtual device otherwise runs without a clock limit
                else:
                    self.yieldCurrentThread()
        except Exception as exc:
            error = "%s: %s" % (type(exc).__name__, exc)
            self.session.error = error
        finally:
            self.status.emit("Stopping capture, then calculating the drift fit and saving..."
                if getattr(self.session, 'mode', '') == 'drift_fit' else "Stopping and saving the recording...")
            try:
                self.session.finish()
                self.frame_ready.emit(self.session.frame)
            except Exception as exc:
                error = (error + "; " if error else "") + "Save/cleanup: " + str(exc)
            self.done.emit(error or self.session.error)


class ForceDisplayPanel(QtWidgets.QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.worker = None
        self.operation_worker = None
        self.run_session = None
        self.parameters = None
        self.frame = None
        self.opened_path = None
        self.opened_body = None
        self._last_sampling = None
        self._rates_session = None
        self._plot_label_key = None
        self._operation_completed = None
        self.drift_fits=SessionDriftFits()
        self.saved_drift_fits=saved_drift.SavedDriftFits(
            settings_module.results_dir(self.window.driver.id)/"force_display")
        self.vinf_store=display_baseline.BaselineStore(settings_module.results_dir(self.window.driver.id)/"force_display"/"vinf_latest.json")
        self._build()
        self._load_groups()
        self.method_combo.currentTextChanged.connect(self._method_changed)
        self.gate_spin.valueChanged.connect(self._gate_changed)
        self.center_gate_spin.valueChanged.connect(self._gate_changed)
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._idle_refresh)
        self._timer.start(1000)
        self.refresh_state()

    def _build(self):
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0,0,0,0)
        self.controls_scroll = QtWidgets.QScrollArea()
        self.controls_scroll.setWidgetResizable(True)
        self.controls_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        controls=QtWidgets.QWidget()
        self.controls_scroll.setWidget(controls);outer.addWidget(self.controls_scroll)
        layout = QtWidgets.QVBoxLayout(controls)
        layout.setContentsMargins(5, 5, 5, 5)
        force_controls.install(self,layout,"display")
        form = QtWidgets.QFormLayout()
        self.array_combo = QtWidgets.QComboBox()
        self.pzt_combo = QtWidgets.QComboBox()
        form.addRow("Array", self.array_combo)
        form.addRow("PZT package", self.pzt_combo)
        layout.addLayout(form)
        saved = self.window.settings.force_views.get('display', {})
        self._v2_schedule = {k: saved.get(k, v) for k, v in
            dict(spi_clock_hz=20_000_000, gap_ns=200, first_clock_delay_ns=25).items()}
        self.rate_spin = QtWidgets.QDoubleSpinBox()
        self.rate_spin.setDecimals(3)
        self.rate_spin.setRange(rate_timing.MIN_RATE_HZ / 1e3, rate_timing.MAX_RATE_HZ / 1e3)
        self.rate_spin.setSingleStep(.1); self.rate_spin.setSuffix(' kHz')
        self.rate_spin.setValue(saved.get('sampling_rate_hz', rate_timing.DEFAULT_RATE_HZ) / 1e3)
        self.spi_spin = QtWidgets.QDoubleSpinBox()
        self.spi_spin.setDecimals(6)
        lo, hi, _ = self.window.driver.spi_range
        self.spi_spin.setRange(lo / 1e6, hi / 1e6); self.spi_spin.setSuffix(' MHz')
        self.spi_spin.setValue(self._v2_schedule['spi_clock_hz'] / 1e6)
        self.spi_actual_label = QtWidgets.QLabel('runs at %.6g MHz' % (protocol.actual_spi_hz(
            self._v2_schedule['spi_clock_hz']) / 1e6))
        spi_row = QtWidgets.QHBoxLayout();spi_row.addWidget(self.spi_spin);spi_row.addWidget(self.spi_actual_label)
        self.gap_spin = QtWidgets.QSpinBox();self.gap_spin.setRange(0, 100_000);self.gap_spin.setSuffix(' ns gap')
        self.first_clock_spin = QtWidgets.QSpinBox();self.first_clock_spin.setRange(0, 1000)
        self.first_clock_spin.setSuffix(' ns first-clock delay')
        self.gap_spin.setValue(self._v2_schedule['gap_ns'])
        self.first_clock_spin.setValue(self._v2_schedule['first_clock_delay_ns'])
        advanced = QtWidgets.QHBoxLayout();advanced.addWidget(self.gap_spin);advanced.addWidget(self.first_clock_spin)
        timing_form = QtWidgets.QFormLayout()
        timing_form.addRow('Sampling rate per route', self.rate_spin)
        timing_form.addRow('SPI clock', spi_row);timing_form.addRow('Advanced', advanced)
        layout.addLayout(timing_form)
        self.timing_label = QtWidgets.QLabel();self.timing_label.setWordWrap(True)
        self.timing_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.timing_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        layout.addWidget(self.timing_label)
        for widget in (self.rate_spin, self.spi_spin, self.gap_spin, self.first_clock_spin):
            widget.valueChanged.connect(self._timing_changed)
        self.source_label = QtWidgets.QLabel("Load the full force-input file used for calibration.")
        self.source_label.setWordWrap(True); layout.addWidget(self.source_label)
        self.load_button = QtWidgets.QPushButton("Load force inputs...")
        self.load_button.setToolTip("Load the full force_inputs_*.json file used for calibration, not the compact SensorParams export.")
        self.load_button.clicked.connect(lambda: self.load_inputs())
        layout.addWidget(self.load_button)
        self.file_error_label = QtWidgets.QLabel()
        self.file_error_label.setWordWrap(True)
        self.file_error_label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.file_error_label.setStyleSheet("color: #dc5149;")
        self.file_error_label.setVisible(False)
        layout.addWidget(self.file_error_label)
        self.latest_button = QtWidgets.QPushButton("Use latest measurements")
        self.latest_button.clicked.connect(self.use_latest_measurements)
        layout.addWidget(self.latest_button)
        self.measurement_label = QtWidgets.QLabel()
        self.measurement_label.setWordWrap(True)
        layout.addWidget(self.measurement_label)
        self.gain_label = QtWidgets.QLabel(); self.gain_label.setWordWrap(True)
        self.correction_label = QtWidgets.QLabel(); self.correction_label.setWordWrap(True)
        self.scan_label = QtWidgets.QLabel(); self.scan_label.setWordWrap(True)
        for widget in (self.gain_label, self.correction_label, self.scan_label): layout.addWidget(widget)
        include_row=QtWidgets.QHBoxLayout();include_row.addWidget(QtWidgets.QLabel('Include sensors:'));self.include_checks={}
        for position in ('B','L','C','R','T'):
            check=QtWidgets.QCheckBox(position);check.setChecked(True)
            check.setToolTip('Include this sensor when it has a usable fit and settled V_inf. Partial totals are not rescaled.')
            check.toggled.connect(self._included_changed);self.include_checks[position]=check;include_row.addWidget(check)
        layout.addLayout(include_row)
        self.rl_box=QtWidgets.QGroupBox('Sensor leakage R_l')
        rl_form=QtWidgets.QGridLayout(self.rl_box);self.rl_spins={};self.rl_labels={};self.rl_resets={}
        for i, position in enumerate(('B','L','C','R','T')):
            spin=QtWidgets.QDoubleSpinBox();spin.setRange(.001,1e9);spin.setDecimals(6);spin.setSuffix(' GOhm')
            label=QtWidgets.QLabel();label.setWordWrap(True)
            reset=QtWidgets.QPushButton('From fit');reset.clicked.connect(lambda _=False,p=position:self._reset_rl(p))
            spin.valueChanged.connect(self._rl_changed)
            self.rl_spins[position]=spin;self.rl_labels[position]=label;self.rl_resets[position]=reset
            rl_form.addWidget(QtWidgets.QLabel(position),i,0);rl_form.addWidget(spin,i,1)
            rl_form.addWidget(reset,i,2);rl_form.addWidget(label,i,3)
        reset_all=QtWidgets.QPushButton('All from fit');reset_all.clicked.connect(lambda:self._reset_rl())
        rl_form.addWidget(reset_all,5,0,1,3);layout.addWidget(self.rl_box)
        self.v1_leak_label=QtWidgets.QLabel();self.v1_leak_label.setWordWrap(True);layout.addWidget(self.v1_leak_label)
        self.reuse_drift_check=QtWidgets.QCheckBox('Use saved drift fit')
        self.reuse_drift_check.setChecked(self.window.settings.force_views.get('display',{}).get('reuse_saved_drift',True))
        self.reuse_drift_check.setToolTip('Reuse the latest valid matching fit from disk; its age and source are shown. Physical drift may have changed.')
        self.reuse_drift_check.toggled.connect(self._reuse_drift_changed)
        layout.addWidget(self.reuse_drift_check)
        self.saved_fit_label=QtWidgets.QLabel();self.saved_fit_label.setWordWrap(True)
        self.saved_fit_label.setStyleSheet('color: #b35900;')
        layout.addWidget(self.saved_fit_label)
        self.calc_vinf_button=QtWidgets.QPushButton('Calc V_inf')
        self.calc_vinf_button.clicked.connect(lambda:self.start(mode='calc_vinf'));layout.addWidget(self.calc_vinf_button)
        self.vinf_label=QtWidgets.QLabel('Calculate V_inf first');self.vinf_label.setWordWrap(True);layout.addWidget(self.vinf_label)
        self.vinf_report_label=QtWidgets.QLabel();self.vinf_report_label.setWordWrap(True);layout.addWidget(self.vinf_report_label)
        self.settling_box=QtWidgets.QGroupBox('V_inf settling (provisional hardware defaults)')
        settling_form=QtWidgets.QFormLayout(self.settling_box);self.settling_spins={}
        defaults=display_baseline.SettlingSettings()
        saved_settling=self.window.settings.force_views.get('display',{}).get('settling',{})
        for key,label,suffix in [('window_s','Window',' s'),('averaging_s','Average after settling',' s'),
                ('minimum_change_lsb','Window change floor',' LSB'),('maximum_slope_lsb_per_s','Maximum slope',' LSB/s'),
                ('timeout_s','Timeout',' s'),('margin','Restart margin',''),('consistency_lsb','Restart tolerance',' LSB')]:
            spin=QtWidgets.QDoubleSpinBox();spin.setDecimals(3);spin.setRange(.001,3600.)
            spin.setValue(saved_settling.get(key,getattr(defaults,key)));spin.setSuffix(suffix)
            spin.valueChanged.connect(self._settling_changed);self.settling_spins[key]=spin;settling_form.addRow(label,spin)
        layout.addWidget(self.settling_box)
        self.fit_drift_button=QtWidgets.QPushButton('Fit drift')
        self.fit_duration_spin=QtWidgets.QSpinBox()
        self.fit_duration_spin.setRange(MIN_DRIFT_FIT_S,MAX_DRIFT_FIT_S)
        saved=self.window.settings.force_views.get('display',{})
        self.fit_duration_spin.setValue(saved.get('fit_duration_s',int(StartupSettings().fit_duration_s)))
        self.fit_duration_spin.setSuffix(' s')
        self.fit_drift_button.clicked.connect(lambda:self.start(mode='drift_fit'))
        fit_form=QtWidgets.QFormLayout();fit_form.addRow(self.fit_drift_button,self.fit_duration_spin)
        layout.addLayout(fit_form)
        self.fit_report_label=QtWidgets.QLabel();self.fit_report_label.setWordWrap(True);layout.addWidget(self.fit_report_label)
        self.fit_report_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.drift_check=QtWidgets.QCheckBox('Drift correction')
        self.drift_check.setChecked(False);self.drift_check.setEnabled(False)
        self.drift_check.setToolTip('No session Fit drift measurement attached')
        self.drift_check.toggled.connect(self._drift_view_changed)
        layout.addWidget(self.drift_check)
        buttons = QtWidgets.QHBoxLayout()
        self.start_button = QtWidgets.QPushButton("Start")
        self.stop_button = QtWidgets.QPushButton("Stop")
        self.start_button.clicked.connect(lambda: self.start())
        self.stop_button.clicked.connect(self.request_stop)
        buttons.addWidget(self.start_button); buttons.addWidget(self.stop_button); layout.addLayout(buttons)
        self.save_button = QtWidgets.QPushButton("Save display...")
        self.save_button.setToolTip("After Stop, save a portable recording with raw data, parameters, CSV and graph PNG.")
        self.open_button = QtWidgets.QPushButton("Open recording...")
        self.save_button.clicked.connect(lambda: self.save_display())
        self.open_button.clicked.connect(lambda: self.open_recording())
        layout.addWidget(self.save_button); layout.addWidget(self.open_button)
        self.follow_check = QtWidgets.QCheckBox("Follow live")
        self.follow_check.setChecked(True)
        self.history_spin = QtWidgets.QSpinBox()
        self.history_spin.setRange(0, 3600); self.history_spin.setSuffix(" s")
        self.history_spin.setSpecialValueText("Whole recording")
        self.history_spin.setValue(0)
        self.history_spin.setToolTip("Display history only. All samples are retained in the recording; 0 shows the whole run.")
        self.history_spin.valueChanged.connect(lambda: self._draw(self.frame))
        layout.addWidget(self.follow_check)
        view_form = QtWidgets.QFormLayout();view_form.addRow("Visible history",self.history_spin);layout.addLayout(view_form)
        note = QtWidgets.QLabel("Start defines relative zero; it does not measure unloaded drift or absolute force. "
            "The five channel traces are contributions using the same package gain. "
            "Recordings are saved automatically when stopped; Save display also adds a graph image.")
        note.setWordWrap(True);layout.addWidget(note)
        layout.addStretch()
        self.workspace = QtWidgets.QWidget()
        right = QtWidgets.QVBoxLayout(self.workspace)
        self.status_label = QtWidgets.QLabel("Select an Array/PZT package and press Start.")
        self.status_label.setWordWrap(True);right.addWidget(self.status_label)
        self.context_label = QtWidgets.QLabel("");self.context_label.setWordWrap(True);right.addWidget(self.context_label)
        self.quality_label = QtWidgets.QLabel("");self.quality_label.setWordWrap(True);right.addWidget(self.quality_label)
        for label in (self.source_label,self.file_error_label,self.measurement_label,self.gain_label,self.correction_label,self.scan_label,
                      note,self.status_label,self.context_label,self.quality_label):
            # Long Windows recording paths must wrap without forcing a very wide window.
            label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored,QtWidgets.QSizePolicy.Policy.Preferred)
            label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.graphs = pg.GraphicsLayoutWidget()
        right.addWidget(self.graphs,1)
        self.plots, self.curves = {}, {}
        self.missing_labels={};self.legend_labels={};self.curve_pens={}
        colors = {"SUM":"#e8e8e8", "B":"#4d9be6", "L":"#e7a147", "C":"#b57be0", "R":"#4ac394", "T":"#ee7777"}
        for i, name in enumerate(("SUM", "B", "L", "C", "R", "T")):
            plot = self.graphs.addPlot(row=i//2,col=i%2,title="Package sum" if name=="SUM" else name)
            plot.setLabel("left","Relative force",units="N");plot.setLabel("bottom","Device time",units="s")
            plot.addItem(pg.InfiniteLine(pos=0,angle=0,pen=pg.mkPen("#ed4242",style=QtCore.Qt.PenStyle.DashLine)))
            curve = plot.plot(pen=pg.mkPen(colors[name],width=2 if name=="SUM" else 1.4))
            legend=pg.TextItem(name,color='#cccccc',anchor=(0,0));plot.addItem(legend,ignoreBounds=True)
            plot.getViewBox().sigRangeChanged.connect(lambda _vb,ranges,_changed,item=legend:item.setPos(ranges[0][0],ranges[1][1]))
            self.curve_pens[name]=curve.opts['pen'];self.legend_labels[name]=legend
            missing=pg.TextItem('',color='#999999',anchor=(.5,.5));plot.addItem(missing,ignoreBounds=True);missing.hide()
            plot.getViewBox().sigRangeChanged.connect(lambda _vb,ranges,_changed,item=missing: item.setPos(sum(ranges[0])/2,sum(ranges[1])/2))
            self.missing_labels[name]=missing
            self.plots[name], self.curves[name] = plot, curve
            if name != "SUM":plot.setXLink(self.plots["SUM"])
        self.array_combo.currentIndexChanged.connect(self._array_changed)
        self.pzt_combo.currentIndexChanged.connect(self._selection_changed)

    def _included_changed(self, *_):
        if self.is_busy():return
        saved=self.window.settings.force_views.get('display',{}).get('included_sensors',{}).copy()
        if self._source() is None or self.group_id() not in self._source().group_ids:return
        saved[display_rl.selection_key(self._source(),self.group_id())]=[p for p,w in self.include_checks.items() if w.isChecked()]
        force_controls.remember(self,included_sensors=saved);self._selection_changed()

    def settling_settings(self):
        return display_baseline.SettlingSettings(**{k:w.value() for k,w in self.settling_spins.items()})

    def _settling_changed(self, *_):
        force_controls.remember(self,settling={k:w.value() for k,w in self.settling_spins.items()})
        self.refresh_state()

    def _rl_values(self):
        if not self.parameters or self.parameters.method != 'V2':
            return {}
        return {'%d:%d' % ref: model.params.r_l_ohm
                for ref, model in self.parameters.models.items()}

    def _reset_rl(self, position=None):
        if not self.parameters or self.parameters.method != 'V2':
            return
        refs = [ref for ref in self.parameters.models
                if position is None or position == self.parameters.positions[ref]]
        self._edit_rl({'%d:%d' % ref: None for ref in refs})

    def _rl_changed(self, value):
        if not self.parameters or self.parameters.method != 'V2':
            return
        spin = self.sender()
        for ref in self.parameters.models:
            if spin is self.rl_spins[self.parameters.positions[ref]]:
                self._edit_rl({'%d:%d' % ref: value * 1e9})
                break

    def _edit_rl(self, changes):
        if not changes or self.is_busy():
            return
        if self.opened_path is not None:
            path = self.opened_path
            values = self._rl_values()
            for key, value in changes.items():
                values[key] = self.parameters.r_l.get(key, {}).get('fit_r_l_ohm', values[key]) if value is None else value

            def completed(result):
                self.parameters, self.frame, self.opened_body = result
                self._describe(self.parameters)
                self._draw(self.frame)
                self.status_label.setText('Replay recomputed with displayed R_l; original recording unchanged.')

            self._operate(lambda:fd.load_recording(path, r_l_values=values), completed)
        elif self._source() is not None:
            saved = self.window.settings.force_views.get('display', {}).get('r_l_overrides', {}).copy()
            state_key = display_rl.selection_key(self._source(), self.group_id())
            overrides = saved.get(state_key, {}).copy()
            for key, value in changes.items():
                if value is None:
                    overrides.pop(key, None)
                else:
                    overrides[key] = value
            saved[state_key] = overrides
            force_controls.remember(self, r_l_overrides=saved)
            self._selection_changed()

    def _describe_rl(self, parameters):
        v2=parameters.method=='V2';self.rl_box.setVisible(v2);self.v1_leak_label.setVisible(not v2)
        if not v2:
            self.v1_leak_label.setText('V1 leakage: '+', '.join(parameters.positions[r]+': '+
                getattr(parameters.leakage.get(r),'kind','none') for r in parameters.models));return
        for ref,p in parameters.positions.items():
            self.rl_spins[p].setEnabled(ref in parameters.models);self.rl_resets[p].setEnabled(ref in parameters.models)
            if ref not in parameters.models:self.rl_labels[p].setText('not measured')
        for ref, model in parameters.models.items():
            p=parameters.positions[ref];row=parameters.r_l.get('%d:%d'%ref,{})
            spin=self.rl_spins[p];spin.blockSignals(True);spin.setValue(model.params.r_l_ohm/1e9);spin.blockSignals(False)
            minimum=1/(rate_timing.MAX_LEAK_RATIO*model.params.r_l_ohm*model.params.c_pz_f+parameters.sampling['predicted']['%d:%d'%ref]['t_m_s'])
            self.rl_labels[p].setText('%s; min %.3g Hz%s'%(row.get('source','assumed in V2 fit'),minimum,
                '; SE %.3g GOhm'%(row['se_ohm']/1e9) if row.get('se_ohm') else ''))

    def _timing_changed(self, *_):
        if self.method_combo.currentText() == 'V2':
            self._v2_schedule = dict(spi_clock_hz=round(self.spi_spin.value() * 1e6),
                gap_ns=self.gap_spin.value(), first_clock_delay_ns=self.first_clock_spin.value())
        force_controls.remember(self, sampling_rate_hz=self.rate_spin.value() * 1e3, **self._v2_schedule)
        self._selection_changed()

    def _sync_timing(self, source):
        method = self.method_combo.currentText()
        schedule = rate_timing.package_timing(source, method, **self._v2_schedule)
        for widget, key, scale in ((self.spi_spin, 'spi_clock_hz', 1e6),
                (self.gap_spin, 'gap_ns', 1), (self.first_clock_spin, 'first_clock_delay_ns', 1)):
            widget.blockSignals(True);widget.setValue(schedule[key] / scale if scale != 1 else schedule[key]);widget.blockSignals(False)
            widget.setReadOnly(method == 'V1')
            widget.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons if method == 'V1'
                                    else QtWidgets.QAbstractSpinBox.ButtonSymbols.UpDownArrows)
            widget.setToolTip('Fixed to the V1 capacitance-fit schedule' if method == 'V1'
                              else 'Force Display timing; SPI outside a fitted range raises a warning')
        actual = protocol.actual_spi_hz(schedule['spi_clock_hz'])
        self.spi_actual_label.setText('runs at %.6g MHz%s' % (actual / 1e6,
            ' (V1 fit; read-only)' if method == 'V1' else ''))
        return schedule

    def _describe_timing(self, parameters):
        sampling = parameters.sampling
        if not sampling:return
        scan = parameters.scan
        if (not sampling.get('measured_median') and self._last_sampling
                and self._last_sampling[0] == (parameters.method, scan.signature())):
            sampling = self._last_sampling[1]
        text = ('Requested %.6g kHz; achieved estimate %.6g kHz. Sweep %.6g us; lag %d us; '
                'zero-lag sweep estimate %.6g us.\n'
                'Allowed requested rate: %.3g–%.6g kHz. Floor: 500 Hz policy; ceiling: 20 kHz '
                '(streaming throughput unverified on hardware); SPI/sweep limit: %.6g kHz. '
                'Predictions are unverified on hardware.' % (
                sampling['sampling_rate_requested_hz'] / 1e3, sampling['sampling_rate_achieved_hz'] / 1e3,
                sampling['sweep_period_s'] * 1e6, scan.lag_us, sampling['base_sweep_s'] * 1e6,
                rate_timing.MIN_RATE_HZ / 1e3, min(rate_timing.MAX_RATE_HZ, 1 / sampling['base_sweep_s']) / 1e3,
                1 / sampling['base_sweep_s'] / 1e3))
        for ref, position in parameters.positions.items():
            key = '%d:%d' % ref; predicted = sampling['predicted'][key]
            text += '\n%s (%s): predicted T_m %.6g us; T_l %.6g us' % (
                position, key, predicted['t_m_s'] * 1e6, predicted['t_l_s'] * 1e6)
            measured = sampling.get('measured_median', {}).get(key)
            if measured:
                text += '; measured median T_m %s us; T_l %s us' % tuple(
                    'n/a' if measured[k] is None else '%.6g' % (measured[k] * 1e6)
                    for k in ('t_m_s', 't_l_s'))
        if parameters.method == 'V2':
            text += '\nV2 delta: %s. T_l may extrapolate beyond the fit; see warnings.' % sampling['v2_delta_source']
        self.timing_label.setText(text)

    def _source(self):
        return self.window.force_panel.source_for(self.method_combo.currentText())

    def _method_changed(self,*_):
        self.pzt_combo.setCurrentIndex(-1)
        force_controls.remember(self)
        self._selection_changed()
        if self._source() is None:self.use_latest_measurements()

    def _gate_changed(self,*_):
        force_controls.remember(self)
        self._selection_changed()

    def _reuse_drift_changed(self,*_):
        force_controls.remember(self,reuse_saved_drift=self.reuse_drift_check.isChecked())
        self._selection_changed()

    def _drift_view_changed(self,*_):
        if self.drift_check.isEnabled():force_controls.remember(self,drift_visible=self.drift_check.isChecked())
        self._draw(self.frame)

    def _drift_available(self,parameters):
        valid=bool(parameters.drift and parameters.drift.get('correction_enabled',True))
        self.drift_check.blockSignals(True)
        self.drift_check.setEnabled(valid)
        self.drift_check.setChecked(valid and self.window.settings.force_views.get('display',{}).get('drift_visible',True))
        self.drift_check.setToolTip('Show the attached session drift correction' if valid else
                                  'No usable session Fit drift measurement attached')
        self.drift_check.blockSignals(False)

    def _load_groups(self):
        gm = self.window.force_panel.group_map
        if gm is None:return
        self.array_combo.blockSignals(True)
        for array in sorted({g.array for g in gm.ordered()}): self.array_combo.addItem("Array %s"%array,array)
        self.array_combo.blockSignals(False)
        self._array_changed()

    def _array_changed(self):
        if self.is_busy():return
        gm=self.window.force_panel.group_map
        if gm is None:return
        self.pzt_combo.blockSignals(True);self.pzt_combo.clear()
        for group in gm.ordered():
            if group.array == self.array_combo.currentData():self.pzt_combo.addItem(group.pzt,group.group_id)
        self.pzt_combo.blockSignals(False)
        self._selection_changed()

    def group_id(self):return self.pzt_combo.currentData()

    def is_busy(self):
        return bool((self.worker and self.worker.isRunning()) or
                    (self.operation_worker and self.operation_worker.isRunning()))

    def _selection_changed(self):
        if self.is_busy():return
        self._last_sampling=None
        self._rates_session=None
        self.opened_path=self.opened_body=None
        self.frame=None;self.run_session=None
        for curve in self.curves.values():curve.setData([],[])
        self.refresh_state()

    def _resolve(self, *, for_voltage=False):
        cal = self.window.force_panel
        source=self._source()
        if source is None:raise ValueError("Load electrical inputs for method "+self.method_combo.currentText())
        gid = self.group_id()
        controller = cal.controller if cal.controller and cal.controller.forces is source and cal.controller.group.group_id == gid else None
        if controller is None:
            for item in reversed(list(cal._controllers.values())):
                if item.forces is source and item.group.group_id == gid:
                    controller=item;break
        schedule=self._sync_timing(source)
        parameters=fd.parameters_from_calibration(source,cal.group_map,gid,self.window.settings,
            controller=controller,current_d33=cal.d33_spin.value()*1e-12 if cal.forces is source and cal.group_id()==gid else None,
            sampling_rate_hz=self.rate_spin.value()*1e3,partial=True,voltage_only=True, **schedule)
        state_key=display_rl.selection_key(source,gid)
        included=self.window.settings.force_views.get('display',{}).get('included_sensors',{}).get(state_key,['B','L','C','R','T'])
        for ref in list(parameters.models):
            if parameters.positions[ref] not in included:
                parameters.models.pop(ref);parameters.measured['%d:%d'%ref]=dict(measured=False,reason='excluded by user')
        if not parameters.models:raise ValueError('Include at least one sensor with a usable electrical fit')
        values=self.window.settings.force_views.get('display',{}).get('r_l_overrides',{}).get(state_key,{})
        parameters=display_rl.with_fitted_defaults(parameters,getattr(source,'_entries',{}))
        parameters=display_rl.apply(parameters,values)
        parameters.gate_threshold=self.gate_spin.value()
        parameters.center_gate_threshold=self.center_gate_spin.value()
        entry=source.data['force_inputs']['d33_eff_c_per_n'].get(gid,{})
        provenance=entry.get('provenance',{})
        calibration_gates=(provenance.get('gate_threshold',0),
                           provenance.get('center_gate_threshold',provenance.get('gate_threshold',0)))
        if parameters.gain_status!='initial' and calibration_gates!=(parameters.gate_threshold,parameters.center_gate_threshold):
            parameters.notes.append('gate outer %d / center %d LSB; d33_eff calibrated at outer %d / center %d LSB'%(
                parameters.gate_threshold,parameters.center_gate_threshold,*calibration_gates))
        parameters.vinf=self.vinf_store.get(parameters)
        if self.vinf_store.last_notice:parameters.notes.append(self.vinf_store.last_notice)
        if parameters.vinf and not for_voltage:
            for ref in list(parameters.models):
                if '%d:%d'%ref not in parameters.vinf:
                    parameters.models.pop(ref);parameters.measured['%d:%d'%ref]=dict(measured=False,reason='not settled')
        if parameters.method=='V2' and not for_voltage:
            rate_timing.validate_v2(parameters.scan,parameters.models,parameters.positions,parameters.sampling)
        parameters.drift=self.drift_fits.get(parameters.backend(),parameters.d33,parameters.gain_source)
        if parameters.drift is None and self.reuse_drift_check.isChecked():
            parameters.drift=self.saved_drift_fits.get(parameters.backend(),parameters.d33,parameters.gain_source)
        errors=self.saved_drift_fits.errors if self.reuse_drift_check.isChecked() else []
        self.saved_fit_label.setText('Saved fit files skipped: %d (see tooltip)'%len(errors) if errors else '')
        self.saved_fit_label.setToolTip('\n'.join(errors))
        parameters.correction_status="included" if parameters.drift else "none"
        return parameters

    def _describe(self, parameters):
        self._plot_label_key = None
        for ref,position in parameters.positions.items():
            self.include_checks[position].blockSignals(True)
            self.include_checks[position].setChecked(parameters.measured.get('%d:%d'%ref,{}).get('reason')!='excluded by user')
            self.include_checks[position].blockSignals(False)
        self._describe_rl(parameters)
        available=[parameters.positions[r] for r in parameters.models if '%d:%d'%r in parameters.vinf]
        self.vinf_label.setText('Saved settled V_inf: '+', '.join(available) if available else 'Calculate V_inf first')
        self._describe_timing(parameters)
        self.quality_label.setText("; ".join(parameters.notes))
        self._drift_available(parameters)
        measured = force_sources.measurement_text(parameters.provenance)
        self.measurement_label.setText(measured)
        self.measurement_label.setToolTip("\n".join("%s: %s" % (p, t or "unknown")
            for p, t in parameters.provenance.get("captest_route_times", {}).items()))
        self.gain_label.setText("d33_eff: %+.3f pC/N (%s; %s)." %
            (parameters.d33*1e12,parameters.gain_status,parameters.gain_source))
        self.gain_label.setToolTip("Without a fitted package gain, this uses the current initial d33 in Force Calibration.")
        if parameters.drift:
            import time
            age=max(0.,time.time()-parameters.drift.get('completed_wall_time_s',time.time()))
            corrected=force_controls.corrected_positions(parameters.drift,parameters.positions)
            scope='' if len(corrected)==len(parameters.positions) else ' Corrects %s only.'%(', '.join(corrected))
            source=parameters.drift.get('source',{})
            self.correction_label.setText('Drift: %.0f s %s fit, %.1f min ago.%s%s' %
                (parameters.drift.get('fit_duration_s',0),source.get('kind','session'),age/60,scope,
                 ' Source: '+Path(source['file']).name if source.get('file') else ''))
        else:self.correction_label.setText('Drift: none. Use Fit drift to measure a session correction.')
        self.correction_label.setToolTip("\n".join(parameters.notes))
        text="Added lag: %d us. Parameters frozen for each recording." % parameters.scan.lag_us
        if parameters.method=='V2':
            text+='\nCapture-path timing assumed; measured at each Start. Per-route electrical values and fitted ranges:'
            for ref,model in parameters.models.items():
                p=model.params
                text+='\n%d:%d: C_pz %.4g pF, C_d0 %.4g pF, k_cd %.4g /V, R_m %.4g ohm; V %s, T_l %s, T_m %s'%(
                    *ref,p.c_pz_f*1e12,p.c_d_f*1e12,p.k_cd_per_v,p.r_m_ohm,model.v_fit_range_v,model.t_l_range_s,model.t_m_range_s)
                record=parameters.provenance.get('record_metadata',{}).get('%d:%d'%ref,{})
                text+='; %s, fitted %s, acquired %s; snapshot %s'%(record.get('status',''),
                    record.get('fitted_at',''),record.get('acquired_at_range',''),record.get('snapshot_id',''))
        self.scan_label.setText(text)
        self.context_label.setText("%s | d33 %+.3f pC/N (%s) | drift %s | relative zero at Start\n%s" %
            (parameters.group_id,parameters.d33*1e12,parameters.gain_status,parameters.correction_status,measured))
        for ref, position in parameters.positions.items():
            self.plots[position].setTitle("%s - ADC%d:%d" % (position,*ref))
        self.plots["SUM"].setTitle(parameters.group_id+" - package sum")

    def _idle_refresh(self):
        if self.window.tabs.currentWidget() is self and not self.is_busy():self.refresh_state()

    def refresh_state(self):
        if not hasattr(self,"start_button"):return
        busy = self.is_busy()
        cal = self.window.force_panel
        if not busy:cal.apply_pending_v2()
        v2=getattr(self.window,"v2_panel",None)
        error="\n".join(filter(None,(cal.source_errors.get(self.method_combo.currentText(),
            cal._input_load_error if self.method_combo.currentText()==cal.method_combo.currentText() else ""),getattr(v2,"latest_error",""))))
        self.file_error_label.setText(error)
        self.file_error_label.setVisible(bool(error))
        other_busy = bool(cal and cal.is_busy()) or bool(self.window.worker and self.window.worker.isRunning())
        other_busy |= bool(self.window.script_worker and self.window.script_worker.isRunning())
        ready=False
        if not busy and not other_busy and (self.opened_path is not None or self.run_session is not None):
            try:
                from .display_package import models_and_reasons
                ready=bool(models_and_reasons(self._source(),self.group_id())[0]) if self._source() else False
            except ValueError:ready=False
        elif not busy and not other_busy:
            try:
                params=self._resolve(for_voltage=True);ready=True
                if self.opened_path is None and self.run_session is None:
                    self.parameters=params;self._describe(params)
            except Exception as exc:
                if self.opened_path is None and self.run_session is None:
                    self.parameters=None;self.gain_label.setText(str(exc));self.correction_label.setText("");self.scan_label.setText("")
                    self.context_label.setText("")
                    self.timing_label.setText(str(exc))
                    self.measurement_label.setText(force_sources.measurement_text(
                        force_sources.measurement_provenance(self._source(), self.group_id()))
                        if self._source() else "Electrical measurement time: unavailable.")
        source = (self.parameters.provenance.get("source_file") if self.parameters and
                  (self.run_session is not None or self.opened_path is not None) else
                  str(self._source().source_path) if self._source() and self._source().source_path else None)
        selection = (self.parameters.provenance.get("source_selection", "recorded parameters")
                     if self.parameters and (self.run_session is not None or self.opened_path is not None)
                     else getattr(self._source(), "source_selection", "loaded file") if self._source() else "")
        self.source_label.setText("Source: %s — %s" % (selection,Path(source).name) if source
                                 else cal._source_error or "Measure a package or load a full force-input file.")
        self.source_label.setToolTip(source or "")
        acquisition_ready=not busy and not other_busy and ready and self.window.session is not None and self.window.firmware_is_ready()
        force_issue=''
        try:has_vinf=bool(self._resolve().vinf) if acquisition_ready else False
        except Exception as exc:has_vinf=False;force_issue=str(exc)
        if force_issue and not busy and not self.timing_label.text().endswith(force_issue):
            self.timing_label.setText(self.timing_label.text()+'\n'+force_issue)
        self.start_button.setEnabled(acquisition_ready and has_vinf)
        self.start_button.setToolTip('' if has_vinf else force_issue or 'Calculate V_inf first')
        self.calc_vinf_button.setEnabled(acquisition_ready)
        self.settling_box.setEnabled(not busy and not other_busy)
        self.stop_button.setEnabled(bool(self.worker and self.worker.isRunning()))
        self.save_button.setEnabled(not busy and (self.opened_path is not None or self.run_session is not None and self.run_session.saved_path is not None))
        self.open_button.setEnabled(not busy and not other_busy)
        self.load_button.setEnabled(not busy and not other_busy)
        self.latest_button.setEnabled(not busy and not other_busy and cal.latest_button.isEnabled())
        self.array_combo.setEnabled(not busy);self.pzt_combo.setEnabled(not busy)
        self.method_combo.setEnabled(not busy and not other_busy);self.gate_spin.setEnabled(not busy and not other_busy)
        self.center_gate_spin.setEnabled(not busy and not other_busy)
        self.fit_drift_button.setEnabled(acquisition_ready and not force_issue)
        for check in self.include_checks.values():check.setEnabled(not busy and not other_busy)
        self.rl_box.setEnabled(not busy and not other_busy)
        self.fit_duration_spin.setEnabled(not busy and not other_busy)
        self.reuse_drift_check.setEnabled(not busy and not other_busy)
        self.rate_spin.setEnabled(not busy and not other_busy)
        for widget in (self.spi_spin, self.gap_spin, self.first_clock_spin):
            widget.setEnabled(not busy and not other_busy and self.method_combo.currentText() == 'V2')
        force_controls.eligibility(self.pzt_combo,self._source(),partial=True)
        if self.method_combo.currentText()=='V2':
            from .v2_io import latest_path
            self.latest_button.setEnabled(not busy and not other_busy and
                (latest_path(cal.instance(),self.window.sim_check.isChecked()).exists() or bool(getattr(v2,'latest_error',''))))

    def load_inputs(self,path=None):
        if self.is_busy():return False
        if path is None:
            path, _ = open_result_file(self,"Load full force-input file",
                str(settings_module.results_dir(self.window.driver.id)),
                "Force-input JSON (force_inputs*.json);;All JSON (*.json)")
            if not path:return False
        result=self.window.force_panel.load_method_source(self.method_combo.currentText(),path)
        if result:
            self._selection_changed()
        return result

    def use_latest_measurements(self, _checked=False):
        if self.is_busy():return False
        result = self.window.force_panel.latest_for_method(self.method_combo.currentText())
        if result:self._selection_changed()
        return result

    def start(self,*,mode="display_start"):
        if not self.window.connected_arrays.ready():return False
        if self.is_busy() or self.window.is_force_busy() or self.window.session is None:return False
        if self.window.worker and self.window.worker.isRunning():return False
        if self.window.script_worker and self.window.script_worker.isRunning():return False
        if not self.window.firmware_is_ready():return False
        try:
            parameters=self._resolve(for_voltage=mode!='display_start')
            if mode=='display_start':
                if not parameters.vinf:raise ValueError('Calculate V_inf first')
                for ref in list(parameters.models):
                    if '%d:%d'%ref not in parameters.vinf:
                        parameters.models.pop(ref);parameters.measured['%d:%d'%ref]=dict(measured=False,reason='not settled')
            self.run_session=fd.SettledForceDisplaySession(parameters,self.window.session.client,
                settings_module.results_dir(self.window.driver.id)/"force_display",
                simulated=self.window.sim_check.isChecked(),mode=mode,
                startup_settings=StartupSettings(fit_duration_s=self.fit_duration_spin.value()),
                drift_fit=parameters.drift if mode=="display_start" else None,
                settling_settings=self.settling_settings(),baseline_records=parameters.vinf if mode=='display_start' else None)
        except Exception as exc:
            self.status_label.setText("Cannot start: "+str(exc));return False
        force_controls.remember(self,fit_duration_s=self.fit_duration_spin.value(),
            sampling_rate_hz=self.rate_spin.value()*1e3, **self._v2_schedule)
        if mode in ('calc_vinf','drift_fit'):
            self.vinf_report_label.setText('');self.vinf_report_label.setStyleSheet('');self.calc_vinf_button.setText('Calc V_inf')
        self.parameters=self.run_session.parameters;parameters=self.parameters;self.opened_path=self.opened_body=None;self.frame=None
        self._describe(parameters)
        for curve in self.curves.values():curve.setData([],[])
        self.quality_label.setText("; ".join(parameters.notes))
        self.follow_check.setChecked(True)
        self.status_label.setText("Starting force recording...")
        self.worker=DisplayWorker(self.run_session,self)
        self.worker.frame_ready.connect(self._draw_live)
        self.worker.status.connect(self.status_label.setText)
        self.worker.done.connect(self._done)
        self.worker.finished.connect(self._connection_refresh)
        self.worker.start();self._connection_refresh()
        return True

    def request_stop(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop_requested.set();self.status_label.setText("Stopping and saving...")

    def _connection_refresh(self):
        self.window.set_connected(self.window.session is not None)
        self.refresh_state()

    def _done(self,error):
        path=self.run_session.saved_path if self.run_session else None
        self.status_label.setText(("Stopped with capture/recording error: "+error+". " if error else "Stopped. ")+
            ("Recording saved: "+str(path) if path else "Recording was not saved; see the log."))
        if self.run_session:
            parameters = self.run_session.parameters
            self._last_sampling = ((parameters.method, parameters.scan.signature()), parameters.sampling)
            self._describe_timing(parameters)
        if self.run_session and self.run_session.mode in ('calc_vinf','drift_fit') and not error and self.run_session.parameters.startup.get('state')=='completed':
            try:
                params=self.run_session.parameters
                comparison=self.vinf_store.put(params,params.vinf)
                if comparison:
                    self.vinf_report_label.setText('; '.join('%s: delta %+.3g LSB / %+.3g mV; apparent %+.3g mN/s; previous %.1f min ago'%
                        (key,row['delta_lsb'],row['delta_mv'],row.get('apparent_drift_mn_per_s',float('nan')),row['age_s']/60)
                        for key,row in comparison.items()))
                if self.vinf_store.last_notice:self.vinf_report_label.setText(self.vinf_report_label.text()+'\n'+self.vinf_store.last_notice)
                body=force_evidence.read_json(path);body['vinf_comparison']=comparison
                if self.vinf_store.last_notice:body['vinf_catalogue_notice']=self.vinf_store.last_notice
                body['parameters']['vinf']=params.vinf
                force_evidence.write_json(path,body)
            except Exception as exc:
                self.vinf_report_label.setStyleSheet('color: #dc5149;');self.vinf_report_label.setText('V_inf could not be saved: '+str(exc))
                self.status_label.setText('V_inf could not be saved: '+str(exc));self.window.append_log(self.status_label.text())
        if self.run_session and self.run_session.mode=='calc_vinf':
            self.status_label.setText('V_inf '+self.run_session.parameters.startup.get('state','stopped')+'. '+', '.join(key+': '+row.get('status','unknown')+
                (' (last slope %s LSB/s)'%row.get('check',{}).get('slope_lsb_per_s') if row.get('status')!='settled' else '') for key,row in self.run_session.parameters.vinf.items()))
            self.run_session=None;self.frame=None
        if self.run_session and self.run_session.mode=='drift_fit':
            if error:self.status_label.setText('Drift fit discarded because capture/recording failed: '+error+'. '+
                ('Recording saved: '+str(path) if path else 'Recording was not saved; see the log.'))
            record=self.run_session.parameters.startup
            self.fit_report_label.setText(force_controls.drift_report(record,
                self.run_session.parameters.positions,self.run_session.parameters.group_id))
            if record.get('state')=='completed' and not error:
                positions=self.run_session.parameters.positions
                corrected=force_controls.corrected_positions(record,positions)
                if corrected:
                    try:self.drift_fits.put(saved_drift.read_fit(path,kind='session'))
                    except (OSError,ValueError,KeyError,TypeError) as exc:
                        self.status_label.setText('Drift fit could not be attached: '+str(exc))
                        self.window.append_log(self.status_label.text())
                        self.run_session=None;self.frame=None;self.refresh_state();return
                else:self.drift_fits.records.pop(record.get('drift_key'),None)
                self.status_label.setText(('Drift fit finished: no drift correction (no route qualified). ' if not corrected else
                    'Drift fit finished: corrects %s. '%('all routes' if len(corrected)==len(positions) else ', '.join(corrected)))+
                    ('Recording saved: '+str(path) if path else 'Recording was not saved; see the log.'))
            self.run_session=None;self.frame=None
        if error and 'Recalc V_inf' in error:self.calc_vinf_button.setText('Recalc V_inf')
        self.window.append_log("Force Display: "+self.status_label.text())
        self.refresh_state()

    def _draw_live(self, _queued_frame):
        # If painting was busy, queued notifications may refer to old snapshots.
        # Draw the newest integrated frame once, instead of animating that backlog.
        if self.sender() is not self.worker or self.run_session is None:
            return
        newest = self.run_session.frame
        if newest is not self.frame:
            self._draw(newest)

    def _update_plot_labels(self, correction_suffix):
        parameters = self.parameters
        missing = {
            position: parameters.measured.get('%d:%d' % ref, {}).get('reason', 'not measured')
            for ref, position in parameters.positions.items()
            if ref not in parameters.models
        }
        key = (parameters.group_id, tuple(missing.items()), correction_suffix)
        if self._plot_label_key == key:
            return
        self._plot_label_key = key
        for name, plot in self.plots.items():
            item = self.missing_labels[name]
            if name in missing:
                reason = missing[name]
                title = name + ' - not measured: ' + reason
                self.curves[name].setData([], [])
                self.curves[name].setPen(pg.mkPen('#999999'))
                self.legend_labels[name].setText(title, color='#999999')
                plot.setTitle(title, color='#999999')
                item.setText('Not measured\n' + reason)
                x, y = plot.viewRange()
                item.setPos(sum(x) / 2, sum(y) / 2)
                item.show()
                continue
            item.hide()
            self.curves[name].setPen(self.curve_pens[name])
            if name == 'SUM' and missing:
                count = len(parameters.models)
                title = 'Partial: %d of 5 sensors (%s missing); lower bound' % (count, ', '.join(missing))
                legend = 'SUM - partial %d of 5' % count
            elif name == 'SUM':
                title = parameters.group_id + ' - package sum'
                legend = name
            else:
                title = legend = name
            self.legend_labels[name].setText(legend, color='#cccccc')
            plot.setTitle(title + correction_suffix, color='#cccccc')

    def _draw(self,frame):
        if frame is None or self.parameters is None:return
        self.frame=frame
        if self.run_session:self._drift_available(self.run_session.parameters)
        frame=frame.for_correction(self.drift_check.isChecked())
        off='' if self.drift_check.isChecked() else ' | drift correction off'
        self._update_plot_labels(off)
        self.context_label.setText('%s | %s | d33 %+.3f pC/N (%s) | gate %s | arrays %s%s' %
            (self.parameters.method,self.parameters.group_id,self.parameters.d33*1e12,self.parameters.gain_status,
             (self.run_session.backend if self.run_session else self.parameters.backend()).gate_text(),self.parameters.provenance['array_labels'],off))
        if self.run_session and self.run_session.parameters.baselines:
            self._drift_available(self.run_session.parameters)
            if self._rates_session is not self.run_session:
                force_controls.rates(self.equivalent_rate_label,self.run_session.backend,self.run_session.startup.samples,
                                     self.parameters.d33,self.parameters.gain_status)
                self._rates_session=self.run_session
        def show(name,t,y):
            step=max(1,len(t)//3000)
            ix=np.arange(0,len(t),step)
            if len(t) and (not len(ix) or ix[-1]!=len(t)-1):ix=np.append(ix,len(t)-1)
            self.curves[name].setData(t[ix],y[ix])
        show("SUM",frame.t,frame.force)
        for ref,(t,y) in frame.channels.items():show(self.parameters.positions[ref],t,y)
        if len(frame.t) and self.follow_check.isChecked():
            end=float(frame.t[-1]);history=self.history_spin.value()
            self.plots["SUM"].setXRange(max(float(frame.t[0]),end-history) if history else float(frame.t[0]),
                                       max(end,float(frame.t[0])+.001),padding=.015)
        detail=self.parameters.notes+frame.warnings
        if frame.zeroed_counts:detail=detail+['Zeroed '+', '.join('%s: %.1f%%'%(r,v['zeroed_fraction']*100) for r,v in frame.zeroed_counts.items())]
        if self.run_session and self.run_session.parameters.timing:
            timing=self.run_session.parameters.timing
            detail=detail+['capture-path timing assumed; x '+str(timing['leak_ratios']),
                'delta / sigma: '+', '.join('ADC%s %.3g / %.3g ns'%(a,row['delta_v2_s']*1e9,row['sigma_delta_s']*1e9) for a,row in timing['per_adc'].items())]
        self.quality_label.setText('; '.join(detail))

    def _operate(self,operation,completed):
        if self.is_busy():return False
        self._operation_completed=completed
        self.operation_worker=AnalysisWorker(operation,self)
        self.operation_worker.result.connect(self._operation_done)
        self.operation_worker.finished.connect(self._connection_refresh)
        self.operation_worker.start();self._connection_refresh();return True

    def _operation_done(self,value,error):
        callback=self._operation_completed;self._operation_completed=None
        if error:self.status_label.setText("Recording operation failed: "+error)
        elif callback:
            try:callback(value)
            except Exception as exc:
                self.status_label.setText("Recording operation failed: "+str(exc))
                self.window.append_log(self.status_label.text())

    def save_display(self,path=None):
        if self.is_busy() or (self.opened_path is None and (self.run_session is None or self.run_session.result is None)):return False
        if path is None:
            default=(self.opened_path.with_name(self.opened_path.name.replace('.force.json','_replay.force.json'))
                     if self.opened_path is not None else self.run_session.saved_path)
            path,_=QtWidgets.QFileDialog.getSaveFileName(self,"Save force display",str(default),
                                                       "Force display recording (*.force.json)")
        if not path:return False
        def completed(target):
            target=Path(target);png=target.with_name(target.name[:-len(".force.json")]+".png")
            if not self.workspace.grab().save(str(png)):
                self.status_label.setText("Data saved, but the graph PNG could not be written.");return
            body=force_evidence.read_json(target);body["graph_png"]={"file":png.name}
            body["graph_view"]={"ranges":{name:plot.viewRange() for name,plot in self.plots.items()},
                                "follow_live":self.follow_check.isChecked(),"history_s":self.history_spin.value(),
                                "drift_visible":self.drift_check.isChecked()}
            force_evidence.write_json(target,body)
            self.status_label.setText("Saved graphs, raw data, CSV and parameters: "+str(target))
        if self.opened_path is not None:
            source=self.opened_path;values=self._rl_values()
            return self._operate(lambda:fd.save_replay(source,path,r_l_values=values),completed)
        return self._operate(lambda:fd.save_recording(self.run_session,path),completed)

    def open_recording(self,path=None):
        if self.is_busy():return False
        if path is None:
            path,_=open_result_file(self,"Open force display recording", "",
                                                       "Force display recording (*.force.json)")
        if not path:return False
        def completed(value):
            parameters,frame,body=value
            self.run_session=None;self.parameters=parameters;self.opened_path=Path(path);self.opened_body=body
            self.method_combo.blockSignals(True);self.method_combo.setCurrentText(parameters.method);self.method_combo.blockSignals(False)
            for widget, value in ((self.rate_spin, parameters.sampling['sampling_rate_requested_hz'] / 1e3),
                    (self.spi_spin, parameters.scan.spi_clock_hz / 1e6), (self.gap_spin, parameters.scan.gap_ns),
                    (self.first_clock_spin, parameters.scan.first_clock_delay_ns)):
                widget.blockSignals(True);widget.setValue(value);widget.blockSignals(False)
            if parameters.method == 'V2':
                self._v2_schedule = dict(spi_clock_hz=parameters.scan.spi_clock_hz,
                    gap_ns=parameters.scan.gap_ns, first_clock_delay_ns=parameters.scan.first_clock_delay_ns)
            self.spi_actual_label.setText('runs at %.6g MHz' % (protocol.actual_spi_hz(parameters.scan.spi_clock_hz) / 1e6))
            self.gate_spin.blockSignals(True);self.gate_spin.setValue(parameters.gate_threshold);self.gate_spin.blockSignals(False)
            center=parameters.gate_threshold if parameters.center_gate_threshold is None else parameters.center_gate_threshold
            self.center_gate_spin.blockSignals(True);self.center_gate_spin.setValue(center);self.center_gate_spin.blockSignals(False)
            gm=self.window.force_panel.group_map
            group=next((g for g in gm.ordered() if g.group_id==parameters.group_id),None) if gm else None
            if group:
                self.array_combo.blockSignals(True)
                self.array_combo.setCurrentIndex(self.array_combo.findData(group.array))
                self.array_combo.blockSignals(False)
                self.pzt_combo.blockSignals(True);self.pzt_combo.clear()
                for item in gm.ordered():
                    if item.array==group.array:self.pzt_combo.addItem(item.pzt,item.group_id)
                self.pzt_combo.setCurrentIndex(self.pzt_combo.findData(parameters.group_id))
                self.pzt_combo.blockSignals(False)
            for curve in self.curves.values():curve.setData([],[])
            self._describe(parameters);self.follow_check.setChecked(True);self._draw(frame)
            if parameters.startup and parameters.startup.get("mode")=="drift_fit":
                self.fit_report_label.setText(force_controls.drift_report(parameters.startup,
                    parameters.positions,parameters.group_id))
            view=body.get("graph_view",{})
            if self.drift_check.isEnabled():self.drift_check.setChecked(view.get("drift_visible",True))
            for name,ranges in view.get("ranges",{}).items():
                if name in self.plots:self.plots[name].setRange(xRange=ranges[0],yRange=ranges[1],padding=0)
            self.status_label.setText("Opened "+parameters.group_id+" recording using its saved parameters. "+
                ("Capture intact." if body["capture_valid"] and body.get("force_valid",True) else
                 "Recording invalid: displaying only the last intact prefix. "+body.get("error", "")))
        return self._operate(lambda:fd.load_recording(path),completed)

    def stop_capture(self):
        self.request_stop()
        if self.worker and self.worker.isRunning() and not self.worker.wait(15000):
            self.status_label.setText("Still stopping; wait for the recording before disconnecting.");return False
        if self.operation_worker and self.operation_worker.isRunning() and not self.operation_worker.wait(15000):return False
        return True

    def shutdown(self):
        if not self.stop_capture():return False
        self._timer.stop();return True
