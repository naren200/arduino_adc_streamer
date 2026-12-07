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


class DisplayWorker(QtCore.QThread):
    frame_ready = QtCore.pyqtSignal(object)
    status = QtCore.pyqtSignal(str)
    done = QtCore.pyqtSignal(str)

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self.stop_requested = threading.Event()

    def run(self):
        error = ""
        last_frame = None
        try:
            self.session.start()
            cfg = self.session.capture.config
            self.status.emit("Recording: scanning %d routes, streaming %d. Force is relative to Start." %
                             (len(cfg.routes), len(cfg.wire_routes)))
            while not self.stop_requested.is_set():
                running = self.session.tick()
                if self.session.frame is not last_frame:
                    last_frame = self.session.frame
                    self.frame_ready.emit(last_frame)
                if not running:
                    break
                # The hardware may deliver one chunk per sweep (~5,000/s at
                # 50 us added lag). Sleeping after every 32 chunks builds a
                # receive backlog, especially with Windows sleep granularity.
                # Capture.poll blocks for data and bounds each work slice.
                if self.session.simulated:
                    self.msleep(2)  # the virtual device otherwise runs without a clock limit
                else:
                    self.yieldCurrentThread()
        except Exception as exc:
            error = "%s: %s" % (type(exc).__name__, exc)
            self.session.error = error
        finally:
            self.status.emit("Stopping and saving the recording...")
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
        self._operation_completed = None
        self._build()
        self._load_groups()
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
        form = QtWidgets.QFormLayout()
        self.array_combo = QtWidgets.QComboBox()
        self.pzt_combo = QtWidgets.QComboBox()
        form.addRow("Array", self.array_combo)
        form.addRow("PZT package", self.pzt_combo)
        layout.addLayout(form)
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
        colors = {"SUM":"#e8e8e8", "B":"#4d9be6", "L":"#e7a147", "C":"#b57be0", "R":"#4ac394", "T":"#ee7777"}
        for i, name in enumerate(("SUM", "B", "L", "C", "R", "T")):
            plot = self.graphs.addPlot(row=i//2,col=i%2,title="Package sum" if name=="SUM" else name)
            plot.setLabel("left","Relative force",units="N");plot.setLabel("bottom","Device time",units="s")
            plot.addItem(pg.InfiniteLine(pos=0,angle=0,pen=pg.mkPen("#ed4242",style=QtCore.Qt.PenStyle.DashLine)))
            curve = plot.plot(pen=pg.mkPen(colors[name],width=2 if name=="SUM" else 1.4))
            self.plots[name], self.curves[name] = plot, curve
            if name != "SUM":plot.setXLink(self.plots["SUM"])
        self.array_combo.currentIndexChanged.connect(self._array_changed)
        self.pzt_combo.currentIndexChanged.connect(self._selection_changed)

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
        self.opened_path=self.opened_body=None
        self.frame=None;self.run_session=None
        for curve in self.curves.values():curve.setData([],[])
        self.refresh_state()

    def _resolve(self):
        cal = self.window.force_panel
        if cal.forces is None:raise ValueError("Load the full force-input JSON first.")
        gid = self.group_id()
        controller = cal.controller if cal.controller and cal.controller.group.group_id == gid else None
        if controller is None:
            for item in reversed(list(cal._controllers.values())):
                if item.group.group_id == gid:
                    controller=item;break
        return fd.parameters_from_calibration(cal.forces,cal.group_map,gid,self.window.settings,
            controller=controller,current_d33=cal.d33_spin.value()*1e-12 if cal.group_id()==gid else None,
            fallback_lag=cal.lag_spin.value())

    def _describe(self, parameters):
        measured = force_sources.measurement_text(parameters.provenance)
        self.measurement_label.setText(measured)
        self.measurement_label.setToolTip("\n".join("%s: %s" % (p, t or "unknown")
            for p, t in parameters.provenance.get("captest_route_times", {}).items()))
        self.gain_label.setText("d33_eff: %+.3f pC/N (%s; %s)." %
            (parameters.d33*1e12,parameters.gain_status,parameters.gain_source))
        self.gain_label.setToolTip("Without a fitted package gain, this uses the current initial d33 in Force Calibration.")
        if parameters.drift:
            types = sorted({m.kind for m in parameters.leakage.values() if m.active})
            currents=sorted({m.current_c_per_s*1e12 for m in parameters.leakage.values() if m.current_c_per_s})
            leakage = ("%g pC/s per channel" % currents[0] if len(currents)==1 else ", ".join(types) or "off")
            self.correction_label.setText("Drift: saved unloaded correction included. Off leakage: %s." % leakage)
        else:self.correction_label.setText("Drift: off. Off leakage: off (no valid unloaded correction).")
        self.correction_label.setToolTip("\n".join(parameters.notes))
        self.scan_label.setText("Added lag: %d us. Parameters frozen for each recording." % parameters.scan.lag_us)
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
        v2=getattr(self.window,"v2_panel",None)
        error="\n".join(filter(None,(cal._input_load_error,getattr(v2,"latest_error",""))))
        self.file_error_label.setText(error)
        self.file_error_label.setVisible(bool(error))
        other_busy = bool(cal and cal.is_busy()) or bool(self.window.worker and self.window.worker.isRunning())
        other_busy |= bool(self.window.script_worker and self.window.script_worker.isRunning())
        ready=False
        if not busy and not other_busy and (self.opened_path is not None or self.run_session is not None):
            ready=bool(cal and cal.forces and not cal.forces.quality_issues(self.group_id()))
        elif not busy and not other_busy:
            try:
                params=self._resolve();ready=True
                if self.opened_path is None and self.run_session is None:
                    self.parameters=params;self._describe(params)
            except Exception as exc:
                if self.opened_path is None and self.run_session is None:
                    self.parameters=None;self.gain_label.setText(str(exc));self.correction_label.setText("");self.scan_label.setText("")
                    self.context_label.setText("")
                    self.measurement_label.setText(force_sources.measurement_text(
                        force_sources.measurement_provenance(cal.forces, self.group_id()))
                        if cal and cal.forces else "Electrical measurement time: unavailable.")
        source = (self.parameters.provenance.get("source_file") if self.parameters and
                  (self.run_session is not None or self.opened_path is not None) else
                  str(cal.forces_path) if cal and cal.forces_path else None)
        selection = (self.parameters.provenance.get("source_selection", "recorded parameters")
                     if self.parameters and (self.run_session is not None or self.opened_path is not None)
                     else getattr(cal.forces, "source_selection", "loaded file") if cal and cal.forces else "")
        self.source_label.setText("Source: %s — %s" % (selection,Path(source).name) if source
                                 else cal._source_error or "Measure a package or load a full force-input file.")
        self.source_label.setToolTip(source or "")
        self.start_button.setEnabled(not busy and not other_busy and ready and self.window.session is not None and self.window.firmware_is_ready())
        self.stop_button.setEnabled(bool(self.worker and self.worker.isRunning()))
        self.save_button.setEnabled(not busy and self.run_session is not None and self.run_session.saved_path is not None)
        self.open_button.setEnabled(not busy and not other_busy)
        self.load_button.setEnabled(not busy and not other_busy)
        self.latest_button.setEnabled(not busy and not other_busy and cal.latest_button.isEnabled())
        self.array_combo.setEnabled(not busy);self.pzt_combo.setEnabled(not busy)

    def load_inputs(self,path=None):
        if self.is_busy():return False
        if path is None:
            path, _ = open_result_file(self,"Load full force-input file",
                str(settings_module.results_dir(self.window.driver.id)),
                "Force-input JSON (force_inputs*.json);;All JSON (*.json)")
            if not path:return False
        result=self.window.force_panel.load_inputs(path)
        if result:
            self._selection_changed()
        return result

    def use_latest_measurements(self, _checked=False):
        if self.is_busy():return False
        result = self.window.force_panel.use_latest_measurements()
        if result:self._selection_changed()
        return result

    def start(self):
        if not self.window.connected_arrays.ready():return False
        if self.is_busy() or self.window.is_force_busy() or self.window.session is None:return False
        if self.window.worker and self.window.worker.isRunning():return False
        if self.window.script_worker and self.window.script_worker.isRunning():return False
        if not self.window.firmware_is_ready():return False
        try:
            parameters=self._resolve()
            self.run_session=fd.ForceDisplaySession(parameters,self.window.session.client,
                settings_module.results_dir(self.window.driver.id)/"force_display",
                simulated=self.window.sim_check.isChecked())
        except Exception as exc:
            self.status_label.setText("Cannot start: "+str(exc));return False
        self.parameters=parameters;self.opened_path=self.opened_body=None;self.frame=None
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

    def _draw(self,frame):
        if frame is None or self.parameters is None:return
        self.frame=frame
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
        self.quality_label.setText("; ".join(self.parameters.notes+frame.warnings))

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
        if self.is_busy() or self.run_session is None or self.run_session.result is None:return False
        if path is None:
            path,_=QtWidgets.QFileDialog.getSaveFileName(self,"Save force display",str(self.run_session.saved_path),
                                                       "Force display recording (*.force.json)")
        if not path:return False
        def completed(target):
            target=Path(target);png=target.with_name(target.name[:-len(".force.json")]+".png")
            if not self.workspace.grab().save(str(png)):
                self.status_label.setText("Data saved, but the graph PNG could not be written.");return
            body=force_evidence.read_json(target);body["graph_png"]={"file":png.name}
            body["graph_view"]={"ranges":{name:plot.viewRange() for name,plot in self.plots.items()},
                                "follow_live":self.follow_check.isChecked(),"history_s":self.history_spin.value()}
            force_evidence.write_json(target,body)
            self.status_label.setText("Saved graphs, raw data, CSV and parameters: "+str(target))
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
            view=body.get("graph_view",{})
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
