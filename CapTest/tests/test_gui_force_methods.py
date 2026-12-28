import json
import numpy as np
from captest import force_display as fd
from test_gui_force_display import app, window, measured, pump, calculate_vinf
from test_force_v2_sources import source_file


def test_independent_methods_share_sources_and_reject_wrong_method(window,app,tmp_path):
    cal=measured(window,app,tmp_path)
    original=cal.forces
    path,gm,settings,document=source_file(tmp_path)
    cal.instance_edit.setText('b1')
    display=window.force_display
    display.method_combo.setCurrentText('V2')
    assert cal.method_combo.currentText()=='V1' and cal.forces is original
    assert display.pzt_combo.currentIndex()==-1
    assert display.load_inputs(path)
    source=display._source()
    assert source.method=='V2' and cal.forces is original
    display.pzt_combo.setCurrentIndex(display.pzt_combo.findData('A1_PZT1'))
    display.refresh_state()
    calculate_vinf(window,app)
    assert display.start_button.isEnabled()
    assert display.parameters.method=='V2'
    assert not display.load_inputs(cal.forces_path)
    assert display._source() is source
    cal.method_combo.setCurrentText('V2')
    assert cal.forces is source and cal.pzt_combo.currentIndex()==-1
    assert cal.off_leakage_spin.isHidden() and cal.tau_measure_button.isHidden()
    cal.pzt_combo.setCurrentIndex(cal.pzt_combo.findData('A1_PZT1'))
    assert cal.prepare() and cal.controller.backend.method=='V2'
    assert cal.controller.build_record()['method']=='V2'
    cal.method_combo.setCurrentText('V1')
    assert cal.forces is original
    assert window.settings.force_views['display']['method']=='V2'
    for panel in (cal,display):
        assert panel.gate_spin.minimum()==0 and panel.gate_spin.maximum()==5 and panel.gate_spin.value()==0
        assert 'distributed' in panel.equivalent_rate_label.toolTip()


def test_center_gate_is_recorded_and_restored(window,app,tmp_path):
    measured(window,app,tmp_path)
    panel=window.force_display
    panel.gate_spin.setValue(1);panel.center_gate_spin.setValue(3)
    assert window.settings.force_views['display']['center_gate']==3
    assert panel.start()
    assert pump(app,lambda:panel.frame is not None and len(panel.frame.t)>25)
    assert 'gate outer 1 / center 3 LSB' in panel.context_label.text()
    panel.request_stop()
    assert pump(app,lambda:not panel.worker.isRunning())
    app.processEvents()
    path=panel.run_session.saved_path
    params,_,body=fd.load_recording(path)
    assert (params.gate_threshold,params.center_gate_threshold)==(1,3)
    gates=params.backend().route_gates()
    assert {gates[r] for r,p in params.positions.items() if p=='C'}=={3}
    assert {gates[r] for r,p in params.positions.items() if p!='C'}=={1}
    panel.gate_spin.setValue(0);panel.center_gate_spin.setValue(0)
    assert panel.open_recording(str(path))
    assert pump(app,lambda:not panel.operation_worker.isRunning())
    app.processEvents()
    assert (panel.gate_spin.value(),panel.center_gate_spin.value())==(1,3)


def test_fit_drift_and_view_toggle_preserve_canonical_recording(window,app,tmp_path):
    measured(window,app,tmp_path)
    panel=window.force_display
    assert not panel.drift_check.isEnabled()
    assert panel.fit_duration_spin.minimum()==10 and panel.fit_duration_spin.maximum()==600
    panel.fit_duration_spin.setValue(10)
    assert panel.start(mode='drift_fit')
    assert not panel.fit_drift_button.isEnabled() and not panel.fit_duration_spin.isEnabled()
    assert pump(app,lambda:not panel.worker.isRunning(),timeout=30)
    app.processEvents()
    assert panel.drift_fits.records,panel.status_label.text()
    report=panel.fit_report_label.text()
    assert 'fitted' in report
    for part in ('Package:','mN/s','U_corr','D_pkg','Noise walk','B ','second half minus first half'):
        assert part in report,report
    assert panel.start()
    assert pump(app,lambda:panel.frame is not None and len(panel.frame.t)>25)
    panel.request_stop()
    assert pump(app,lambda:not panel.worker.isRunning())
    app.processEvents()
    frame=panel.frame
    assert panel.drift_check.isEnabled() and panel.drift_check.isChecked()
    canonical=frame.force.copy()
    path=panel.run_session.saved_path;before=path.read_bytes()
    panel.drift_check.setChecked(False)
    np.testing.assert_array_equal(panel.frame.force,canonical)
    shown_t,shown=panel.curves['SUM'].getData()
    indices=np.searchsorted(frame.t,shown_t)
    np.testing.assert_array_equal(shown,frame.param_force[indices])
    assert 'drift correction off' in panel.context_label.text()
    assert all('drift correction off' in p.titleLabel.text for p in panel.plots.values())
    assert path.read_bytes()==before
    reopened_params,reopened,body=fd.load_recording(path)
    np.testing.assert_array_equal(reopened.force,canonical)
    assert 'measured at Start' not in panel.equivalent_rate_label.text()
    panel.drift_check.setChecked(True)
    shown_t,shown=panel.curves['SUM'].getData()
    np.testing.assert_array_equal(shown,canonical[np.searchsorted(frame.t,shown_t)])
    # Gain identity and reconnect invalidate the session attachment.
    window.force_panel.d33_spin.setValue(701)
    panel.run_session=None;panel.refresh_state()
    assert not panel.drift_check.isEnabled()
    window.disconnect_device()
    assert not panel.drift_fits.records
