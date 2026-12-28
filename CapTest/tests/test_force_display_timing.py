"""Rate planning, pre-start guards, and timestamp evidence for the five-route display."""
import copy
import json
from dataclasses import replace

import numpy as np
import pytest

from captest import capture, force_display as fd, force_display_timing as timing, protocol, sensor_groups
from test_force_session import make_rig, make_controller, GID
from test_force_v2_sources import source_file, load

REFS = tuple((2, i) for i in range(5))


@pytest.mark.parametrize('rate', [500., 600., 2000., 3000., 10_000., 20_000.])
def test_rate_to_lag_quantisation_including_endpoints(rate):
    scan = timing.scan_for_rate(REFS, rate)
    result = timing.prediction(scan, 'V1', rate)
    assert scan.routes == REFS and scan.wire_routes == REFS
    assert result['base_sweep_s'] == pytest.approx(28.44e-6)
    assert abs(result['sweep_period_s'] - 1 / rate) <= 1e-6
    if timing.MIN_RATE_HZ <= result['sampling_rate_achieved_hz'] <= timing.MAX_RATE_HZ:
        assert timing.scan_for_rate(REFS, result['sampling_rate_achieved_hz']) == scan
    assert scan.lag_us == round(scan.lag_us)
    assert scan.lag_us == round((1 / rate - result['base_sweep_s']) * 1e6)


@pytest.mark.parametrize('rate', [499., 20_001., 0., float('nan'), float('inf')])
def test_fixed_rate_limits_refuse(rate):
    with pytest.raises(capture.CaptureError, match='500 Hz.*20 kHz.*unverified'):
        timing.scan_for_rate(REFS, rate)


def test_slow_spi_limit_and_actual_clock_divider():
    with pytest.raises(capture.CaptureError, match='zero-lag sweep limit'):
        timing.scan_for_rate(REFS, 4000., spi_clock_hz=1_000_000)
    scan = timing.scan_for_rate(REFS, 600., spi_clock_hz=19_000_000)
    assert timing.base_sweep_s(scan) == pytest.approx(18 * (
        16 / protocol.actual_spi_hz(19_000_000) + 200e-9 + .58e-6))
    slow = capture.ScanConfig(REFS, spi_clock_hz=1_000_000)
    assert timing.scan_for_rate(REFS, 1 / timing.base_sweep_s(slow), spi_clock_hz=1_000_000).lag_us == 0


def test_v1_uses_fit_schedule_even_with_other_global_settings_and_calibration_lag(tmp_path):
    groups = sensor_groups.resolve('TestBoard_7953'); rig = make_rig(groups)
    controller = make_controller(groups, rig, tmp_path, scan_lag_us=500)
    rig[2].spi_clock_hz = 10_000_000;rig[2].gap_ns = 400;rig[2].first_clock_delay_ns = 100
    first = fd.parameters_from_calibration(rig[3], groups, GID, rig[2], controller=controller,
        spi_clock_hz=2_000_000, gap_ns=800, first_clock_delay_ns=500, sampling_rate_hz=3000.)
    assert first.scan.routes == REFS
    assert first.scan.spi_clock_hz == 20_000_000 and first.scan.gap_ns == 200
    assert first.scan.first_clock_delay_ns == 25
    assert not capture.schedule_mismatches(rig[3].data['acquisition']['signature'], first.scan)
    assert len(controller.scan.routes) == 50 and controller.scan.lag_us == 500
    second = fd.parameters_from_calibration(rig[3], groups, GID, rig[2], sampling_rate_hz=600.)
    assert first.backend().basis_hash() != second.backend().basis_hash()


def test_v2_spi_range_warns_per_sensor_using_actual_clock(tmp_path):
    path, groups, settings, doc = source_file(tmp_path)
    for row in doc['routes'].values():row['spi_hz_range'] = [10_000_000, 20_000_000]
    path.write_text(json.dumps(doc));source = load(path, groups, settings)
    settings.spi_clock_hz = 3_000_000  # The display no longer depends on global SPI.
    inside = fd.parameters_from_calibration(source, groups, GID, settings, spi_clock_hz=15_000_000)
    assert inside.scan.spi_clock_hz == 15_000_000
    assert not any('SPI extrapolation' in n for n in inside.notes)
    outside = fd.parameters_from_calibration(source, groups, GID, settings, spi_clock_hz=5_000_000)
    assert sum('SPI extrapolation' in n for n in outside.notes) == 5
    assert any('C (2:2)' in n for n in outside.notes)


def test_leak_preflight_names_sensor_minimum_and_uses_each_models_rl(tmp_path):
    path, groups, settings, doc = source_file(tmp_path)
    doc['routes']['2:2']['r_l_ohm'] = 100_000_000
    path.write_text(json.dumps(doc));source = load(path, groups, settings)
    before = copy.deepcopy(source.document)
    with pytest.raises(capture.CaptureError, match=r'C \(2:2\): lowest valid rate 4\.9.*kHz.*R_l 0\.1'):
        fd.parameters_from_calibration(source, groups, GID, settings, sampling_rate_hz=600.)
    fast = fd.parameters_from_calibration(source, groups, GID, settings, sampling_rate_hz=10_000.)
    assert fast.sampling['predicted']['2:2']['t_l_s'] < .0002
    assert source.document == before


