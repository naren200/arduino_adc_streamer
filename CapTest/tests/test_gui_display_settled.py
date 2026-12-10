from test_gui_force_display import app,window,pump


def fast_settings(panel):
    for key,value in dict(window_s=.2,averaging_s=.2,timeout_s=5,minimum_change_lsb=1,
        maximum_slope_lsb_per_s=20,consistency_lsb=2).items():panel.settling_spins[key].setValue(value)


def test_calc_vinf_gates_start_and_saved_value_is_checked(window,app,tmp_path):
    cal=window.force_panel
    assert cal.measure_package() and window.wait_idle()
    panel=window.force_display;window.tabs.setCurrentWidget(panel);panel.refresh_state()
    assert not panel.start_button.isEnabled() and panel.calc_vinf_button.isEnabled()
    assert not panel.start() and 'Calculate V_inf first' in panel.status_label.text()
    fast_settings(panel)
    assert panel.start(mode='calc_vinf')
    assert pump(app,lambda:not panel.worker.isRunning(),timeout=30);app.processEvents()
    assert panel.start_button.isEnabled(),panel.status_label.text()
    assert len(panel.parameters.vinf)==5
    assert panel.start()
    assert pump(app,lambda:panel.frame is not None and len(panel.frame.t)>10,timeout=30)
    assert panel.run_session.parameters.startup['stored_vinf_used']
    assert all(panel.run_session.parameters.baselines[r]==panel.run_session.parameters.vinf['%d:%d'%r]['value_v'] for r in panel.parameters.models)
    panel.request_stop();assert pump(app,lambda:not panel.worker.isRunning(),timeout=30)
    panel.rate_spin.setValue(2)
    assert not panel.start_button.isEnabled()


def test_partial_package_can_measure_vinf_and_names_missing_plot(window,app,tmp_path):
    from test_force_v2_sources import source_file
    path,_,_,_=source_file(tmp_path,failed='2:2')
    window.force_panel.instance_edit.setText('b1');assert window.force_panel.load_method_source('V2',path)
    panel=window.force_display;panel.method_combo.setCurrentText('V2');panel.pzt_combo.setCurrentIndex(0)
    window.tabs.setCurrentWidget(panel);fast_settings(panel);panel.refresh_state()
    assert panel.calc_vinf_button.isEnabled(),panel.gain_label.text()
    assert panel.start(mode='calc_vinf');assert pump(app,lambda:not panel.worker.isRunning(),timeout=30);app.processEvents()
    assert panel.start(),panel.status_label.text()
    assert pump(app,lambda:panel.frame is not None and len(panel.frame.t)>10,timeout=30)
    assert len(panel.run_session.parameters.models)==4
    assert 'not measured' in panel.plots['C'].titleLabel.text
    assert 'Partial' in panel.plots['SUM'].titleLabel.text
    panel.request_stop();assert pump(app,lambda:not panel.worker.isRunning(),timeout=30)
    csv=panel.run_session.saved_path.with_name(panel.run_session.saved_path.name.replace('.force.json','.csv'))
    import csv as csv_module
    with csv.open(encoding='utf-8-sig') as stream:
        stream.readline();rows=list(csv_module.DictReader(stream))
    assert rows and all(row['C_force_n']=='' for row in rows)
    assert 'total_force_n_partial' in rows[0]


def test_r_l_fit_gui_runs_existing_protocol_and_publishes_current_route(window,app,tmp_path):
    import json
    from test_force_v2_sources import source_file
    from captest import v2_io
    device=window.sim_device;device.config.noise_lsb=.05;device.config.v2_r_l_ohm=6e9
    truth=device.v2.truth(2,0);truth.pop('v_vmid');truth['r_l_ohm']=10e9
    window.settings.bias['2:0']=truth['r_m_ohm'];window.apply_settings(window.settings)
    path,_,_,doc=source_file(tmp_path)
    doc['routes']['2:0'].update(truth,k_cd_per_v=0.)
    path.write_text(json.dumps(doc))
    window.force_panel.instance_edit.setText('b1');assert window.force_panel.load_method_source('V2',path)
    panel=window.v2_panel;panel.route_list.clear();panel.add_route((2,0));window.tabs.setCurrentWidget(panel)
    assert panel.start_rl_fit(),panel.message_label.text()
    assert window.wait_idle(timeout_s=60),panel.message_label.text()
    assert 'R_l fit; fixed' in panel.message_label.text(),panel.message_label.text()
    assert 'per LSB' in panel.message_label.text() and hasattr(panel,'rl_plot')
    path=v2_io.latest_path('b1',True);assert path.exists()
    record=json.loads(path.read_text())['branches']['1/TEST-1']['routes']['2:0']['current']['record']
    assert 'r_l_fit' in record and record['r_l_fit_status'] in ('FITTED','LOWER_BOUND','MODEL_MISFIT')
    assert window.force_panel.source_for('V2').source_path == path
    assert device.parked


