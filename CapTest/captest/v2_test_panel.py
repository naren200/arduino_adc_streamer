"""v2_test tab (TestBoard_7953): sensor selection, an editable timing matrix with independent
T_m_lag (Lag_m) and T_l_lag (Lag_l) columns and scenario presets, run/fit controls and the
"Compare with fitted parameters" area on the left; plots and derived results in the right-hand
workspace. Board work runs as an ordinary MainWindow job (captest/v2_test.py)."""

from __future__ import annotations

from .result_files import open_result_file

import math
import copy
import json
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pyqtgraph as pg
from PyQt6 import QtCore, QtGui, QtWidgets

from . import settings as settings_module
from . import v2_fit, v2_io
from . import v2_test as vt
from pzt_force_engine.boards.testboard_7953.v2.forward import ElectricalParams, ModelError

TAB_TITLE = "V2 Fit"
MODES = (("Fit", v2_fit.FIT), ("Use entered value", v2_fit.ENTERED), ("Use loaded value", v2_fit.LOADED))
COLORS = ["#facc15", "#38bdf8", "#f472b6", "#4ade80", "#fb923c", "#a78bfa", "#f87171", "#2dd4bf", "#e879f9",
          "#a3e635", "#fbbf24", "#60a5fa"]
COLUMNS = ["SPI (MHz)", "T_m_lag Lag_m (us)", "T_l_lag Lag_l (us)", "Scenario", "SPI runs", "T_CS,l est (us)",
           "T_CS,m est (us)", "T_l est (us)", "T_m est (us)", "Check"]
EDITABLE = (0, 1, 2)


