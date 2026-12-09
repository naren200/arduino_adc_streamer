"""Automatic/Manual tau_off controls and results; acquisition stays widget-free."""

from PyQt6 import QtCore, QtWidgets
import numpy as np
import pyqtgraph as pg

from . import force_export as fx, force_model as fm, offstate as off, offstate_run as run
from . import settings as settings_module
from . import offstate_compare


WAIT_SETS = (
    ("Short: 0.1–30 ms", run.DEFAULT_WAITS_S),
    ("Extended: 0.1–300 ms", run.DEFAULT_WAITS_S + run.LONG_WAITS_S),
    ("Adaptive: 0.1 ms–10 s", run.DEFAULT_WAITS_S + run.LONG_WAITS_S),
)


class OffStatePanel(QtWidgets.QWidget):
    HEADERS = ["Channel", "Package", "Exp tau_off [ms] (diagnostic)", "Linear slope [V/s]",
               "Exp RMS [mV]", "Linear RMS [mV]", "Better fit", "Cs estimate [pF]", "Sensor loss [C/s]",
               "Acquisition",
               "Force qualification", "Application", "Reason / evidence"]
    ACQUISITION_COL, QUALIFICATION_COL, APPLICATION_COL, REASON_COL = 9, 10, 11, 12

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.controls = {}
        self.running = False
        self._displayed_records = []
        layout = QtWidgets.QVBoxLayout(self)
        self.summary = QtWidgets.QLabel("tau_off: not measured. Measurements are not applied automatically.")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        layout.addWidget(split, 1)
        self.table = QtWidgets.QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.horizontalHeaderItem(2).setToolTip("Diagnostic exponential fit V=A*exp(-t/tau) to compensated "
                                                    "median sensor voltages. Shown even when rejected; not an applied calibration. "
                                                    "A bound means the optimum reached the numerical search limit.")
        self.table.horizontalHeaderItem(3).setToolTip("Directly fitted change of compensated sensor voltage per second. "
                                                    "Negative means falling voltage; no capacitance assumption is needed.")
        self.table.horizontalHeaderItem(7).setToolTip("Sensor capacitance estimate C_net = C_total minus a compatible, "
                                                    "unflagged measured board baseline. Blank when unavailable.")
        self.table.horizontalHeaderItem(8).setToolTip("Derived positive sensor charge-loss rate = -Cs*dV_sensor/dt. "
                                                    "Blank without a usable Cs estimate. Negative means net charging.")
        for column in (4, 5):
            self.table.horizontalHeaderItem(column).setToolTip("RMS of compensated-voltage median residuals, "
                "weighted by repeat count. Both two-parameter fits use the same points. Lower is better, not qualification.")
        self.table.horizontalHeaderItem(6).setToolTip("Model with smaller residual RMS; within 1% is marked similar. "
                                                    "This is a comparison, not acceptance for force calculations.")
        self.table.horizontalHeaderItem(self.ACQUISITION_COL).setToolTip("Acquired means the measurement replies were captured; "
                                                    "it does not mean the leakage model passed validation.")
        self.table.horizontalHeaderItem(self.QUALIFICATION_COL).setToolTip("Qualified means the complete acquisition supports the "
                                                    "tested leakage model. Rejected/not identified models are not applied.")
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        split.addWidget(self.table)
        plots = QtWidgets.QWidget()
        plot_layout = QtWidgets.QVBoxLayout(plots)
        self.details = QtWidgets.QLabel("Select a channel to inspect compensated voltages and residuals. "
                                       "Sensor charge loss is derived only when a usable Cs estimate is available.")
        self.details.setWordWrap(True)
        plot_layout.addWidget(self.details)
        self.voltage_plot = pg.PlotWidget(title="Estimated sensor voltage before reconnection")
        self.voltage_plot.setLabel("left", "Estimated sensor voltage", units="V")
        self.voltage_plot.setLabel("bottom", "Actual off time", units="ms")
        self.voltage_plot.addLegend()
        self.raw_points = self.voltage_plot.plot(pen=None, symbol="o", symbolSize=4, symbolBrush="#888888",
                                                 name="Compensated repeats")
        self.median_points = self.voltage_plot.plot(pen=None, symbol="d", symbolSize=7, symbolBrush="#e1c64c",
                                                    name="Medians")
        self.exp_curve = self.voltage_plot.plot(pen=pg.mkPen("#f05b5b", width=2), name="Exponential")
        self.linear_curve = self.voltage_plot.plot(pen=pg.mkPen("#58c56d", width=2), name="Linear")
        plot_layout.addWidget(self.voltage_plot, 2)
        self.residual_plot = pg.PlotWidget(title="Median residuals: observed minus fitted")
        self.residual_plot.setLabel("left", "Residual", units="mV")
        self.residual_plot.setLabel("bottom", "Actual off time", units="ms")
        self.residual_plot.setXLink(self.voltage_plot)
        self.residual_plot.addLegend()
        self.exp_residuals = self.residual_plot.plot(pen=pg.mkPen("#f05b5b"), symbol="o", symbolSize=5,
                                                    symbolBrush="#f05b5b", name="Exponential")
        self.linear_residuals = self.residual_plot.plot(pen=pg.mkPen("#58c56d"), symbol="o", symbolSize=5,
                                                       symbolBrush="#58c56d", name="Linear")
        self.residual_plot.addItem(pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen("#f33", style=QtCore.Qt.PenStyle.DashLine)))
        plot_layout.addWidget(self.residual_plot, 1)
        split.addWidget(plots)
        split.setSizes([250, 400])

    def _selection_changed(self):
        for curve in (self.raw_points, self.median_points, self.exp_curve, self.linear_curve,
                      self.exp_residuals, self.linear_residuals):
            curve.setData([], [])
        row = self.table.currentRow()
        if not 0 <= row < len(self._displayed_records):
            self.details.setText("Select a channel to inspect compensated voltages and residuals. "
                                 "Sensor charge loss is derived only when a usable Cs estimate is available.")
            return
        ref, record = self._displayed_records[row]
        comparison = record.fit.comparison if record.fit else {}
        if comparison.get("status") != "fitted":
            self.details.setText(comparison.get("reason") or "No valid comparison for this channel.")
            return
        medians = comparison["medians"]
        t = np.array([point["toff_s"] for point in medians])
        y = np.array([point["sensor_v"] for point in medians])
        exp, lin = comparison["exponential"], comparison["linear"]
        samples = [point for point in comparison["samples"] if point["used"]]
        self.raw_points.setData([point["toff_s"] * 1000 for point in samples],
                               [point["estimated_sensor_v"] for point in samples])
        self.median_points.setData(t * 1000, y)
        grid = np.linspace(0, float(t.max()) * 1.03, 250)
        self.exp_curve.setData(grid * 1000, exp["amplitude_v"] * np.exp(-grid / exp["tau_off_s"]))
        self.linear_curve.setData(grid * 1000, lin["intercept_v"] + lin["slope_v_per_s"] * grid)
        self.exp_residuals.setData(t * 1000, np.array(exp["residuals_v"]) * 1000)
        self.linear_residuals.setData(t * 1000, np.array(lin["residuals_v"]) * 1000)
        self.voltage_plot.setXRange(0, float(t.max()) * 1030, padding=0)
        self.voltage_plot.enableAutoRange(axis="y")
        self.residual_plot.enableAutoRange(axis="y")
        winner = ("Fits have similar residual RMS" if comparison["best_model"] == "similar" else
                  comparison["best_model"] + " has lower residual RMS")
        charge = lin.get("charge_loss_c_per_s")
        charge_text = ("Derived sensor charge loss %.5g C/s (%.5g pC/s), using Cs %.5g pF from %s. " % (
            charge, charge * 1e12, comparison["sensor_capacitance_f"] * 1e12,
            comparison["sensor_capacitance_source"].get("source", "saved sensor capacitance"))
            if charge is not None else "Sensor charge loss unavailable: no usable Cs estimate. ")
        self.details.setText(
            "ADC%d:%d — %s. Linear slope %.5g V/s. %s %d samples used, %d excluded. "
            "Comparison values are diagnostic; qualification: %s. "
            "Fits: V=%.5g exp(-t/%.5g), V=%.5g%+.5g*t (V, seconds)." % (
                *ref, winner, lin["slope_v_per_s"], charge_text, comparison["n_used"], comparison["n_excluded"],
                record.qualification_status, exp["amplitude_v"], exp["tau_off_s"], lin["intercept_v"], lin["slope_v_per_s"]))
        qualified = record.model()
        if qualified is not None and qualified.tau_off_s is not None:
            self.details.setText(self.details.text() + " Qualified force-model tau: %.5g ms (separate from comparison)." %
                                 (qualified.tau_off_s * 1000))
        decisions = record.settings.get("adaptive_decisions", [])
        if decisions:
            self.details.setText(self.details.text() + " Adaptive maximum measured wait %.5g ms: %s." % (
                max(c.toff_s for c in record.conditions) * 1000, decisions[-1]["reason"]))

    def build_controls(self, automatic):
        box = QtWidgets.QGroupBox("Off-state leakage (tau_off)")
        form = QtWidgets.QFormLayout(box)
        waits = QtWidgets.QComboBox()
        for name, _ in WAIT_SETS:
            waits.addItem(name)
        waits.setCurrentIndex(2)
        waits.setToolTip("Adaptive starts with 0.1–300 ms. After each completed wait stage, it uses "
                         "median sensor voltages compensated for reconnection to choose a longer wait, "
                         "at most doubling it. Stops at 40% decay, electrical coverage, invalid repeats "
                         "or 10 s. Short and Extended keep their fixed wait sets. Every repeat recharges the sensor.")
        preparation = QtWidgets.QDoubleSpinBox()
        preparation.setRange(0, 10000)
        preparation.setDecimals(1)
        preparation.setSingleStep(100)
        preparation.setSuffix(" ms")
        preparation.setValue(100)
        preparation.setToolTip("Extra sensor/Vmid charging before EVERY prepare/wait/probe repeat. "
                               "Try 100, 500 or 1000 ms to test history dependence. Firmware 1.6.0 is required. "
                               "0 ms uses the legacy preparation. Final settling is checked from median readings.")
        repeats = QtWidgets.QSpinBox()
        repeats.setRange(2, 10)
        repeats.setValue(3)
        button = QtWidgets.QPushButton("Measure tau_off — selected ADCs" if automatic
                                       else "Measure tau_off — selected channels")
        button.setToolTip("First measure capacitance using Vmid between samples, or load the full force-input "
                          "JSON. Keep sensors unloaded and hands away. Results appear in the tau_off results "
                          "tab. Stop cancels the batch and retains completed measurements.")
        button.clicked.connect(lambda: self.run_selected(automatic))
        stop = QtWidgets.QPushButton("Stop tau_off")
        stop.setToolTip("Cancel the running tau_off batch; completed channel evidence is retained.")
        stop.clicked.connect(self.window.stop_job)
        actions = QtWidgets.QHBoxLayout()
        actions.addWidget(button)
        actions.addWidget(stop)
        if self.window.driver.id=='TestBoard_7953':
            name='offstate_auto' if automatic else 'offstate_manual'
            timing=self.window._acquisition_form(None,name)
            form.addRow(timing)
        form.addRow("Disconnected waits", waits)
        form.addRow("Repeats per wait", repeats)
        form.addRow("Extra preparation", preparation)
        form.addRow(actions)
        self.controls[automatic] = (box, waits, repeats, button, stop, preparation)
        box.setVisible(self.window.driver.supports_force_calibration)
        return box

    def refresh(self, ready):
        busy = self.window.worker is not None and self.window.worker.isRunning()
        for box, waits, repeats, button, stop, preparation in self.controls.values():
            box.setVisible(self.window.driver.supports_force_calibration)
            button.setEnabled(ready and self.window.driver.supports_force_calibration)
            waits.setEnabled(ready)
            repeats.setEnabled(ready)
            preparation.setEnabled(ready)
            stop.setEnabled(self.running and busy)

    def run_selected(self, automatic):
        w = self.window
        if (w.session is None or not w.firmware_is_ready() or
                (w.worker is not None and w.worker.isRunning()) or
                w.is_force_busy()):
            return False
        if not w.driver.supports_force_calibration:
            return False
        if automatic:
            adcs = [a for a, check in w.auto_adc_checks.items() if check.isChecked()]
            refs = w.driver.channels(adcs)
        else:
            refs = w.selected_channels()
        if not refs:
            w.append_log("tau_off: select at least one ADC." if automatic
                         else "tau_off: select at least one channel.")
            return False
        w.collect_settings()
        context='offstate_auto' if automatic else 'offstate_manual'
        local=w.acquisition_settings(context)
        panel = w.force_panel
        models = {}
        capacitances = {}
        forces = panel.forces
        if (forces is not None and not forces.mismatches(panel.group_map, local, panel.instance())
                and forces.data["provenance"]["origin"] == ("simulated" if w.sim_check.isChecked() else "hardware")):
            for gid in forces.group_ids:
                revision = forces.latest(gid)
                if revision:
                    for route in revision["routes"]:
                        self._add_model(models, route, capacitances)
        # A current channel result takes precedence, including its failure state.
        for ref in refs:
            result = w.session.results.get(ref)
            if result is not None:
                models.pop(ref, None)
                capacitances.pop(ref, None)
                self._add_model(models, fx.route_record(result, "", local, {}), capacitances)
        _, waits, repeats, _, _, preparation = self.controls[automatic]
        cfg = run.OffStateSettings.from_settings(local, waits_s=WAIT_SETS[waits.currentIndex()][1],
                                                  repeats=repeats.value(),
                                                  adaptive=waits.currentIndex() == 2,
                                                  prep_hold_us=int(round(preparation.value() * 1000)))
        directory = settings_module.results_dir(w.driver.id) / "force_calibration"
        w.bottom_tabs.setCurrentWidget(self)
        self.summary.setText("Measuring tau_off; keep sensors unloaded and hands away. Stop cancels the batch.")
        self.running = True
        started = w.start_job(lambda session: run.run_channels(
            session, refs, models, cfg, directory, panel.group_map, sensor_capacitances=capacitances), acquisition=context)
        if not started:
            self.running = False
        return started

    @staticmethod
    def _add_model(models, route, capacitances=None):
        if fx.route_quality(route):
            return
        ref = tuple(route["ref"])
        models[ref] = fm.RouteModel(ref, route["r_bias_ohm"], route["c_total_f"], route["v_d_v"],
                                    route["c0"], route["c1_per_v"], route["qv_v"],
                                    route.get("d_min_v") or float("nan"),
                                    route.get("d_max_v") or float("nan"))
        if capacitances is not None:
            capacitances[ref] = offstate_compare.sensor_capacitance_from_route(route)

    def display_results(self, output):
        w, panel = self.window, self.window.force_panel
        from .array_labels import reject_obsolete_tree
        for record in output.records.values():
            try:
                if record.fit:
                    reject_obsolete_tree(record.fit.comparison)
            except ValueError as exc:
                self._displayed_records = []
                self.table.setRowCount(0)
                self.summary.setText(str(exc))
                self.details.setText(str(exc))
                self.exp_residuals.setData([], [])
                self.linear_residuals.setData([], [])
                return
        self._displayed_records = list(output.records.items())
        self.table.blockSignals(True)
        self.table.setRowCount(len(output.records))
        for row, (ref, record) in enumerate(output.records.items()):
            fit = record.fit
            capacitance = record.settings.get("sensor_capacitance") or {}
            group = panel.group_map.group_of(ref)
            if not capacitance and panel.forces is not None and group is not None:
                revision = panel.forces.latest(group.group_id)
                for route in (revision or {}).get("routes", []):
                    if tuple(route["ref"]) != ref:
                        continue
                    keys = {"c_total": "c_total_f", "r_bias": "r_bias_ohm", "v_d": "v_d_v",
                            "c0": "c0", "c1": "c1_per_v", "qv": "qv_v"}
                    if all(record.read_map.get(src) is not None and route.get(dst) is not None and
                           np.isclose(record.read_map[src], route[dst], rtol=1e-9, atol=1e-18)
                           for src, dst in keys.items()):
                        capacitance = offstate_compare.sensor_capacitance_from_route(route)
                        record.settings["sensor_capacitance"] = capacitance
                    break
            needs_comparison = fit and (not fit.comparison or
                fit.comparison.get("sensor_capacitance_f") != capacitance.get("value_f"))
            if needs_comparison and record.read_map:
                try:
                    params = dict(record.read_map)
                    for name in ("d_min", "d_max"):
                        if params.get(name) is None:
                            params[name] = float("nan")
                    fit.comparison = offstate_compare.compare(record.conditions, fm.RouteModel(ref, **params), capacitance)
                except (ValueError, TypeError) as exc:
                    fit.comparison = {"status": "not_fitted", "reason": str(exc)}
            comparison = fit.comparison if fit else {}
            exp, lin = comparison.get("exponential", {}), comparison.get("linear", {})
            reasons = ([fit.reason] if fit and fit.reason else [])
            if comparison.get("reason"):
                reasons.append(comparison["reason"])
            if not record.acquisition_complete:
                reasons.append(record.acquisition_problem())
            reasons.extend(f.get("reason", "") for f in record.failures)
            decisions = record.settings.get("adaptive_decisions", [])
            if decisions:
                reasons.append("Adaptive last assessed wait %.5g ms: %s" % (
                    decisions[-1]["last_wait_s"] * 1000, decisions[-1]["reason"]))
            reason = " | ".join(dict.fromkeys(r for r in reasons if r))
            values = [w.driver.display(ref), group.group_id if group else "",
                      ("%.5g%s" % (exp["tau_off_s"] * 1000,
                                    " (bound)" if exp.get("parameter_at_bound") else "")) if exp else "",
                      "%.5g" % lin["slope_v_per_s"] if lin else "",
                      "%.4g" % (exp["rms_v"] * 1000) if exp else "",
                      "%.4g" % (lin["rms_v"] * 1000) if lin else "",
                      comparison.get("best_model") or "",
                      "%.5g" % (comparison["sensor_capacitance_f"] * 1e12)
                      if comparison.get("sensor_capacitance_f") is not None else "",
                      "%.5g" % lin["charge_loss_c_per_s"]
                      if lin.get("charge_loss_c_per_s") is not None else "",
                      record.acquisition_status, record.qualification_status, record.application_status,
                      reason + " | " + (output.evidence.get(ref) or {}).get("file", "")]
            for col, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.table.setItem(row, col, item)
        self.table.blockSignals(False)
        if self.table.rowCount():
            self.table.selectRow(0)
        self._selection_changed()
        qualified = sum(r.model() is not None for r in output.records.values())
        compared = sum(bool(r.fit and r.fit.comparison.get("status") == "fitted") for r in output.records.values())
        advice = "Select a row for compensated points and both residual curves. Comparison values are not applied."
        if any(r.fit and "extend the wait range" in r.fit.reason for r in output.records.values()):
            advice += " Use Adaptive waits where the fixed range did not resolve the decay."
        self.summary.setText(output.status_text() + "; %d model comparisons; %d qualified/bounded for force. " % (compared, qualified) +
                             ("Acquisition stopped; check the reason and reconnect before retrying."
                              if output.state == "stopped" else advice) +
                             (" Comparison CSV: " + output.comparison_file if output.comparison_file else ""))

    def load_results(self, forces):
        records, evidence = {}, {}
        for gid in forces.group_ids:
            for key, entry in forces.off_state(gid).items():
                if forces.off_state_current(gid, key):
                    ref = tuple(int(x) for x in key.split(":"))
                    records[ref] = off.record_from_manifest(entry)
                    evidence[ref] = entry.get("evidence") or {"file": ""}
        self.display_results(run.BatchResult(records, evidence))

    def completed(self, output):
        self.display_results(output)
        w, panel = self.window, self.window.force_panel
        if panel.forces is None:
            panel.forces = panel._new_inputs()
            for group in panel.group_map.ordered():
                mine = fx.results_for_group(w.session.results, group)
                if mine:
                    panel.forces.add_package(group, mine, w.settings, panel.group_map,
                                             board_instance=panel.instance(), simulated=w.sim_check.isChecked(),
                                             boot_id=w.session.boot_id)
        panel.forces.import_off_state_records(output.records, output.evidence)
        # Existing controllers may already hold trials/corrections. Keep those intact;
        # refresh only their measured candidates, without applying the new model.
        for ctl in panel._controllers.values():
            for key, entry in panel.forces.off_state(ctl.group.group_id).items():
                if panel.forces.off_state_current(ctl.group.group_id, key):
                    ref = tuple(int(x) for x in key.split(":"))
                    ctl.off_states[ref] = off.record_from_manifest(entry)
                    ctl._off_evidence[ref] = entry.get("evidence")
        panel.refresh_state()
        w.bottom_tabs.setCurrentWidget(self)