def test_restart_mismatch_hides_force_and_offers_recalc(window,app):
    cal=window.force_panel;assert cal.measure_package() and window.wait_idle()
    panel=window.force_display;fast_settings(panel)
    assert panel.start(mode='calc_vinf');assert pump(app,lambda:not panel.worker.isRunning(),timeout=30);app.processEvents()
    window.sim_device.config.vmid+=.01
    assert panel.start();assert pump(app,lambda:not panel.worker.isRunning(),timeout=30);app.processEvents()
    assert not panel.run_session.force_started and len(panel.frame.t)==0
    assert 'Recalc V_inf' in panel.status_label.text() and panel.calc_vinf_button.text()=='Recalc V_inf'


def test_cancelled_calc_keeps_previous_saved_values_and_exclusion_is_partial(window,app):
    from test_gui_force_display import calculate_vinf
    cal=window.force_panel;assert cal.measure_package() and window.wait_idle()
    panel=window.force_display;calculate_vinf(window,app)
    before=panel.vinf_store.path.read_bytes()
    panel.settling_spins['window_s'].setValue(10);panel.settling_spins['timeout_s'].setValue(60)
    assert panel.start(mode='calc_vinf');panel.request_stop()
    assert pump(app,lambda:not panel.worker.isRunning(),timeout=30);app.processEvents()
    assert panel.vinf_store.path.read_bytes()==before
    fast_settings(panel);panel.include_checks['C'].setChecked(False)
    assert panel.start()
    assert pump(app,lambda:panel.frame is not None and len(panel.frame.t)>10,timeout=30)
    assert not panel.run_session.parameters.measured['2:2']['measured']
    assert panel.run_session.parameters.measured['2:2']['reason']=='excluded by user'
    panel.request_stop();assert pump(app,lambda:not panel.worker.isRunning(),timeout=30)


def test_r_l_widgets_override_and_reset_without_rewriting_source(window,app,tmp_path):
    from test_force_v2_sources import source_file
    path,_,_,_=source_file(tmp_path);before=path.read_bytes()
    cal=window.force_panel;cal.instance_edit.setText('b1');assert cal.load_method_source('V2',path)
    panel=window.force_display;panel.method_combo.setCurrentText('V2');panel.pzt_combo.setCurrentIndex(0)
    panel.refresh_state();original=panel.rl_spins['B'].value()
    panel.rl_spins['B'].setValue(3.)
    assert panel.parameters.models[(2,0)].params.r_l_ohm==3e9
    assert 'display override' in panel.rl_labels['B'].text()
    panel._reset_rl('B');assert panel.rl_spins['B'].value()==original
    assert path.read_bytes()==before


def test_partial_drift_fit_reports_only_measured_sensors(window, app):
    from test_gui_force_display import calculate_vinf

    assert window.force_panel.measure_package() and window.wait_idle()
    panel = window.force_display
    calculate_vinf(window, app)
    panel.include_checks['C'].setChecked(False)
    panel.fit_duration_spin.setValue(10)
    assert panel.start(mode='drift_fit')
    assert pump(app, lambda: not panel.worker.isRunning(), timeout=30)
    app.processEvents()
    assert panel.drift_fits.records, panel.status_label.text()
    fit = next(iter(panel.drift_fits.records.values()))
    assert len(fit['routes']) == 4
    assert 'C 2:2: not measured' in panel.fit_report_label.text()
    assert panel.drift_check.isEnabled()