class V2TestPanel(QtWidgets.QWidget):
    transient_ready = QtCore.pyqtSignal(object)
    fit_ready = QtCore.pyqtSignal(object, object)
    progress_text = QtCore.pyqtSignal(str)

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.session: Optional[vt.V2Session] = None
        self.latest_error = ""
        self.running: Optional[str] = None          # "run" | "compare" while a job of this tab runs
        # Loaded parameters per physical route ("adc:channel"); one channel's values never reach another.
        self.loaded: Dict[str, vt.ParamSnapshot] = {}
        self._building = True
        self.transient_ready.connect(self._on_transient)
        self.fit_ready.connect(self._on_fit)
        self.progress_text.connect(self._show_message)
        self._build_controls()
        self._build_workspace()
        self.apply_preset("production")
        self._building = False
        self.refresh_state()

    # ------------------------------------------------------------------------------ controls
    def _build_controls(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QtWidgets.QWidget()
        scroll.setWidget(body)
        layout = QtWidgets.QVBoxLayout(body)

        self.status_label = QtWidgets.QLabel("")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.latest_error_label=QtWidgets.QLabel()
        self.latest_error_label.setWordWrap(True)
        self.latest_error_label.setStyleSheet("color: #dc5149;")
        layout.addWidget(self.latest_error_label)
        notice = QtWidgets.QLabel("Leave every tested sensor unloaded and untouched for the whole run. Each sensor "
                                  "finishes all timing conditions and repeats before the next one starts.")
        notice.setWordWrap(True)
        notice.setStyleSheet("color: #b35900;")
        layout.addWidget(notice)

        box = QtWidgets.QGroupBox("Sensors (one at a time, with Vmid between samples)")
        grid = QtWidgets.QGridLayout(box)
        self.adc_combo = QtWidgets.QComboBox()
        for adc in settings_module.ADC_NUMBERS:
            self.adc_combo.addItem("ADC %d" % adc, adc)
        self.channel_combo = QtWidgets.QComboBox()
        self.add_route_button = QtWidgets.QPushButton("Add")
        self.remove_route_button = QtWidgets.QPushButton("Remove")
        self.route_list = QtWidgets.QListWidget()
        self.route_list.setMaximumHeight(90)
        self.r_m_label = QtWidgets.QLabel("")
        self.r_m_label.setWordWrap(True)
        grid.addWidget(self.adc_combo, 0, 0)
        grid.addWidget(self.channel_combo, 0, 1)
        grid.addWidget(self.add_route_button, 0, 2)
        grid.addWidget(self.route_list, 1, 0, 1, 2)
        grid.addWidget(self.remove_route_button, 1, 2)
        grid.addWidget(QtWidgets.QLabel("R_m (read-only, board configuration):"), 2, 0, 1, 3)
        grid.addWidget(self.r_m_label, 3, 0, 1, 3)
        layout.addWidget(box)
        self.adc_combo.currentIndexChanged.connect(self._adc_changed)
        self.add_route_button.clicked.connect(self.add_route)
        self.remove_route_button.clicked.connect(self.remove_route)
        self.route_list.currentRowChanged.connect(lambda _row: self._route_selected())

        box = QtWidgets.QGroupBox("Timing matrix (lags are added to the mandatory guard; no coupling)")
        form = QtWidgets.QVBoxLayout(box)
        preset_form = QtWidgets.QFormLayout()
        self.spi_rates_edit = QtWidgets.QLineEdit("5, 10, 20")
        self.lags_edit = QtWidgets.QLineEdit("0, 2, 10, 50")
        self.fixed_lag_m_spin = QtWidgets.QDoubleSpinBox()
        self.fixed_lag_m_spin.setRange(0.0, vt.MAX_LAG_US)
        self.fixed_lag_m_spin.setDecimals(3)
        self.fixed_lag_m_spin.setSuffix(" us")
        self.fixed_lag_m_spin.setValue(vt.DISCONNECTED_FIXED_LAG_M_US)
        preset_form.addRow("Preset SPI rates (MHz)", self.spi_rates_edit)
        preset_form.addRow("Preset lag values (us)", self.lags_edit)
        preset_form.addRow("Lag_m of the disconnected sweep", self.fixed_lag_m_spin)
        form.addLayout(preset_form)
        presets = QtWidgets.QGridLayout()
        self.preset_buttons = {}
        for column, (key, text) in enumerate((("production", "Production (Lag_l = 0)"),
                                              ("disconnected", "Disconnected (Lag_m fixed)"),
                                              ("symmetric", "Symmetric (Lag_l = Lag_m)"))):
            button = QtWidgets.QPushButton(text)
            button.setToolTip(vt.SCENARIOS[key])
            button.clicked.connect(lambda _c=False, k=key: self.apply_preset(k, append=True))
            presets.addWidget(button, 0, column)
            self.preset_buttons[key] = button
        self.add_row_button = QtWidgets.QPushButton("Add custom row")
        self.remove_row_button = QtWidgets.QPushButton("Remove row")
        self.clear_rows_button = QtWidgets.QPushButton("Clear")
        self.add_row_button.clicked.connect(self.add_custom_row)
        self.remove_row_button.clicked.connect(self.remove_row)
        self.clear_rows_button.clicked.connect(self.clear_rows)
        presets.addWidget(self.add_row_button, 1, 0)
        presets.addWidget(self.remove_row_button, 1, 1)
        presets.addWidget(self.clear_rows_button, 1, 2)
        form.addLayout(presets)
        self.matrix = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.matrix.setHorizontalHeaderLabels(COLUMNS)
        self.matrix.setMinimumHeight(200)
        self.matrix.itemChanged.connect(lambda _item: self.update_preview())
        form.addWidget(self.matrix)
        self.matrix_label = QtWidgets.QLabel("")
        self.matrix_label.setWordWrap(True)
        form.addWidget(self.matrix_label)
        layout.addWidget(box)

        box = QtWidgets.QGroupBox("Repeats, rest and settling")
        form = QtWidgets.QFormLayout(box)
        self.repeats_spin = QtWidgets.QSpinBox()
        self.repeats_spin.setRange(1, 20)
        self.repeats_spin.setValue(3)
        self.rest_spin = QtWidgets.QDoubleSpinBox()
        self.rest_spin.setRange(0.0, 600.0)
        self.rest_spin.setDecimals(2)
        self.rest_spin.setSuffix(" s")
        self.rest_spin.setValue(3.0)
        self.rest_spin.setToolTip("Sensor rest while parked on Vmid before every transient (separate from the Vmid "
                                  "warmup). With R_l = 10 GOhm and 100 pF the leakage time constant is 1 s.")
        self.window_spin = QtWidgets.QSpinBox()
        self.window_spin.setRange(16, 1024)
        self.window_spin.setValue(64)
        self.window_spin.setSuffix(" samples")
        self.window_spin.setToolTip("Settling: two adjacent tail windows of this many sensor samples; medians within "
                                    "max(3 LSB, 3 SE) and drift within the equivalent bound.")
        self.max_time_spin = QtWidgets.QDoubleSpinBox()
        self.max_time_spin.setRange(0.01, 600.0)
        self.max_time_spin.setValue(60.0)
        self.max_time_spin.setSuffix(" s")
        self.park_spin = QtWidgets.QSpinBox()
        self.park_spin.setRange(16, 1024)
        self.park_spin.setValue(64)
        self.park_spin.valueChanged.connect(self.update_preview)
        self.park_spin.setSuffix(" frames")
        self.fcd_spin = QtWidgets.QSpinBox()
        self.fcd_spin.setRange(0, 1000)
        self.fcd_spin.setValue(25)
        self.fcd_spin.setSuffix(" ns")
        self.duty_spin = QtWidgets.QDoubleSpinBox()
        self.duty_spin.setRange(0.05, 0.95)
        self.duty_spin.setDecimals(3)
        self.duty_spin.setValue(0.5)
        self.pilot_check = QtWidgets.QCheckBox("Pilot acquisition first (sizes the transient, checks the rest)")
        self.pilot_check.setChecked(True)
        form.addRow("Repeats per condition", self.repeats_spin)
        form.addRow("Sensor rest", self.rest_spin)
        form.addRow("Settling window", self.window_spin)
        form.addRow("Longest record", self.max_time_spin)
        form.addRow("Pre-switch Vmid group", self.park_spin)
        self.fcd_spin.setToolTip("Sent to the firmware for its mandatory-guard (acquisition) check. The analysis "
                                 "does not use it: delta_mux comes from the configuration-specific estimate "
                                 "(capv2timing and the LPSPI CCR); this value is only the legacy estimate.")
        form.addRow("First-clock delay (guard input)", self.fcd_spin)
        form.addRow("SCLK duty cycle", self.duty_spin)
        form.addRow(self.pilot_check)
        layout.addWidget(box)
        for spin in (self.fcd_spin, self.duty_spin):
            spin.valueChanged.connect(self.update_preview)

        box = QtWidgets.QGroupBox("Model parameters")
        form = QtWidgets.QFormLayout(box)
        self.r_l_spin = QtWidgets.QDoubleSpinBox()
        self.r_l_spin.setRange(0.001, 10000.0)
        self.r_l_spin.setDecimals(3)
        self.r_l_spin.setSuffix(" GOhm")
        self.r_l_spin.setValue(10.0)
        self.r_l_spin.setToolTip("Applied sensor leakage resistance R_l, fixed during fitting (default 10 GOhm).")
        self.c_pz_mode = QtWidgets.QComboBox()
        self.c_d_mode = QtWidgets.QComboBox()
        for combo in (self.c_pz_mode, self.c_d_mode):
            for text, mode in MODES:
                combo.addItem(text, mode)
        self.c_pz_value = QtWidgets.QDoubleSpinBox()
        self.c_d_value = QtWidgets.QDoubleSpinBox()
        for spin, value in ((self.c_pz_value, 100.0), (self.c_d_value, 15.0)):
            spin.setRange(0.01, 100000.0)
            spin.setDecimals(3)
            spin.setSuffix(" pF")
            spin.setValue(value)
        self.loaded_label = QtWidgets.QLabel("No parameters loaded.")
        self.loaded_label.setWordWrap(True)
        self.include_comparisons = QtWidgets.QCheckBox("Refit includes comparison records")
        c_pz_row = QtWidgets.QHBoxLayout()
        c_pz_row.addWidget(self.c_pz_mode)
        c_pz_row.addWidget(self.c_pz_value)
        c_d_row = QtWidgets.QHBoxLayout()
        c_d_row.addWidget(self.c_d_mode)
        c_d_row.addWidget(self.c_d_value)
        self.cd_voltage_check = QtWidgets.QCheckBox("C_d depends on V")
        self.cd_voltage_check.setChecked(True)
        self.cd_voltage_check.setToolTip(
            "C_d(V) = C_d0 (1 + k (V_ref - V)), V_ref = Vref/2, evaluated at the sensor voltage before each "
            "reconnection. Fitted C_d: k is fitted with C_d0. Entered C_d: k is the value on the right. Loaded "
            "C_d: k comes from the file. Unchecked: constant C_d (k = 0).")
        self.k_value = QtWidgets.QDoubleSpinBox()
        self.k_value.setRange(-5.0, 5.0)
        self.k_value.setDecimals(4)
        self.k_value.setSingleStep(0.05)
        self.k_value.setSuffix(" /V")
        self.k_value.setToolTip("Entered C_d slope k (used with 'Use entered value' for C_d).")
        k_row = QtWidgets.QHBoxLayout()
        k_row.addWidget(self.cd_voltage_check)
        k_row.addWidget(self.k_value)
        form.addRow("R_l (applied)", self.r_l_spin)
        form.addRow("C_pz", c_pz_row)
        form.addRow("C_d (C_d0 at V_ref)", c_d_row)
        form.addRow("C_d slope k", k_row)
        form.addRow(self.loaded_label)
        form.addRow(self.include_comparisons)
        layout.addWidget(box)

        buttons = QtWidgets.QGridLayout()
        self.run_button = QtWidgets.QPushButton("Run")
        self.cancel_button = QtWidgets.QPushButton("Cancel")
        self.rl_button=QtWidgets.QPushButton('R_l fit')
        self.rl_button.setToolTip('Fixed current C_pz/C_d/k; unloaded Lag_l sweep 0 to 20 ms at 20 MHz. Reports frame-limited NOT_SETTLED records.')
        self.rl_button.clicked.connect(lambda:self.start_rl_fit())
        self.refit_button = QtWidgets.QPushButton("Refit")
        self.load_button = QtWidgets.QPushButton("Load parameters...")
        self.apply_button = QtWidgets.QPushButton("Apply entered parameters")
        self.export_button = QtWidgets.QPushButton("Export")
        self.save_params_button = QtWidgets.QPushButton("Save parameters...")
        self.open_button = QtWidgets.QPushButton("Open session...")
        self.folder_button = QtWidgets.QPushButton("Open results folder")
        self.shared_button = QtWidgets.QPushButton("Test shared C_d (ADC)")
        self.shared_button.setToolTip("Fit one C_d0 and slope k for every channel of the selected sensor's ADC in "
                                      "this session (one C_pz per channel) and compare with the individual fits.")
        for index, button in enumerate((self.run_button, self.cancel_button, self.refit_button, self.load_button,
                                        self.apply_button, self.export_button, self.save_params_button,
                                        self.open_button, self.folder_button, self.shared_button,self.rl_button)):
            buttons.addWidget(button, index // 3, index % 3)
        layout.addLayout(buttons)
        self.run_button.clicked.connect(lambda: self.start())
        self.cancel_button.clicked.connect(self.cancel)
        self.refit_button.clicked.connect(lambda: self.refit())
        self.load_button.clicked.connect(lambda: self.load_parameters())
        self.apply_button.clicked.connect(lambda: self.apply_parameters())
        self.export_button.clicked.connect(lambda: self.export())
        self.save_params_button.clicked.connect(lambda: self.save_parameters())
        self.open_button.clicked.connect(lambda: self.open_session())
        self.folder_button.clicked.connect(self.open_folder)
        self.shared_button.clicked.connect(lambda: self.test_shared_cd())
        self.survey_button=QtWidgets.QPushButton('ADC C_d survey')
        self.survey_button.setToolTip('Measure and individually fit every valid route of the selected ADC, then compare a shared C_d. No pooled value is applied. The per-route fits update the latest V2 parameters used by the force tabs; a failed route replaces an earlier accepted fit.')
        self.survey_button.clicked.connect(lambda:self.start(survey_adc=int(self.adc_combo.currentData())))
        self.survey_compare_button=QtWidgets.QPushButton('View ADC surveys')
        self.survey_compare_button.clicked.connect(lambda:self.show_surveys())
        survey_actions=QtWidgets.QHBoxLayout();survey_actions.addWidget(self.survey_button);survey_actions.addWidget(self.survey_compare_button)
        layout.addLayout(survey_actions)
        self.survey_label=QtWidgets.QLabel();self.survey_label.setWordWrap(True);layout.addWidget(self.survey_label)

        box = QtWidgets.QGroupBox("Compare with fitted parameters")
        form = QtWidgets.QFormLayout(box)
        self.snapshot_combo = QtWidgets.QComboBox()
        self.cmp_spi_spin = QtWidgets.QDoubleSpinBox()
        self.cmp_spi_spin.setRange(vt.MIN_SPI_HZ / 1e3, vt.MAX_SPI_HZ / 1e3)
        self.cmp_spi_spin.setDecimals(0)
        self.cmp_spi_spin.setSuffix(" kHz")
        self.cmp_spi_spin.setValue(20000)
        self.cmp_lag_l_spin = QtWidgets.QDoubleSpinBox()
        self.cmp_lag_m_spin = QtWidgets.QDoubleSpinBox()
        for spin in (self.cmp_lag_l_spin, self.cmp_lag_m_spin):
            spin.setRange(0.0, vt.MAX_LAG_US)
            spin.setDecimals(3)
            spin.setSuffix(" us")
        self.cmp_lag_m_spin.setValue(5.0)
        self.compare_button = QtWidgets.QPushButton("Measure and compare")
        self.compare_label = QtWidgets.QLabel("")
        self.compare_label.setWordWrap(True)
        form.addRow("Parameter snapshot", self.snapshot_combo)
        form.addRow("SPI rate", self.cmp_spi_spin)
        form.addRow("T_l_lag (Lag_l)", self.cmp_lag_l_spin)
        form.addRow("T_m_lag (Lag_m)", self.cmp_lag_m_spin)
        form.addRow(self.compare_button)
        form.addRow(self.compare_label)
        layout.addWidget(box)
        self.compare_button.clicked.connect(lambda: self.measure_and_compare())
        for spin in (self.cmp_spi_spin, self.cmp_lag_l_spin, self.cmp_lag_m_spin):
            spin.valueChanged.connect(self._compare_preview)
        self.snapshot_combo.currentIndexChanged.connect(self._compare_preview)

        self.message_label = QtWidgets.QLabel("")
        self.message_label.setWordWrap(True)
        self.message_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.message_label)
        layout.addStretch(1)
        for label in (self.status_label, self.matrix_label, self.message_label, self.compare_label, self.r_m_label):
            label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.adc_combo.setCurrentIndex(1)
        self._adc_changed()
        self.add_route()

    def _adc_changed(self) -> None:
        adc = self.adc_combo.currentData()
        self.channel_combo.clear()
        for channel in settings_module.routed_channels(adc):
            self.channel_combo.addItem("Channel %d" % channel, channel)
        index = self.channel_combo.findData(5)
        self.channel_combo.setCurrentIndex(max(index, 0))

    # ------------------------------------------------------------------------------ routes
    def routes(self) -> List[tuple]:
        return [self.route_list.item(i).data(QtCore.Qt.ItemDataRole.UserRole) for i in range(self.route_list.count())]

    def add_route(self, route=None) -> None:
        route = tuple(route) if route else (int(self.adc_combo.currentData()), int(self.channel_combo.currentData()))
        if route in self.routes():
            return
        item = QtWidgets.QListWidgetItem("ADC %d channel %d" % route)
        item.setData(QtCore.Qt.ItemDataRole.UserRole, route)
        self.route_list.addItem(item)
        self.route_list.setCurrentItem(item)
        self.refresh_state()

    def remove_route(self) -> None:
        row = self.route_list.currentRow()
        if row >= 0:
            self.route_list.takeItem(row)
        self.refresh_state()

    def selected_route(self) -> Optional[tuple]:
        item = self.route_list.currentItem()
        return item.data(QtCore.Qt.ItemDataRole.UserRole) if item else None

    def bias_for(self, adc: int, channel: int):
        settings = self.window.settings
        key = settings_module.key(adc, channel)
        source = ("CapTest settings R_bias table %s (configured override)" % key
                  if key in getattr(settings, "bias", {}) else "CapTest default R_bias of ADC %d" % adc)
        return float(settings.r_bias(adc, channel)), source

    def _route_selected(self) -> None:
        route = self.selected_route()
        if route is None:
            self.r_m_label.setText("")
        else:
            r_m, source = self.bias_for(*route)
            self.r_m_label.setText("A%d:%d  R_m = %.4g kOhm  (%s)" % (route[0], route[1], r_m / 1e3, source))
        self.show_view()

    # ------------------------------------------------------------------------------ matrix
    def _floats(self, text: str) -> List[float]:
        out = []
        for part in text.replace(";", ",").split(","):
            part = part.strip()
            if part:
                out.append(float(part))
        return out

    def apply_preset(self, key: str, append: bool = False) -> None:
        try:
            rates = [int(round(v * 1e6)) for v in self._floats(self.spi_rates_edit.text())]
            lags = self._floats(self.lags_edit.text())
        except ValueError:
            self.matrix_label.setText("Preset values must be numbers separated by commas.")
            return
        conditions = vt.preset_conditions(key, rates, lags, float(self.fixed_lag_m_spin.value()))
        if not append:
            self.matrix.setRowCount(0)
        for cond in conditions:
            self._append_row(cond)
        self.update_preview()

    def _append_row(self, cond: vt.Condition) -> None:
        self.matrix.blockSignals(True)
        row = self.matrix.rowCount()
        self.matrix.insertRow(row)
        values = ["%g" % (cond.spi_hz / 1e6), "%g" % cond.lag_m_us, "%g" % cond.lag_l_us, cond.scenario]
        for column in range(len(COLUMNS)):
            item = QtWidgets.QTableWidgetItem(values[column] if column < len(values) else "")
            if column not in EDITABLE:
                item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            self.matrix.setItem(row, column, item)
        self.matrix.blockSignals(False)

    def add_custom_row(self) -> None:
        self._append_row(vt.Condition(20_000_000, 2.0, 0.0, "custom"))
        self.update_preview()

    def remove_row(self) -> None:
        row = self.matrix.currentRow()
        if row >= 0:
            self.matrix.removeRow(row)
        self.update_preview()

    def clear_rows(self) -> None:
        self.matrix.setRowCount(0)
        self.update_preview()

    def conditions(self) -> List[vt.Condition]:
        """Rows of the matrix (custom when a timing cell was edited), deduplicated."""
        out = []
        for row in range(self.matrix.rowCount()):
            try:
                spi = int(round(float(self.matrix.item(row, 0).text()) * 1e6))
                lag_m = float(self.matrix.item(row, 1).text())
                lag_l = float(self.matrix.item(row, 2).text())
            except (AttributeError, ValueError):
                continue
            scenario = self.matrix.item(row, 3).text() or "custom"
            out.append(vt.Condition(spi, lag_m, lag_l, scenario))
        return vt.build_matrix(out)

    def _remember_timing(self):
        if self._building:return
        self.window.settings.acquisition_timing['v2_test'] = dict(
            conditions=[dict(spi_hz=c.spi_hz, lag_m_us=c.lag_m_us, lag_l_us=c.lag_l_us,
                             scenario=c.scenario) for c in self.conditions()],
            first_clock_delay_ns=self.fcd_spin.value(), park_frames=self.park_spin.value())

    def apply_settings(self, settings):
        saved = settings.acquisition_timing.get('v2_test', {})
        self._building = True
        self.fcd_spin.setValue(saved.get('first_clock_delay_ns', 25))
        self.park_spin.setValue(saved.get('park_frames', 64))
        self.matrix.setRowCount(0)
        conditions = saved.get('conditions')
        self._building = False
        if conditions is None:
            self.apply_preset('production')
        else:
            for condition in conditions:self._append_row(vt.Condition(**condition))
        self.update_preview()

    def setup(self) -> vt.V2TestSetup:
        settling = vt.SettlingCriteria(window_samples=int(self.window_spin.value()))
        return vt.V2TestSetup(routes=self.routes(), conditions=self.conditions(), repeats=int(self.repeats_spin.value()),
                              rest_s=float(self.rest_spin.value()), park_frames=int(self.park_spin.value()),
                              first_clock_delay_ns=int(self.fcd_spin.value()),
                              sclk_high_fraction=float(self.duty_spin.value()), r_l_ohm=float(self.r_l_spin.value()) * 1e9,
                              settling=settling, max_record_s=float(self.max_time_spin.value()),
                              pilot=self.pilot_check.isChecked())

    def update_preview(self) -> None:
        if self._building:
            return
        self._remember_timing()
        setup = self.setup()
        self.matrix.blockSignals(True)
        seen = {}
        bad = 0
        for row in range(self.matrix.rowCount()):
            try:
                cond = vt.Condition(int(round(float(self.matrix.item(row, 0).text()) * 1e6)),
                                    float(self.matrix.item(row, 1).text()), float(self.matrix.item(row, 2).text()),
                                    self.matrix.item(row, 3).text())
            except (AttributeError, ValueError):
                self._set_cells(row, ["", "", "", "", "", "", "not a number"])
                bad += 1
                continue
            p = vt.timing_preview(cond, setup)
            check = "; ".join(p.problems) if p.problems else ("duplicate of row %d" % (seen[cond.key] + 1)
                                                               if cond.key in seen else "ok")
            seen.setdefault(cond.key, row)
            bad += bool(p.problems)
            self._set_cells(row, [vt.format_hz(cond.actual_spi_hz), "%.3f" % (p.t_cs_l_s * 1e6),
                                  "%.3f" % (p.t_cs_m_s * 1e6), "%.3f" % (p.t_l_s * 1e6), "%.3f" % (p.t_m_s * 1e6),
                                  check])
        self.matrix.blockSignals(False)
        n = len(self.conditions())
        self.matrix_label.setText("%d distinct cells x %d repeats per sensor%s. CS periods are planning estimates "
                                  "(16 clocks + guard + lag + about %d ns overhead); the analysis uses the recorded "
                                  "timestamps." % (n, self.repeats_spin.value(),
                                                   (", %d invalid row(s)" % bad) if bad else "",
                                                   vt.PLANNING_OVERHEAD_NS))
        self.refresh_state()

    def _set_cells(self, row: int, values: List[str]) -> None:
        for offset, value in enumerate(values):
            item = self.matrix.item(row, 4 + offset)
            if item is not None:
                item.setText(value)

    # ------------------------------------------------------------------------------ state
    def is_busy(self) -> bool:
        return self.running is not None

    def owns_job(self) -> bool:
        return self.running is not None

    def _board_state(self):
        """(ready, text) for acquisition."""
        w = self.window
        if w.session is None:
            return False, "Not connected. Saved sessions can still be opened and refitted."
        if not w.firmware_is_ready():
            return False, "The capacitance-test firmware is not running; acquisition is disabled."
        version = getattr(getattr(w.firmware, "status", None), "version", "")
        if vt.firmware_version_tuple(version) < vt.v2_protocol.V2_MIN_FIRMWARE:
            return False, ("V2 Fit needs CapTest firmware %s or newer with the capv2 two-lag capability "
                           "(independent Lag_m and Lag_l); the board runs %s. Use 'Flash test firmware'. A single "
                           "common gap is never substituted." % (".".join(map(str, vt.v2_protocol.V2_MIN_FIRMWARE)),
                                                                   version or "unknown"))
        busy = w.worker is not None and w.worker.isRunning()
        if busy and not self.is_busy():
            return False, "Another workflow is using the board."
        if w.is_force_busy():
            return False, "Force capture is using the board."
        return True, "Connected: CapTest firmware %s (capv2 two-lag capability required at start)." % version

    def refresh_state(self, _ready=None) -> None:
        if not hasattr(self, "view_combo"):
            return
        ready, text = self._board_state()
        running = self.is_busy()
        self.status_label.setText(text if not running else "Running ... (Cancel parks the board on Vmid)")
        self.status_label.setStyleSheet("" if ready or running else "color: #b35900; font-weight: bold;")
        setup = self.setup()
        matrix_ok = bool(setup.conditions) and all(not vt.validate_condition(c, setup) for c in setup.conditions)
        self.run_button.setEnabled(ready and not running and matrix_ok and bool(setup.routes))
        self.rl_button.setEnabled(ready and not running and bool(setup.routes))
        self.survey_button.setEnabled(ready and not running and matrix_ok)
        self.survey_compare_button.setEnabled(not running)
        self.cancel_button.setEnabled(running)
        has_session = self.session is not None and bool(self.session.transients)
        for button in (self.refit_button, self.apply_button, self.export_button, self.shared_button):
            button.setEnabled(has_session and not running)
        self.save_params_button.setEnabled(self.session is not None and bool(self.session.snapshots) and not running)
        self.open_button.setEnabled(not running)
        self.load_button.setEnabled(not running)
        self.compare_button.setEnabled(ready and not running and self.current_snapshot() is not None)
        for widget in (self.matrix, self.route_list, self.add_route_button, self.remove_route_button,
                       *self.preset_buttons.values(), self.add_row_button, self.remove_row_button,
                       self.clear_rows_button, self.repeats_spin, self.rest_spin, self.window_spin, self.park_spin,
                       self.fcd_spin, self.duty_spin, self.max_time_spin, self.r_l_spin, self.pilot_check):
            widget.setEnabled(not running and not (self.window.worker is not None and self.window.worker.isRunning())
                              and not self.window.is_force_busy())

    def _show_message(self, text: str) -> None:
        self.message_label.setText(text)

    # ------------------------------------------------------------------------------ jobs
    def start_rl_fit(self):
        from . import v2_rl_fit
        ready,text=self._board_state()
        if not ready or self.running:
            self._show_message(text);return False
        fixed={};source=self.window.force_panel.source_for('V2')
        records=copy.deepcopy(source._entries) if source is not None else {}
        for key,snap in self.loaded.items():
            if snap.status==['ACCEPTED'] and not snap.mapped_from:records[key]=v2_io.route_document(snap)
        try:
            for route in self.routes():
                key='%d:%d'%route
                snap=(self.session.latest_snapshot(route) if self.session else None) or self.loaded.get(key)
                if snap is not None:
                    if snap.status!=['ACCEPTED']:raise ValueError('Current electrical fit is not ACCEPTED for '+key)
                    if snap.params.r_m_ohm!=self.bias_for(*route)[0]:raise ValueError('R_m changed for '+key)
                    if snap.mapped_from:raise ValueError('Mapped parameters require a fresh electrical fit for '+key)
                    fixed[route]=snap.params;records[key]=v2_io.route_document(snap)
                elif source is not None and route in source._models:
                    fixed[route]=source._models[route].params;records[key]=copy.deepcopy(source._entries[key])
                else:raise ValueError('Load or measure a current V2 electrical fit for '+key)
                from . import array_labels
                array_labels.check_entry(records[key],self.window.settings.array_labels,array_labels.connector_for_adc(route[0]))
                if fixed[route].r_m_ohm!=self.bias_for(*route)[0]:raise ValueError('R_m changed for '+key)
            if not fixed:raise ValueError('Select at least one sensor')
            if not self.window.connected_arrays.ready(list(fixed)):return False
            setup=self.setup();setup.conditions=[vt.Condition(20_000_000,0.,lag,'r_l_fit') for lag in v2_rl_fit.LAGS_US]
            setup.max_frames=32768;setup.max_record_s=600.;setup.pilot=False
            session=vt.V2Session(self.window.driver.id,self.window.settings.vref,setup,
                board_instance=self.window.force_panel.instance(),array_labels=self.window.settings.array_labels,
                origin='simulated' if self.window.sim_check.isChecked() else 'hardware')
            settings=self.window.force_display.settling_settings()
        except Exception as exc:
            self._show_message('Cannot fit R_l: '+str(exc));return False
        gains={}
        for route in fixed:
            gains[route]=self.window.force_panel.d33_spin.value()*1e-12
            group=self.window.force_panel.group_map.group_of(route)
            if source is not None and group is not None:
                from . import force_display
                try:gains[route]=force_display.parameters_from_calibration(source,self.window.force_panel.group_map,
                    group.group_id,self.window.settings,partial=True,voltage_only=True,current_d33=gains[route]).d33
                except ValueError:pass
        self._rl_session=session;self.running='r_l_fit'
        def job(measurement):
            value=v2_rl_fit.run(measurement.client,session,fixed,clock=measurement.clock,settings=settings,
                should_stop=measurement.should_stop,log=measurement.on_log,
                display_gain_c_per_n=gains)
            value['latest_path']=str(v2_rl_fit.publish(session,value['routes'],records,force_state=source.document.get('force_state') if source is not None else None))
            return value
        if not self.window.start_job(job,acquisition='v2_test'):
            self.running=None;return False
        self._show_message('Measuring R_l; leave every selected sensor unloaded. Raw records are saved per condition.')
        self.refresh_state();return True

    def _rl_finished(self,value,*,notify=True):
        lines=['R_l fit; fixed current C_pz, C_d0 and k.',
            'Uncertainty: Gaussian weighted residual profile (95% delta chi-square 3.841); local Jacobian SE; residual independence assumed.']
        points=[]
        for name,row in value['routes'].items():
            def describe(result):
                v=result.get('r_l_ohm')
                return ('> ' if result.get('status')=='LOWER_BOUND' else '')+('%.5g GOhm'%(v/1e9) if v else result.get('status','unavailable'))+(' +/- %.3g GOhm SE'%(result['se_ohm']/1e9) if result.get('se_ohm') else '')
            lines.append('%s: %s; all lags %s; <=2 ms %s; selected %s; %s'%(name,row['status'],
                describe(row['all_lags']),describe(row['short_lags']),row['selection'],', '.join(row['flags']) or 'no model flags'))
            lines.append('  Exclude first %g s: %s; lower-bound display effect at 500 Hz: %s mN/s per LSB (d33 %g pC/N)'%
                (row['exclude_first_s'],describe(row['excluded_early_fit']),row.get('display_effect_mn_per_s_per_lsb') if row.get('display_effect_at_500hz_supported') else 'unsupported at 500 Hz',row['display_gain_c_per_n']*1e12))
            for lag,result in row['per_lag'].items():lines.append('  Lag_l %g ms: %s'%(float(lag)/1000,describe(result)))
            lines.append('  All-lag residual RMS %.4g mV; trend corr %.4g (limit 0.3)'%
                (row['all_lags'].get('rms_v',float('nan'))*1000,row['all_lags'].get('residual_trend_r',float('nan'))))
            lines.append('  Records: '+', '.join(sorted({r['status'] for r in row['records']})))
            excluded=[r for r in row['records'] if r['status']!='SETTLED']
            if excluded:lines.append('  Excluded Lag_l: '+', '.join('%g ms'%v for v in sorted({r['lag_l_us']/1000 for r in excluded}))+': NOT_SETTLED or invalid; see raw session for limits/reasons.')
            points.append((name,row['vinf_vs_lag']))
        lines.append('Saved '+value['latest_path']);self._show_message('\n'.join(lines))
        if not hasattr(self,'rl_plot'):
            self.rl_plot=pg.PlotWidget(title='Settled V_inf versus measured T_l (report only)')
            self.rl_plot.setLabel('bottom','Measured T_l',units='ms');self.rl_plot.setLabel('left','V_inf',units='V')
            self.workspace.layout().addWidget(self.rl_plot);self.rl_plot.addLegend()
        self.rl_plot.clear()
        for i,(name,values) in enumerate(points):
            self.rl_plot.plot([r['t_l_s']*1000 for r in values],[r['v_inf_v'] for r in values],
                pen=pg.mkPen(COLORS[i%len(COLORS)]),symbol='o',name=name)
        if notify:
            self.window.force_panel.v2_latest_published(value['latest_path'],acquired=True,error='')
            self.window.force_display.refresh_state()

    def _fit_modes(self) -> dict:
        """Modes and entered values; a 'loaded' value is looked up per route (``V2Session.loaded_for``)."""
        def value(mode_combo, spin):
            mode = mode_combo.currentData()
            if mode == v2_fit.ENTERED:
                return mode, float(spin.value()) * 1e-12
            return mode, None
        pz_mode, pz = value(self.c_pz_mode, self.c_pz_value)
        d_mode, d = value(self.c_d_mode, self.c_d_value)
        voltage = self.cd_voltage_check.isChecked()
        k = float(self.k_value.value()) if (voltage and d_mode == v2_fit.ENTERED) else None
        return {"c_pz_mode": pz_mode, "c_pz_value_f": pz, "c_d_mode": d_mode, "c_d_value_f": d,
                "cd_voltage_dependent": voltage, "k_cd_per_v": k}

    def _uses_loaded(self, modes: dict) -> bool:
        return v2_fit.LOADED in (modes["c_pz_mode"], modes["c_d_mode"])

    def start(self,*,survey_adc=None) -> bool:
        ready, text = self._board_state()
        setup = self.setup()
        if survey_adc is not None:
            from dataclasses import replace
            from .settings import routed_channels
            setup=replace(setup,routes=[(survey_adc,ch) for ch in routed_channels(survey_adc)])
        if not ready or self.is_busy():
            self._show_message("Cannot start: " + text)
            return False
        problems = [p for c in setup.conditions for p in vt.validate_condition(c, setup)]
        if not setup.conditions or not setup.routes or problems:
            self._show_message("Cannot start: %s" % ("; ".join(sorted(set(problems))) or "no sensor or no timing cell"))
            return False
        modes = self._fit_modes()
        if survey_adc is not None:
            modes.update(c_pz_mode=v2_fit.FIT,c_d_mode=v2_fit.FIT,c_pz_value_f=None,c_d_value_f=None,k_cd_per_v=None,cd_voltage_dependent=True)
        if self._uses_loaded(modes):
            missing = [r for r in setup.routes if "%d:%d" % tuple(r) not in self.loaded]
            if missing:
                self._show_message("Cannot start: 'Use loaded value' needs parameters loaded for every tested "
                                   "channel; missing for %s (parameters of one channel are never applied to "
                                   "another)." % ", ".join("A%d:%d" % tuple(r) for r in missing))
                return False
        w = self.window
        if not w.connected_arrays.ready(setup.routes):
            return False
        session = vt.V2Session(w.driver.id, float(w.settings.vref), setup, board_instance=w.force_panel.instance() if w.force_panel else w.port_in_use or "",
                               array_labels=w.settings.array_labels, origin="simulated" if w.sim_check.isChecked() else "hardware")
        for snap in self.loaded.values():
            session.set_loaded(snap)
        bias = self.bias_for
        panel = self

        def job(measurement):
            result=vt.run_session(measurement.client, session, clock=measurement.clock, bias_lookup=bias,
                                  log=measurement.on_log,
                                  progress=lambda d, t, text: panel.progress_text.emit("%d/%d  %s" % (d, t, text)),
                                  should_stop=measurement.should_stop, on_transient=panel.transient_ready.emit,
                                  on_fit=lambda route, fit: panel.fit_ready.emit(route, fit), fit_modes=modes)
            if survey_adc is not None:
                from . import v2_cd_survey
                panel._survey_result=v2_cd_survey.build_survey(result,survey_adc,should_stop=measurement.should_stop,
                    progress=panel.progress_text.emit)
                panel._survey_path=v2_cd_survey.append_survey(panel._survey_result)
            return result

        if survey_adc is not None:
            self._survey_result=None;self._survey_path=None
            self.survey_label.setStyleSheet('')
            self.survey_label.setText('Acquiring every valid route of ADC %d ...'%survey_adc)
        self.session = session
        self.running = "survey" if survey_adc is not None else "run"
        self.view_combo.clear()
        if not w.start_job(job, acquisition='v2_test'):
            self.running = None
            self._show_message("Could not start: the board is busy or not ready.")
            self.refresh_state()
            return False
        self._show_message("Running %d sensor(s) x %d cells x %d repeats ..." % (len(setup.routes),
                                                                              len(setup.conditions), setup.repeats))
        self.refresh_state()
        return True

    def cancel(self) -> None:
        if self.is_busy():
            self.window.stop_job()
            self._show_message("Cancelling: the current wait ends, the board parks on Vmid, the SPI clock is restored.")

    def job_finished(self, value, error: str) -> None:
        kind, self.running = self.running, None
        if (kind in ('run','survey') and self.session is not None and
                (isinstance(value, vt.V2Session) or any('route' in row for row in self.session.analyses))):
            self._save_latest(acquired=True)     # also after a cancelled run: finished routes are already published
        if kind=='r_l_fit' and isinstance(value,dict) and value.get('purpose')=='r_l_fit':
            self.session=self._rl_session;self._refresh_snapshots();self._refresh_views(select_last=True)
            self._rl_finished(value);self.refresh_state();return
        if isinstance(value, vt.V2Session):
            self._show_message("Run finished: %d transients saved in %s" % (len(value.transients), value.folder))
            if kind=='survey':
                record=getattr(self,'_survey_result',None)
                if record is not None:
                    self.survey_label.setText('ADC %d: %s. Survey saved: %s'%(record['adc'],record['verdict'],self._survey_path))
                    self._show_message(self.survey_label.text())
        elif isinstance(value, vt.ComparisonResult):
            self._show_message(value.label)
            self.compare_label.setText(self._comparison_text(value))
        else:
            self._show_message("%s did not complete: %s" % ("R_l fit" if kind=="r_l_fit" else "ADC C_d survey" if kind=="survey" else "Run" if kind == "run" else "Measure and compare",
                                                           error or "stopped"))
            if kind=='r_l_fit':
                self._show_message(self.message_label.text()+' Raw records retained: '+str(self._rl_session.folder))
            if kind=='survey':
                folder=self.session.folder if self.session is not None else None
                self.survey_label.setStyleSheet('color: #dc5149;')
                self.survey_label.setText(self.message_label.text()+(' Raw session retained: '+str(folder) if folder else ''))
        self._refresh_views()
        self.refresh_state()

    def _save_latest(self, *, acquired=False):
        """Write the latest V2 parameters and hand them to the force tabs."""
        if self.session is None:return False
        simulated=self.session.origin=='simulated'
        try:
            v2_io.save_latest(self.session,self.session.layout_hash,simulated=simulated)
            self.latest_error=self.session.latest_error=''
            self.latest_error_label.setText(self.session.latest_notice)
        except (OSError,ValueError,v2_io.V2IoError) as exc:
            self.latest_error=self.session.latest_error='Latest V2 parameters could not be saved: '+str(exc)
            self.latest_error_label.setText(self.latest_error)
        saved=not self.latest_error
        if self.window.force_panel is not None and any('route' in row for row in self.session.analyses):
            self.window.force_panel.v2_latest_published(
                v2_io.latest_path(self.session.board_instance,simulated),acquired=acquired,error=self.latest_error)
        return saved

    def _on_transient(self, t: vt.V2Transient) -> None:
        self._refresh_views(select_last=True)

    def _on_fit(self, route, fit) -> None:
        self.latest_error=self.session.latest_error
        self.latest_error_label.setText(self.latest_error or self.session.latest_notice)
        self._refresh_snapshots()
        self._refresh_views()

    # ------------------------------------------------------------------------------ analysis
    def _require_session(self) -> bool:
        if self.session is None or not self.session.transients:
            self._show_message("No session: run one or open a saved session first.")
            return False
        return True

    def _analyse(self, kind: str) -> Optional[v2_fit.FitResult]:
        if self.window.session is not None and not self.window.connected_arrays.ready():
            return None
        if not self._require_session():
            return None
        route = self.selected_route() or self.session.transients[0].route
        if "%d:%d" % tuple(route) not in self.session.routes_info:
            self._show_message("No records of A%d:%d in this session." % tuple(route))
            return None
        modes = self._fit_modes()
        key = "%d:%d" % tuple(route)
        for snap in self.loaded.values():
            self.session.loaded.setdefault("%d:%d" % tuple(snap.route), snap)
        loaded = self.session.loaded.get(key)
        try:
            cfg = vt.fit_config_for(self.session, route, **modes)
            cfg.r_l_ohm = float(self.r_l_spin.value()) * 1e9
            result, snap = self.session.analyse_route(
                route, cfg, kind=kind, include_comparisons=self.include_comparisons.isChecked() and kind == "refit",
                source_fingerprint=loaded.source_fingerprint if loaded and self._uses_loaded(modes) else "")
        except (ModelError, vt.V2TestError) as exc:
            self._show_message("Cannot analyse: %s" % exc)
            return None
        if self.session.folder is not None:
            try:
                self.session.save()
            except OSError as exc:
                self._show_message("Analysis done, but the session could not be saved: %s" % exc)
        self._refresh_snapshots()
        self._refresh_views()
        self._show_message("%s A%d:%d: %s" % (kind.capitalize(), route[0], route[1], result.summary()))
        self._save_latest()
        return result

    def test_shared_cd(self) -> Optional[v2_fit.SharedCdResult]:
        """Shared C_d0 and k for the channels of the selected sensor's ADC (fit-mode C_d only)."""
        if not self._require_session():
            return None
        route = self.selected_route() or self.session.transients[0].route
        adc = int(route[0])
        routes = sorted({t.route for t in self.session.transients if t.route[0] == adc and t.purpose == "fit"
                         and t.usable_for_fit()})
        if len(routes) < 2:
            self._show_message("The shared C_d test needs at least two channels of ADC %d with usable records "
                               "in this session." % adc)
            return None
        modes = self._fit_modes()
        modes.update(c_d_mode=v2_fit.FIT, c_d_value_f=None, k_cd_per_v=None)
        try:
            configs = {}
            for r in routes:
                cfg = vt.fit_config_for(self.session, r, **modes)
                cfg.r_l_ohm = float(self.r_l_spin.value()) * 1e9
                configs[r] = cfg
            result = self.session.analyse_shared_cd(adc, configs)
        except (ModelError, vt.V2TestError) as exc:
            self._show_message("Cannot test a shared C_d: %s" % exc)
            return None
        if self.session.folder is not None:
            try:
                self.session.save()
            except OSError as exc:
                self._show_message("Shared C_d test done, but the session could not be saved: %s" % exc)
        self._refresh_snapshots()
        self._refresh_views()
        self._show_message(result.summary().replace("\n", "; "))
        return result

    def show_surveys(self,path=None):
        from . import v2_cd_survey
        path=Path(path) if path else v2_cd_survey.default_path(self.window.force_panel.instance())
        try:records=v2_cd_survey.load_surveys(path)
        except (OSError,ValueError) as exc:
            self.survey_label.setText('Cannot read surveys: '+str(exc));return None
        dialog=QtWidgets.QDialog(self);dialog.setWindowTitle('ADC C_d surveys');dialog.resize(1000,650)
        layout=QtWidgets.QVBoxLayout(dialog)
        note=QtWidgets.QLabel('Phase A evidence only. Compare arrays and acquisition days per ADC. No pooled ADC parameters are applied.');note.setWordWrap(True);layout.addWidget(note)
        selector=QtWidgets.QComboBox()
        for adc in (1,2,3,4):selector.addItem('ADC %d'%adc,adc)
        selector.setCurrentIndex(selector.findData(int(self.adc_combo.currentData())));layout.addWidget(selector)
        table=QtWidgets.QTableWidget(0,8)
        table.setHorizontalHeaderLabels(['Acquired UTC','Connector / label','Origin','Routes','C_d0 ± SE (pF)','k_cd ± SE (/V)','Max RMS (LSB)','Verdict'])
        table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(table,2)
        details=QtWidgets.QPlainTextEdit();details.setReadOnly(True);layout.addWidget(details,1)
        rows=[]
        def number(value,scale=1.):return 'unavailable' if value is None else '%.4g'%(value*scale)
        def fill(*_):
            rows[:]=[r for r in records if r['adc']==selector.currentData()]
            table.setRowCount(len(rows));details.clear()
            for i,row in enumerate(rows):
                shared=row.get('shared') or {};rms=[v for v in shared.get('rms_lsb',{}).values() if v is not None]
                cells=[str(row.get('date','')),str(row['connector'])+' / '+str(row['array_label']),row['origin'],
                    '%d / %d'%(sum('ACCEPTED' in r['status'] for r in row['per_route'].values()),len(row['expected_routes'])),
                    number(shared.get('c_d_f'),1e12)+' ± '+number(shared.get('c_d_se_f'),1e12),
                    number(shared.get('k_cd_per_v'))+' ± '+number(shared.get('k_se_per_v')),
                    number(max(rms) if rms else None),row['verdict']]
                for col,text in enumerate(cells):
                    item=QtWidgets.QTableWidgetItem(text);item.setToolTip(str(row.get('acquired_at_range')))
                    table.setItem(i,col,item)
            if rows:table.selectRow(0)
        def select(row,*_):
            if 0<=row<len(rows):details.setPlainText(json.dumps(rows[row],indent=2))
        table.currentCellChanged.connect(select);selector.currentIndexChanged.connect(fill);fill()
        self.survey_dialog=dialog;dialog.show();return dialog

    def refit(self) -> Optional[v2_fit.FitResult]:
        """Refit saved raw data without reacquisition (a new analysis revision)."""
        return self._analyse("refit")

    def apply_parameters(self) -> Optional[v2_fit.FitResult]:
        """Rebuild predictions from entered/loaded values (a new revision; the fitted one is kept)."""
        return self._analyse("applied")

    def load_parameters(self, path=None, mapping_ok: bool = False) -> bool:
        if path is None:
            path, _ = open_result_file(self, "Load v2 parameters", str(vt.output_root(self.window.driver.id)),
                                                            "v2 parameters (*.json)")
        if not path:
            return False
        route = self.selected_route()
        if route is None:
            self._show_message("Select the sensor the parameters belong to.")
            return False
        try:
            record = v2_io.load_parameters(path)
            from .array_labels import connector_for_adc
            saved_labels = json.loads(record.snapshot_json)["array_labels"]
            connector = str(connector_for_adc(route[0]))
            if (self.window.session is not None and
                    saved_labels[connector] != self.window.settings.array_labels[connector]):
                raise ModelError("parameters were fitted on array %s, connector %s now has %s" %
                                 (saved_labels[connector], connector, self.window.settings.array_labels[connector]))
            mapped = None
            try:
                entry = record.route(*route)
            except ModelError:
                if not mapping_ok or len(record.routes) != 1:
                    raise ModelError("the file has no parameters for A%d:%d; map them explicitly" % tuple(route))
                mapped = record.routes[0].route
                entry = record.route(*route, mapped_from=mapped)
            r_m, source = self.bias_for(*route)
            if abs(entry.electrical.r_m_ohm - r_m) > 1e-9 * r_m and not mapping_ok:
                raise ModelError("the file's R_m %.6g ohm differs from the configured %.6g ohm" %
                                 (entry.electrical.r_m_ohm, r_m))
        except (OSError, ValueError, ModelError) as exc:
            self._show_message("Could not load %s: %s" % (path, exc))
            return False
        # The selected route, plus every other listed route the file has an exact entry for.
        entries = [(route, entry, mapped, r_m, source)]
        for other in self.routes():
            if tuple(other) == tuple(route):
                continue
            try:
                extra = record.route(*other)
            except ModelError:
                continue
            o_r_m, o_source = self.bias_for(*other)
            if abs(extra.electrical.r_m_ohm - o_r_m) <= 1e-9 * o_r_m:
                entries.append((tuple(other), extra, None, o_r_m, o_source))
        if self.session is None:
            w = self.window
            self.session = vt.V2Session(w.driver.id, float(w.settings.vref), self.setup(),
                array_labels=w.settings.array_labels,board_instance=w.force_panel.instance() if w.force_panel else "",
                origin="simulated" if w.sim_check.isChecked() else "hardware")
        selected = None
        for target, item, mapped_from, target_r_m, target_source in entries:
            params = ElectricalParams(item.electrical.c_pz_f, item.electrical.c_d_f, target_r_m, item.electrical.r_l_ohm,
                                      item.electrical.k_cd_per_v, item.electrical.v_cd_ref_v)
            snap = vt.snapshot_from_values(target, params, v2_fit.LOADED, v2_fit.LOADED, target_source,
                                           "file %s%s" % (Path(path).name,
                                                          (" mapped from %s" % mapped_from) if mapped_from else ""),
                                           record.sha256[:16], [item.status], item.t_m_range_s, item.t_l_range_s,
                                           list(item.spi_hz_range or []))
            snap.metadata.update(item.metadata)
            source_doc=json.loads(record.snapshot_json)
            snap.metadata.update(array_labels=saved_labels, origin=source_doc["origin"],
                board_instance=record.board_instance,layout_hash=source_doc["layout_hash"],mapping=source_doc["mapping"],voltage_span_v=record.voltage_span_v,
                **vt.arrays.route_identity(saved_labels,(item.adc,item.input)))
            snap.mapped_from = mapped_from or ""
            self.loaded["%d:%d" % tuple(target)] = snap
            self.session.add_snapshot(snap, kind="loaded", note="parameters loaded from %s for A%d:%d%s" % (
                path, target[0], target[1], (" (explicitly mapped from %s)" % mapped_from) if mapped_from else ""))
            self.session.set_loaded(snap)
            self.session.routes_info.setdefault("%d:%d" % tuple(target),
                                                {"r_m_ohm": target_r_m, "r_m_source": target_source})
            selected = selected or snap
        self._update_loaded_label(Path(path).name, record.sha256[:12])
        self._refresh_snapshots(select=selected.id)
        self._save_latest()
        self.refresh_state()
        return True

    def _update_loaded_label(self, name: str = "", sha: str = "") -> None:
        if not self.loaded:
            self.loaded_label.setText("No parameters loaded.")
            return
        parts = ["A%s: C_pz %.3f pF, C_d0 %.3f pF, k %.3f /V, R_l %.4g GOhm%s" % (
            key, snap.params.c_pz_f * 1e12, snap.params.c_d_f * 1e12, snap.params.k_cd_per_v, snap.params.r_l_ohm / 1e9,
            (" (mapped from %s)" % snap.mapped_from) if snap.mapped_from else "")
            for key, snap in sorted(self.loaded.items())]
        head = ("Loaded %s (sha %s). " % (name, sha)) if name else "Loaded parameters. "
        self.loaded_label.setText(head + "Per channel: " + "; ".join(parts))

    def save_parameters(self, path=None) -> Optional[str]:
        if self.window.firmware_is_ready() and not self.window.connected_arrays.ready():
            return None
        snap = self.current_snapshot()
        if snap is None:
            return None
        if path is None:
            start = str((Path(self.session.folder) if self.session.folder else vt.output_root(self.window.driver.id))
                        / ("v2_params_A%dCH%d.json" % snap.route))
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save v2 parameters", start, "JSON (*.json)")
        if not path:
            return None
        try:
            v2_io.save_parameters(path, [snap], board_instance=self.session.board_instance, vref=self.session.vref,
                                  array_labels=self.session.array_labels)
        except (OSError, ModelError) as exc:
            self._show_message("Could not save parameters: %s" % exc)
            return None
        self._show_message("Parameters saved: %s" % path)
        return str(path)

    def export(self, folder=None) -> Optional[dict]:
        if not self._require_session():
            return None
        if self.session.folder is None and folder is None:
            self.session.folder = v2_io.session_folder(self.session.board_id, self.session.created)
        try:
            paths = v2_io.export_session(self.session, folder)
            target = Path(paths["summary"]).parent
            png = target / "plots.png"
            self.image_area.grab().save(str(png))
            (target / "plots_metadata.txt").write_text(self.title_label.text() + "\n\n" + self.results_view.toPlainText(),
                                                       encoding="utf-8")
            paths["png"] = str(png)
        except OSError as exc:
            self._show_message("Export failed: %s" % exc)
            return None
        self._show_message("Exported %d files to %s" % (len(paths), target))
        return paths

    def open_session(self, path=None) -> bool:
        if self.is_busy():
            return False
        if path is None:
            path, _ = open_result_file(self, "Open v2_test session",
                                                            str(vt.output_root(self.window.driver.id)),
                                                            "v2_test session (session.json)")
        if not path:
            return False
        try:
            session = v2_io.load_session(path)
        except (OSError, ValueError, KeyError, v2_io.V2IoError, Exception) as exc:
            self._show_message("Could not open %s: %s" % (path, exc))
            return False
        self.session = session
        self.loaded = dict(session.loaded)
        self._update_loaded_label()
        self.route_list.clear()
        for key in session.routes_info:
            self.add_route(tuple(int(x) for x in key.split(":")))
        self._refresh_snapshots()
        self._refresh_views(select_last=any(row.get('kind')=='r_l_fit' for row in session.analyses))
        self._show_message("Opened %s: %d transients, %d analysis revisions, %d comparisons%s" % (
            path, len(session.transients), len(session.analyses), len(session.comparisons),
            ("; " + "; ".join(session.notes)) if session.notes else ""))
        rl_rows={'%d:%d'%tuple(row['route']):row['result'] for row in session.analyses if row.get('kind')=='r_l_fit'}
        if rl_rows:self._rl_finished(dict(routes=rl_rows,latest_path=str(path)),notify=False)
        self.refresh_state()
        return True

    def open_folder(self) -> None:
        folder = Path(self.session.folder) if self.session is not None and self.session.folder else \
            vt.output_root(self.window.driver.id)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(folder)))

    # ------------------------------------------------------------------------------ compare
    def current_snapshot(self) -> Optional[vt.ParamSnapshot]:
        if self.session is None:
            return None
        return self.session.snapshots.get(self.snapshot_combo.currentData())

    def _refresh_snapshots(self, select: Optional[str] = None) -> None:
        current = select or self.snapshot_combo.currentData()
        self.snapshot_combo.blockSignals(True)
        self.snapshot_combo.clear()
        if self.session is not None:
            for snap in self.session.snapshots.values():
                self.snapshot_combo.addItem(snap.label, snap.id)
        index = self.snapshot_combo.findData(current) if current else -1
        if index < 0:
            index = self.snapshot_combo.count() - 1
        self.snapshot_combo.setCurrentIndex(index)
        self.snapshot_combo.blockSignals(False)
        self._compare_preview()
        self.refresh_state()

    def compare_condition(self) -> vt.Condition:
        return vt.Condition(int(round(self.cmp_spi_spin.value() * 1e3)), float(self.cmp_lag_m_spin.value()),
                            float(self.cmp_lag_l_spin.value()), "comparison")

    def _compare_preview(self) -> None:
        snap = self.current_snapshot()
        cond = self.compare_condition()
        p = vt.timing_preview(cond, self.setup())
        if snap is None:
            self.compare_label.setText("Fit, apply or load parameters first.")
            return
        notes = []
        if snap.t_m_range_s and not snap.t_m_range_s[0] * 0.98 <= p.t_m_s <= snap.t_m_range_s[1] * 1.02:
            notes.append("T_m outside the fitted range (extrapolation)")
        if snap.t_l_range_s and not snap.t_l_range_s[0] * 0.98 <= p.t_l_s <= snap.t_l_range_s[1] * 1.02:
            notes.append("T_l outside the fitted range (extrapolation)")
        self.compare_label.setText("%s; expected T_l %.3f us, T_m %.3f us (estimate). Parameters stay frozen (%s)%s%s"
                                   % (cond.label, p.t_l_s * 1e6, p.t_m_s * 1e6, snap.id[:8],
                                      ("; " + "; ".join(notes)) if notes else "",
                                      ("; " + "; ".join(p.problems)) if p.problems else ""))

    def measure_and_compare(self) -> bool:
        ready, text = self._board_state()
        snap = self.current_snapshot()
        if not ready or self.is_busy() or snap is None:
            self._show_message("Cannot compare: %s" % (text if not ready else "no parameter snapshot"))
            return False
        cond = self.compare_condition()
        problems = vt.validate_condition(cond, self.session.setup)
        if problems:
            self._show_message("Cannot compare: " + "; ".join(problems))
            return False
        w = self.window
        session = self.session
        current = self.bias_for(*snap.route)
        panel = self

        def job(measurement):
            return vt.measure_and_compare(measurement.client, session, snap, cond, clock=measurement.clock,
                                          log=measurement.on_log,
                                          should_stop=measurement.should_stop, on_transient=panel.transient_ready.emit,
                                          current_r_m=current)

        self.running = "compare"
        if not w.start_job(job, acquisition='v2_test'):
            self.running = None
            self._show_message("Could not start: the board is busy or not ready.")
            self.refresh_state()
            return False
        self._show_message("Measure and compare: fresh unloaded measurement at %s with frozen %s ..." % (cond.label, snap.id[:8]))
        self.refresh_state()
        return True

    def _comparison_text(self, c: vt.ComparisonResult) -> str:
        b = c.baseline
        parts = ["RMS %.3f mV (%.2f LSB, %d transitions), independent of the fitting RMS" % (c.rms_v * 1e3, c.rms_lsb, c.n),
                 "V_inf %.4f V%s" % (b["v_inf_new"], (" (fit %.4f V, shift %+.2f mV)" % (b["v_inf_ref"], b["v_inf_shift"] * 1e3))
                                    if b.get("v_inf_ref") is not None else " (no fit record at this timing)"),
                 "V_vmid %.4f V%s" % (b["v_vmid_new"], (" (fit %.4f V, shift %+.2f mV)" % (b["v_vmid_ref"], b["v_vmid_shift"] * 1e3))
                                     if b.get("v_vmid_ref") is not None else "")]
        if c.flags:
            parts.append("flags " + "+".join(c.flags))
        if c.extrapolation:
            parts.append("extrapolation: " + "; ".join(c.extrapolation))
        return ". ".join(parts)

    # ------------------------------------------------------------------------------ workspace
    def _build_workspace(self) -> None:
        self.workspace = QtWidgets.QWidget()
        right = QtWidgets.QVBoxLayout(self.workspace)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("View:"))
        self.view_combo = QtWidgets.QComboBox()
        self.view_combo.currentIndexChanged.connect(lambda _i: self.show_view())
        top.addWidget(self.view_combo, 1)
        self.show_vmid_check = QtWidgets.QCheckBox("Vmid samples")
        self.show_vmid_check.setChecked(True)
        self.show_vmid_check.toggled.connect(lambda _c: self.show_view())
        top.addWidget(self.show_vmid_check)
        top.addWidget(QtWidgets.QLabel("RMS x-axis"))
        self.decay_axis = QtWidgets.QComboBox()
        self.decay_axis.addItem("T_m (grouped by T_l)", "t_m")
        self.decay_axis.addItem("T_l (grouped by T_m)", "t_l")
        self.decay_axis.currentIndexChanged.connect(lambda _i: self.show_view())
        top.addWidget(self.decay_axis)
        right.addLayout(top)

        self.image_area = QtWidgets.QWidget()
        image_layout = QtWidgets.QVBoxLayout(self.image_area)
        image_layout.setContentsMargins(0, 0, 0, 0)
        self.title_label = QtWidgets.QLabel("No V2 Fit measurement yet.")
        self.title_label.setWordWrap(True)
        self.title_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        image_layout.addWidget(self.title_label)
        self.graphs = pg.GraphicsLayoutWidget()
        image_layout.addWidget(self.graphs, 1)
        self.volt_plot = self.graphs.addPlot(row=0, col=0, colspan=2, title="Voltage")
        self.volt_plot.setLabel("left", "Voltage", units="V")
        self.volt_plot.setLabel("bottom", "Elapsed time from the first recorded frame", units="s")
        self.volt_plot.showGrid(x=True, y=True, alpha=0.25)
        self.legend = self.volt_plot.addLegend(offset=(10, 10))
        self.resid_plot = self.graphs.addPlot(row=1, col=0, colspan=2, title="One-step residual")
        self.resid_plot.setLabel("left", "Measured - predicted", units="V")
        self.resid_plot.setLabel("bottom", "Time of the predicted sample", units="s")
        self.resid_plot.showGrid(x=True, y=True, alpha=0.25)
        self.resid_plot.setXLink(self.volt_plot)
        self.cd_plot = self.graphs.addPlot(row=2, col=0, title="C_d vs V")
        self.cd_plot.setLabel("left", "C_d", units="F")
        self.cd_plot.setLabel("bottom", "Sensor voltage before reconnection V_t", units="V")
        self.cd_plot.showGrid(x=True, y=True, alpha=0.25)
        self.cd_plot.addLegend()
        self.rms_plot = self.graphs.addPlot(row=2, col=1, title="Per-condition RMS")
        self.rms_plot.setLabel("left", "RMS", units="LSB")
        self.rms_plot.showGrid(x=True, y=True, alpha=0.25)
        self.rms_plot.addLegend()
        self.graphs.ci.layout.setRowStretchFactor(0, 4)
        self.graphs.ci.layout.setRowStretchFactor(1, 2)
        self.graphs.ci.layout.setRowStretchFactor(2, 2)
        right.addWidget(self.image_area, 4)
        self.results_view = QtWidgets.QPlainTextEdit()
        self.results_view.setReadOnly(True)
        right.addWidget(self.results_view, 1)
        self.reference_items = {}

    def _refresh_views(self, select_last: bool = False) -> None:
        current = self.view_combo.currentData()
        self.view_combo.blockSignals(True)
        self.view_combo.clear()
        if self.session is not None:
            for route_key in self.session.routes_info:
                self.view_combo.addItem("Combined: A%s, all conditions" % route_key, ("combined", route_key))
            for index, t in enumerate(self.session.transients):
                flags = ("  [%s]" % "+".join(t.flags)) if t.flags else ""
                excluded = t.exclusion_reason()
                self.view_combo.addItem("A%d:%d  %s%s%s" % (t.route[0], t.route[1], t.label,
                                                           ("  (excluded: %s)" % excluded) if excluded and t.purpose == "fit" else "",
                                                           flags), ("transient", index))
            for index, c in enumerate(self.session.comparisons):
                self.view_combo.addItem(c.label, ("comparison", index))
        target = self.view_combo.count() - 1 if select_last else self.view_combo.findData(current)
        self.view_combo.setCurrentIndex(max(target, 0) if self.view_combo.count() else -1)
        self.view_combo.blockSignals(False)
        self.show_view()

    def _clear_plots(self) -> None:
        for plot in (self.volt_plot, self.resid_plot, self.cd_plot, self.rms_plot):
            plot.clear()
        self.legend.clear()
        self.reference_items = {}

    def _route_snapshot(self, route) -> Optional[vt.ParamSnapshot]:
        return self.session.latest_snapshot(route) if self.session else None

    def show_view(self) -> None:
        if not hasattr(self, "view_combo"):
            return
        self._clear_plots()
        data = self.view_combo.currentData()
        if self.session is None or data is None:
            self.title_label.setText("No V2 Fit measurement yet.")
            self.results_view.setPlainText("")
            return
        kind, ref = data
        if kind == "combined":
            route = tuple(int(x) for x in ref.split(":"))
            self._show_combined(route)
        elif kind == "transient":
            t = self.session.transients[ref]
            self._show_transient(t, self._route_snapshot(t.route))
        else:
            c = self.session.comparisons[ref]
            self._show_transient(c.transient, self.session.snapshots.get(c.snapshot_id), comparison=c)
        route = tuple(self._view_route())
        fit = self.session.fits.get(route)
        self._show_cd(route, fit)
        self._show_rms(fit)
        self.volt_plot.enableAutoRange()
        self.resid_plot.enableAutoRange()

    def _view_route(self):
        data = self.view_combo.currentData()
        if not data:
            return (0, 0)
        kind, ref = data
        if kind == "combined":
            return tuple(int(x) for x in ref.split(":"))
        if kind == "transient":
            return self.session.transients[ref].route
        return self.session.comparisons[ref].transient.route

    @staticmethod
    def trace_label(t: vt.V2Transient) -> str:
        a = t.analysis
        t_l = float(np.median(a.t_l)) if a.n_transitions else float("nan")
        t_m = float(np.median(a.t_m)) if a.n_transitions else float("nan")
        return "SPI %s, T_m_lag %g us, T_l_lag %g us | T_l %.3f us, T_m %.3f us" % (
            vt.format_hz(t.condition.actual_spi_hz), t.condition.lag_m_us, t.condition.lag_l_us, t_l * 1e6, t_m * 1e6)

    def _reference_lines(self, x0: float, x1: float, v_vmid: float, v_inf: float, lsb: float,
                         vinf_color: str = "#f87171", suffix: str = "") -> None:
        """Both horizontal reference lines, always drawn (independent of sample markers), with their
        values and units in the legend; a shared level keeps both entries and says so."""
        same = math.isfinite(v_vmid) and math.isfinite(v_inf) and abs(v_vmid - v_inf) < 0.5 * lsb
        common = (" (same level as V_inf: %.4f V)" % v_vmid) if same else ""
        vmid_item = self.volt_plot.plot([x0, x1], [v_vmid, v_vmid],
                                        pen=pg.mkPen("#d1d5db", width=2, style=QtCore.Qt.PenStyle.DashDotLine),
                                        name="V_vmid = %.4f V (pre-switch median)%s" % (v_vmid, common))
        common = (" (same level as V_vmid: %.4f V)" % v_inf) if same else ""
        inf_item = self.volt_plot.plot([x0, x1], [v_inf, v_inf],
                                       pen=pg.mkPen(vinf_color, width=2, style=QtCore.Qt.PenStyle.DashLine),
                                       name="V_inf = %.4f V (settled median)%s%s" % (v_inf, common, suffix))
        self.reference_items.setdefault("vmid", vmid_item)
        self.reference_items.setdefault("vinf", []).append(inf_item)

    def _show_transient(self, t: vt.V2Transient, snap: Optional[vt.ParamSnapshot], comparison=None) -> None:
        a = t.analysis
        times = a.times_s
        x0, x1 = float(times[0]), float(times[-1])
        park = t.record.park_frames
        pre = np.arange(min(park, len(times)))
        self.volt_plot.plot(times[pre], a.volts[pre], pen=None, symbol="s", symbolSize=4, symbolBrush="#9ca3af",
                            symbolPen=None, name="Pre-switch Vmid samples (evidence)")
        if self.show_vmid_check.isChecked() and len(a.vmid_index):
            self.volt_plot.plot(times[a.vmid_index], a.volts[a.vmid_index], pen=None, symbol="o", symbolSize=3,
                                symbolBrush="#6b7280", symbolPen=None, name="Vmid between sensor samples")
        connect = np.zeros(len(a.sensor_index), dtype=np.int32)
        connect[:-1] = a.link_ok.astype(np.int32)
        curve = pg.PlotDataItem(a.sensor_t, a.sensor_v, pen=pg.mkPen("#facc15", width=1), symbol="o", symbolSize=4,
                                symbolBrush="#facc15", symbolPen=None, connect=connect,
                                name="Measured sensor: " + self.trace_label(t))
        self.volt_plot.addItem(curve)
        fit_samples = a.fit_sample_index
        if len(fit_samples):
            self.volt_plot.plot(a.sensor_t[fit_samples], a.sensor_v[fit_samples], pen=None, symbol="o", symbolSize=8,
                                symbolBrush=None, symbolPen=pg.mkPen("#22c55e", width=1.5),
                                name="Samples in the fit (to 95 % of the transition)")
        cutoff = a.fit_window.get("cutoff_index") if a.fit_window else None
        if cutoff is not None and 0 <= cutoff < len(a.sensor_index):
            self.volt_plot.addItem(pg.InfiniteLine(float(a.sensor_t[cutoff]), angle=90,
                                                   pen=pg.mkPen("#22c55e", width=1, style=QtCore.Qt.PenStyle.DashLine),
                                                   label="95 %% settled%s" % ("" if a.fit_window.get("sustained", True)
                                                                             else " (not sustained)"),
                                                   labelOpts={"position": 0.8, "color": "#22c55e"}))
        self._reference_lines(x0, x1, a.v_vmid, a.v_inf, a.lsb_v)
        if math.isfinite(a.first_selection_s):
            self.volt_plot.addItem(pg.InfiniteLine(a.first_selection_s, angle=90, pen=pg.mkPen("#4ade80", width=1),
                                                   label="first sensor selection",
                                                   labelOpts={"position": 0.9, "color": "#4ade80"}))
        if a.settling.tail_start < len(a.sensor_index):
            region = pg.LinearRegionItem((float(a.sensor_t[a.settling.tail_start]), float(a.sensor_t[-1])),
                                         movable=False, brush=pg.mkBrush(248, 113, 113, 30))
            self.volt_plot.addItem(region)
        for i in np.flatnonzero(np.array(a.link_reason) == "gap"):
            self.volt_plot.addItem(pg.InfiniteLine(float(a.sensor_t[i]), angle=90,
                                                   pen=pg.mkPen("#ef4444", width=2, style=QtCore.Qt.PenStyle.DotLine),
                                                   label="unrecorded gap", labelOpts={"color": "#ef4444"}))
        text = ["%s  A%d:%d  %s" % (t.purpose, t.route[0], t.route[1], self.trace_label(t))]
        rms_text = ""
        if snap is not None:
            pred = v2_fit.predict_transient(t, snap.params)
            ok = np.isfinite(pred.one_step_v)
            self.volt_plot.plot(pred.one_step_t[ok], pred.one_step_v[ok], pen=None, symbol="x", symbolSize=6,
                                symbolPen=pg.mkPen("#38bdf8"), name="One-step V_next prediction")
            self.volt_plot.plot(pred.recursive_t, pred.recursive_v,
                                pen=pg.mkPen("#fb923c", width=2, style=QtCore.Qt.PenStyle.DashLine),
                                name="Recursive prediction (seeded at the first sensor sample)")
            window = a.fit_mask & ok
            self.resid_plot.plot(pred.one_step_t[ok], pred.residual_v[ok], pen=None, symbol="o", symbolSize=3,
                                 symbolBrush="#9ca3af", symbolPen=None)
            self.resid_plot.plot(pred.one_step_t[window], pred.residual_v[window], pen=None, symbol="o", symbolSize=4,
                                 symbolBrush="#38bdf8", symbolPen=None)
            rms_text = "RMS %.3f mV (%.2f LSB) over %d window transitions" % (pred.rms_v * 1e3, pred.rms_lsb, pred.n)
            text.append("parameters %s: C_pz %.3f pF (%s), C_d0 %.3f pF, k %.3f /V (%s)" % (
                snap.id[:8], snap.params.c_pz_f * 1e12, snap.c_pz_origin, snap.params.c_d_f * 1e12,
                snap.params.k_cd_per_v, snap.c_d_origin))
        self.resid_plot.setTitle("One-step residual  %s  flags: %s" % (rms_text, "+".join(a.flags) or "none"))
        self.volt_plot.setTitle(t.label)
        self.title_label.setText("  |  ".join(text))
        lines = [
            "Record: %s" % (t.path or "(not saved)"),
            "V_vmid %.5f V (n %d, SD %.3g mV, drift %.3g mV, stable %s)" % (a.vmid.median_v, a.vmid.n, a.vmid.sd_v * 1e3,
                                                                         a.vmid.drift_v * 1e3, a.vmid.stable),
            "V_inf %.5f V (n %d, SD %.3g mV, SE %.3g mV, drift %.3g mV)" % (a.vinf.median_v, a.vinf.n, a.vinf.sd_v * 1e3,
                                                                          a.vinf.se_v * 1e3, a.vinf.drift_v * 1e3),
            "Vmid during alternation %.5f V (stable %s)" % (a.vmid_alternation.median_v, a.vmid_alternation.stable),
            "Settling %s: window medians differ %.3g mV (limit %.3g mV), drift %.3g mV (limit %.3g mV)" % (
                a.settling.status, a.settling.diff_v * 1e3, a.settling.diff_limit_v * 1e3, a.settling.drift_v * 1e3,
                a.settling.drift_limit_v * 1e3),
            "Startup span %.1f LSB; %d sensor samples, %d transitions, %d in the fit window (to 95 %% of the "
            "transition%s)" % (a.startup_span_lsb, len(a.sensor_index), a.n_transitions, int(a.fit_mask.sum()),
                               "" if (a.fit_window or {}).get("sustained", True) else ", crossing not sustained"),
            "Applied lags: Lag_m %d ns, Lag_l %d ns, guard %d ns; SPI set %d Hz (runs %s); rest %.3g s; attempt %d%s" % (
                t.record.lag_m_ns, t.record.lag_l_ns, t.record.guard_ns, t.record.spi_clock_hz,
                vt.format_hz(t.condition.actual_spi_hz), t.rest_s, t.attempt, " (superseded)" if t.superseded else ""),
            "Flags: %s; fit use: %s" % ("+".join(a.flags) or "none", t.exclusion_reason() or "included"),
            "",
            "Timing:",
            vt.timing_report_text(t),
        ]
        if comparison is not None:
            lines.insert(0, "Comparison: " + self._comparison_text(comparison))
        self.results_view.setPlainText("\n".join(lines))

    def _show_combined(self, route) -> None:
        records = [t for t in self.session.route_transients(route) if not t.superseded]
        snap = self._route_snapshot(route)
        vmids = []
        for index, t in enumerate(records):
            a = t.analysis
            color = COLORS[index % len(COLORS)]
            faded = not t.usable_for_fit()
            x = a.sensor_t - a.first_selection_s
            pen = pg.mkPen(color, width=1, style=QtCore.Qt.PenStyle.DotLine if faded else QtCore.Qt.PenStyle.SolidLine)
            self.volt_plot.plot(x, a.sensor_v, pen=pen, symbol="o", symbolSize=3, symbolBrush=color, symbolPen=None,
                                name="%s r%d%s" % (self.trace_label(t), t.repeat + 1,
                                                  (" (excluded: %s)" % t.exclusion_reason()) if faded else ""))
            if snap is not None:
                pred = v2_fit.predict_transient(t, snap.params)
                self.volt_plot.plot(pred.recursive_t - a.first_selection_s, pred.recursive_v,
                                    pen=pg.mkPen(color, width=1, style=QtCore.Qt.PenStyle.DashLine))
            vmids.append(a.v_vmid)
            x_end = float(x[-1]) if len(x) else 0.0
            if index == 0:
                self._reference_lines(0.0, x_end, float(np.median(vmids)), a.v_inf, a.lsb_v, color,
                                      " r%d %s" % (t.repeat + 1, t.condition.ident))
            else:
                self.volt_plot.plot([0.0, x_end], [a.v_inf, a.v_inf],
                                    pen=pg.mkPen(color, width=1, style=QtCore.Qt.PenStyle.DashLine),
                                    name="V_inf = %.4f V %s r%d" % (a.v_inf, t.condition.ident, t.repeat + 1))
        self.volt_plot.setLabel("bottom", "Time from the first sensor selection", units="s")
        fit = self.session.fits.get(tuple(route))
        self.volt_plot.setTitle("A%d:%d, all conditions (solid: measured, dashed: recursive prediction)" % tuple(route))
        self.title_label.setText(fit.summary() if fit else "Not fitted yet.")
        lines = []
        if fit is not None:
            lines.append(fit.summary())
            p = fit.params
            if p is not None:
                lines.append("Derived at V_ref %.3g V: C_tot %.3f pF, gamma %.5f; R_eff %.6g ohm, R_l %.4g ohm "
                             "(applied), R_m %.6g ohm" % (p.v_cd_ref_v, p.c_tot_f * 1e12, p.gamma, p.r_eff_ohm,
                                                         p.r_l_ohm, p.r_m_ohm))
                if p.voltage_dependent:
                    try:
                        lines.append("C_d(V) = %.3f pF x (1 + %.4f /V x (%.3g V - V)): %.3f pF at 0.1 V, %.3f pF at "
                                     "1.25 V; k SE %.3g /V" % (
                                         p.c_d_f * 1e12, p.k_cd_per_v, p.v_cd_ref_v, p.c_d_at(0.1) * 1e12,
                                         p.c_d_at(1.25) * 1e12, fit.log_se.get("k", float("nan"))))
                    except ModelError as exc:
                        lines.append("C_d(V): %s" % exc)
            lines.append("Equal-condition RMS %.3f mV; hold-out %s; contrast %.3g; condition number %.3g; "
                         "correlation %.3f; trend r %.3f; residual lag-1 %.3f" % (
                             fit.equal_condition_rms_v * 1e3,
                             ("%.3f mV" % (fit.holdout["rms_v"] * 1e3)) if fit.holdout else "none",
                             fit.contrast, fit.condition_number, fit.correlation, fit.trend_r, fit.residual_lag1))
            lines.append("Bootstrap: %s" % ", ".join("%s %.4g" % kv for kv in fit.bootstrap.items()))
            lines.append("R_l sensitivity: %s" % fit.rl_sensitivity)
            lines.append("Starts: %d (%d failed, %d at a bound)" % (len(fit.starts), sum(not s.converged for s in fit.starts),
                                                                     sum(s.at_bound for s in fit.starts)))
            for c in fit.per_condition:
                lines.append("  %s: n %d, RMS %.3f mV (%.2f LSB), a measured %.4f, model %.4f" % (
                    c.condition, c.n, c.rms_v * 1e3, c.rms_lsb, c.a_measured, c.a_model))
            lines.extend("Note: " + n for n in fit.notes)
        shared = self.session.shared_cd.get(int(route[0]))
        if shared and "%d:%d" % tuple(route) in shared.get("rms_lsb", {}):
            key = "%d:%d" % tuple(route)
            lines.append("Shared C_d test, ADC %d (%s): %s. Shared C_d0 %.3f pF, k %.4f /V; this channel C_pz "
                         "%.3f pF, RMS %.3f LSB shared vs %.3f LSB individual; z(C_d0) %.2f, z(k) %.2f; F %.3g "
                         "(df %s)" % (
                             shared["adc"], ", ".join("A%d:%d" % tuple(r) for r in shared["routes"]), shared["status"],
                             shared["c_d_f"] * 1e12, shared["k_cd_per_v"], shared["c_pz_f"][key] * 1e12,
                             shared["rms_lsb"][key], shared["individual_rms_lsb"][key],
                             shared["z"].get(key, {}).get("c_d", float("nan")),
                             shared["z"].get(key, {}).get("k", float("nan")), shared["f_statistic"],
                             "/".join(str(d) for d in shared["df"])))
        lines.append("Records: %d (%d used)" % (len(records), sum(t.usable_for_fit() for t in records)))
        self.results_view.setPlainText("\n".join(lines))

    def _show_cd(self, route, fit) -> None:
        """C_d vs V: per-step C_d inverted from the measured steps (with this route's fitted C_pz),
        binned by V_t per condition, the fitted C_d(V) line and, when tested, the ADC's shared line."""
        params = fit.params if fit is not None and fit.params is not None else None
        if params is None:
            snap = self._route_snapshot(route)
            params = snap.params if snap else None
        if params is None or self.session is None:
            self.cd_plot.setTitle("C_d vs V (not fitted yet)")
            return
        records = [t for t in self.session.route_transients(route) if t.usable_for_fit()]
        inputs = [i for i in (v2_fit.inputs_from_transient(t) for t in records) if i is not None]
        points = v2_fit.cd_points(inputs, params)
        v_lo, v_hi = 0.0, params.v_cd_ref_v
        for index, pts in enumerate(sorted(points, key=lambda q: q.condition)):
            color = COLORS[index % len(COLORS)]
            self.cd_plot.plot(pts.v, pts.c_d_f, pen=None, symbol="o", symbolSize=5, symbolBrush=color, symbolPen=None,
                              name=pts.condition)
            v_lo, v_hi = min(v_lo, float(pts.v.min())), max(v_hi, float(pts.v.max()))
        grid = np.linspace(v_lo, v_hi, 100)
        line = params.c_d_f * (1.0 + params.k_cd_per_v * (params.v_cd_ref_v - grid))
        self.cd_plot.plot(grid, line, pen=pg.mkPen("#e5e7eb", width=2),
                          name="fitted C_d0 %.2f pF, k %.3f /V" % (params.c_d_f * 1e12, params.k_cd_per_v))
        shared = self.session.shared_cd.get(int(route[0]))
        if shared and "%d:%d" % tuple(route) in shared.get("rms_lsb", {}):
            line = shared["c_d_f"] * (1.0 + shared["k_cd_per_v"] * (shared["v_cd_ref_v"] - grid))
            self.cd_plot.plot(grid, line, pen=pg.mkPen("#f87171", width=2, style=QtCore.Qt.PenStyle.DashLine),
                              name="shared ADC %d: C_d0 %.2f pF, k %.3f /V (%s)" % (
                                  shared["adc"], shared["c_d_f"] * 1e12, shared["k_cd_per_v"], shared["status"]))
        self.cd_plot.setTitle("C_d vs V (points: per-step inversion with C_pz %.1f pF, binned; line: fit)"
                              % (params.c_pz_f * 1e12))

    def _show_rms(self, fit) -> None:
        axis = self.decay_axis.currentData()
        self.rms_plot.setLabel("bottom", "T_m" if axis == "t_m" else "T_l", units="s")
        if fit is None or not fit.per_condition:
            return
        groups = {}
        for c in fit.per_condition:
            other = c.t_l_mean_s if axis == "t_m" else c.t_m_mean_s
            groups.setdefault(round(other * 1e6, 1), []).append(c)
        for index, (other, rows) in enumerate(sorted(groups.items())):
            color = COLORS[index % len(COLORS)]
            rows = sorted(rows, key=lambda c: c.t_m_mean_s if axis == "t_m" else c.t_l_mean_s)
            x = np.array([c.t_m_mean_s if axis == "t_m" else c.t_l_mean_s for c in rows])
            name = ("T_l %.2f us" if axis == "t_m" else "T_m %.2f us") % other
            self.rms_plot.plot(x, [c.rms_lsb for c in rows], pen=pg.mkPen(color, width=1), symbol="s", symbolSize=6,
                               symbolBrush=color, symbolPen=None, name=name)

    def shutdown(self) -> None:
        self.running = None
