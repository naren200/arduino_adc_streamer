"""Per-tab timing survives settings load and reaches the acquisition/export boundary."""
import copy
import pytest
from captest import acquisition_timing as timing, protocol, settings, v2_test as vt
from test_gui_force_display import app, window, measured


def test_7953_timing_is_owned_by_acquiring_tabs(window):
    assert not set(timing.DEFAULTS).intersection(window._field_names)
    assert set(window.acquisition_controls) == {'capacitance_auto', 'capacitance_manual',
        'offstate_auto', 'offstate_manual', 'force_calibration'}
    for name, controls in window.acquisition_controls.items():
        assert ('park_us' in controls.widgets) == (name != 'force_calibration')
        assert controls.values()['spi_clock_hz'] == 20_000_000
    manual = window.acquisition_controls['capacitance_manual']
    manual.spi_spin.setValue(10)
    manual.widgets['gap_ns'].setValue(350)
    manual.widgets['park_us'].setValue(450)
    manual.widgets['first_clock_delay_ns'].setValue(50)
    own = window.acquisition_settings('capacitance_manual')
    assert (own.spi_clock_hz, own.gap_ns, own.park_us, own.first_clock_delay_ns) == (10_000_000, 350, 450, 50)
    assert window.acquisition_settings('capacitance_auto').spi_clock_hz == 20_000_000
    assert window.settings.spi_clock_hz == 20_000_000
    own.acquisition_timing.clear()
    assert window.settings.acquisition_timing


def test_legacy_settings_seed_capacitance_only_and_round_trip(window, tmp_path):
    original = settings.Settings(spi_clock_hz=10_000_000, gap_ns=300, park_us=400,
        first_clock_delay_ns=75, array_labels=window.settings.array_labels)
    window.apply_settings(original)
    assert window.acquisition_controls['capacitance_auto'].values()['gap_ns'] == 300
    assert window.acquisition_controls['capacitance_manual'].values()['park_us'] == 400
    assert window.acquisition_controls['offstate_manual'].values()['gap_ns'] == 200
    window.acquisition_controls['offstate_auto'].spi_spin.setValue(5)
    window.scope_panel.fcd_spin.setValue(80);window.scope_panel.park_spin.setValue(1500)
    window.v2_panel.clear_rows();window.v2_panel._append_row(vt.Condition(10_000_000, 3, 20))
    window.v2_panel.fcd_spin.setValue(90);window.v2_panel.park_spin.setValue(80)
    window.collect_settings().save(tmp_path/'settings.json')
    loaded = settings.Settings.load(tmp_path/'settings.json')
    window.apply_settings(loaded)
    assert window.acquisition_controls['offstate_auto'].values()['spi_clock_hz'] == 5_000_000
    assert window.scope_panel.setup().first_clock_delay_ns == 80
    assert window.scope_panel.setup().park_us == 1500
    assert window.v2_panel.setup().first_clock_delay_ns == 90
    assert window.v2_panel.setup().park_frames == 80
    assert window.v2_panel.conditions() == [vt.Condition(10_000_000, 3, 20)]


def test_manual_measurement_and_force_export_use_tab_snapshot(window, app, tmp_path):
    controls = window.acquisition_controls['capacitance_manual']
    controls.spi_spin.setValue(10);controls.widgets['gap_ns'].setValue(300)
    controls.widgets['first_clock_delay_ns'].setValue(50);controls.widgets['park_us'].setValue(400)
    cal = window.force_panel
    assert cal.measure_package() and window.wait_idle()
    assert cal.add_results_to_file(str(tmp_path/"inputs.json")), window.log_view.toPlainText()
    raw = protocol.decode_burst_packet(window.session.raw[-1].packet)
    assert (raw.spi_clock_hz, raw.gap_ns, raw.first_clock_delay_ns, raw.park_us) == (10_000_000, 300, 50, 400)
    signature = cal.forces.data['acquisition']['signature']
    assert all(value in signature for value in ('spi_clock_hz=10000000', 'gap_ns=300', 'park_us=400', 'first_clock_delay_ns=50'))
    # A later non-capacitance job must not relabel the electrical measurements.
    assert window.start_job(lambda session: None, acquisition='scope_test') and window.wait_idle()
    assert cal.add_results_to_file(str(tmp_path/'after-scope.json'))
    assert cal.forces.data['acquisition']['signature'] == signature
    for key in ('spi_clock_hz','gap_ns','first_clock_delay_ns'):
        cal.timing_controls.widgets[key].setValue(10 if key == 'spi_clock_hz' else {'gap_ns':300,'first_clock_delay_ns':50}[key])
    assert cal.prepare(), cal.result_label.text()
    assert len(cal.controller.scan.routes) == 50
    assert cal.controller.scan.spi_clock_hz == 10_000_000


def test_timing_forms_lock_during_jobs(window):
    class Busy:
        def isRunning(self):return True
    window.worker = Busy()
    try:
        window.set_connected(True)
        assert all(not controls.isEnabled() for controls in window.acquisition_controls.values())
    finally:
        window.worker = None;window.set_connected(True)
    assert all(controls.isEnabled() for controls in window.acquisition_controls.values())


@pytest.mark.parametrize('field,value', [('spi_clock_hz',10_000_000), ('gap_ns',300),
    ('first_clock_delay_ns',50), ('park_us',400)])
def test_force_export_refuses_relabelling_actual_raw_timing(field, value):
    from test_force_export import make_session
    from captest import force_export as fx, sensor_groups
    session, _ = make_session();session.measure_channel((2,0), bursts=1)
    changed = copy.deepcopy(session.settings);setattr(changed, field, value)
    gm = sensor_groups.resolve('TestBoard_7953')
    inputs = fx.ForceInputs.new(gm, changed, simulated=True)
    before = copy.deepcopy(inputs.data)
    with pytest.raises(fx.ForceExportError, match='different.*'+field):
        inputs.add_package(gm.get('A1_PZT1'), session.results, changed, gm, simulated=True)
    assert inputs.data == before


def test_offstate_uses_its_own_spi_and_burst_timing(window):
    window.select_all(False);window.channel_boxes[(2,0)].setChecked(True)
    assert window.measure_selected() and window.wait_idle()
    controls = window.acquisition_controls['offstate_manual']
    controls.spi_spin.setValue(5);controls.widgets['gap_ns'].setValue(500)
    controls.widgets['first_clock_delay_ns'].setValue(100);controls.widgets['park_us'].setValue(800)
    window.tau_results.controls[False][1].setCurrentIndex(0)
    window.tau_results.controls[False][2].setValue(1)
    assert window.tau_results.run_selected(False) and window.wait_idle()
    recorded = window.session.off_state_records[(2,0)].settings
    assert all(recorded[k] == v for k,v in dict(spi_clock_hz=5_000_000, gap_ns=500,
        first_clock_delay_ns=100, park_us=800).items())
    assert window.sim_device.spi_clock_hz == 5_000_000
    assert window._capacitance_settings.spi_clock_hz == 20_000_000


def test_scope_setup_sends_own_first_clock_delay(window):
    from captest import scope_test as st
    panel = window.scope_panel;panel.fcd_spin.setValue(75);panel.spi_spin.setValue(10000)
    setup = panel.setup()
    st.run_scenario(window.session.client, setup, 1, board_id=window.driver.id, vref=window.settings.vref)
    assert any(" 75 " in command for command in window.sim_device.commands if command.startswith("capscope"))
    assert window.sim_device.spi_clock_hz == 10_000_000