def test_session_rechecks_leak_before_stream_start(tmp_path):
    from test_force_display_v2 import fixture
    from test_capture import make
    params, _ = fixture()
    params.scan = timing.scan_for_rate(REFS, 600.)
    params.models[(2, 2)] = replace(params.models[(2, 2)],
        params=replace(params.models[(2, 2)].params, r_l_ohm=100_000_000))
    client, device, _ = make(version='1.12.0')
    with pytest.raises(capture.CaptureError, match=r'C \(2:2\): lowest valid rate'):
        fd.ForceDisplaySession(params, client, tmp_path, simulated=True)
    assert device.scan.sessions_started == 0 and not list(tmp_path.glob('*.cap'))


@pytest.mark.parametrize('method', ['V1', 'V2'])
@pytest.mark.parametrize('rate', [600., 3000.])
def test_simulated_display_at_two_rates_records_timing_and_replays(tmp_path, method, rate, record_property):
    from test_capture import make
    from test_force_display_v2 import fixture
    if method == 'V1':
        groups = sensor_groups.resolve('TestBoard_7953');rig = make_rig(groups, firmware_version='1.12.0')
        params = fd.parameters_from_calibration(rig[3], groups, GID, rig[2], sampling_rate_hz=rate)
        client, device = rig[:2]
    else:
        client, device, _ = make(version='1.12.0', noise=.3, frame_jitter_ns=0)
        params, _ = fixture();params.scan = timing.scan_for_rate(REFS, rate)
        params.sampling = timing.prediction(params.scan, method, rate)
    device.scan.force = lambda t: min(max(t - 3.1, 0.) * .1, .02)
    run = fd.ForceDisplaySession(params, client, tmp_path / method, simulated=True)
    # Run past the normal three-second start-up using the simulator's independent sweep period.
    period = 12 * (1e-6 + device.config.overhead_ns * 1e-9) + params.scan.lag_us * 1e-6
    run.start(max_sweeps=int(3.5 / period) + 1)
    while run.tick():pass
    assert run.finish().valid and not run.error
    assert run.force_started and len(run.frame.t) > 5
    assert run.result.config.routes == REFS and run.result.config.wire_routes == REFS
    assert device.scan.force_method == method
    restored, replay, body = fd.load_recording(run.saved_path)
    np.testing.assert_array_equal(replay.force, run.frame.force)
    assert body['format'] == 'captest-force-display-3'
    sampling = body['sampling']
    assert sampling == restored.sampling == body['parameters']['sampling']
    assert sampling['sampling_rate_requested_hz'] == rate
    assert sampling['sampling_rate_achieved_hz'] == pytest.approx(1 / (28.44e-6 + params.scan.lag_us * 1e-6))
    for ref, data in run.result.samples.items():
        key = '%d:%d' % ref; row = sampling['measured_median'][key]
        assert row['t_m_s'] == pytest.approx(np.median(data['t_m' if method == 'V2' else 'tc']))
        assert row['t_l_s'] + row['t_m_s'] == pytest.approx(np.median(np.diff(data['t'])), abs=2e-9)
    record_property('sampling', sampling)
    print(method, rate, sampling)


def test_zero_lag_five_route_simulator_sweep_is_measured_not_assumed(tmp_path, record_property):
    from test_capture import make
    client, _, _ = make(version='1.12.0', frame_jitter_ns=0)
    scan = capture.ScanConfig(REFS)
    run = capture.CaptureSession(client, scan, REFS, record_path=tmp_path / 'zero.cap')
    run.start(max_sweeps=64)
    while run.running:run.poll()
    result = run.stop();assert result.valid
    measured = np.median(np.diff(result.samples[REFS[0]]['t']))
    assert measured == pytest.approx(13.2e-6, abs=2e-9)
    assert timing.base_sweep_s(scan) == pytest.approx(28.44e-6)
    record_property('simulator_base_sweep_s', measured)
    print('zero-lag simulator sweep', measured, 'frame-model estimate', timing.base_sweep_s(scan))


@pytest.mark.parametrize('fault', ['gap', 'overrun'])
def test_fault_at_twenty_khz_stops_and_records_explicit_problem(tmp_path, fault):
    from test_force_display_v2 import fixture
    from test_capture import make
    client, device, _ = make(version='1.12.0')
    params, _ = fixture();params.scan = timing.scan_for_rate(REFS, timing.MAX_RATE_HZ)
    if fault == 'gap':device.scan.faults.drop_chunk_seq = 1
    else:
        device.scan.faults.overrun_after_sweep = 8;device.scan.faults.overrun_count = 2
    run = fd.ForceDisplaySession(params, client, tmp_path, simulated=True)
    run.start(max_sweeps=64)
    while run.tick():pass
    assert not run.finish().valid
    _, _, body = fd.load_recording(run.saved_path)
    assert fault.upper() in run.error and fault.upper() in body['error']
    assert not body['force_valid'] and not body['capture_valid']


def test_old_recording_is_refused_without_conversion(tmp_path):
    path = tmp_path / 'old.force.json'
    original = json.dumps(dict(format='captest-force-display-2'))
    path.write_text(original)
    with pytest.raises(ValueError, match='Obsolete'):
        fd.load_recording(path)
    assert path.read_text() == original
