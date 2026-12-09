"""Regression for high-rate drift fits timing out behind their own analysis backlog."""
from types import SimpleNamespace
import copy

import numpy as np
import pytest

from captest import capture as cap, force_display as fd, sensor_groups
from captest.force_startup import StartupSettings
from test_capture_receiver import StreamingClient
from test_force_session import make_rig, GID


def test_stop_ack_is_not_timed_out_by_decoding_already_received_chunks(tmp_path, monkeypatch):
    client = StreamingClient(count=12)
    refs = [(2, i) for i in range(5)]
    session = cap.CaptureSession(client, client.config, refs, background_read=True,
        record_path=tmp_path / 'backlogged.cap', poll_timeout=.01)
    session.start()
    assert client.produced.wait(3)
    clock = [0.]
    original = session.assembler.feed_bytes

    def slow_decode(payload):
        original(payload)
        clock[0] += 1.  # A consumer backlog takes longer to decode than STOP_DRAIN_S.

    monkeypatch.setattr(session.assembler, 'feed_bytes', slow_decode)
    monkeypatch.setattr(cap, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    result = session.stop()
    assert result.valid, result.reasons()
    assert result.sweeps == client.count
    assert session.assembler.finished
    assert session.stop_diagnostics['acknowledged']
    assert session.stop_diagnostics['drained_chunks'] == client.count + 1
    assert session.stop_diagnostics['decode_s'] > cap.STOP_DRAIN_S
    assert session.stop_diagnostics['receiver_at_request']['peak_bytes'] > 0
    assert not session._receiver.thread.is_alive()
    replay = cap.replay_file(result.raw_file, keep_routes=refs)
    assert replay.valid and replay.sweeps == client.count
    for ref in refs:
        for key, values in result.samples[ref].items():
            np.testing.assert_array_equal(replay.samples[ref][key], values)


def test_drift_statistics_run_only_after_capture_is_stopped(tmp_path, monkeypatch):
    groups = sensor_groups.resolve('TestBoard_7953')
    rig = make_rig(groups, firmware_version='1.12.0')
    parameters = fd.parameters_from_calibration(rig[3], groups, GID, rig[2])
    run = fd.ForceDisplaySession(parameters, rig[0], tmp_path, simulated=True, mode='drift_fit',
        startup_settings=StartupSettings(fit_duration_s=10))
    statistics = run.startup._statistics
    calls = []

    def after_stop(*args, **kwargs):
        calls.append(True)
        assert run.capture.closed and not run.capture.running
        assert not rig[1].scan.streaming and rig[1].parked
        return statistics(*args, **kwargs)

    monkeypatch.setattr(run.startup, '_statistics', after_stop)
    run.start()
    frozen_sizes = None
    try:
        while run.tick():
            if 't0' in run.startup.record:
                sizes = {r: len(d['t']) for r, d in run.startup.samples.items()}
                if frozen_sizes is None:frozen_sizes = sizes
                else:assert sizes == frozen_sizes  # history is not recopied throughout acquisition
    finally:
        if not run.capture.closed:run.finish()
    assert calls and run.result.valid and not run.error
    assert run.parameters.startup['state'] == 'completed'
    assert run.parameters.startup['status'] == 'fitted'
    assert run.parameters.startup['correction_enabled']
    assert all(len(d['t']) > frozen_sizes[r] for r, d in run.startup.samples.items())
    _, _, body = fd.load_recording(run.saved_path)
    assert body['capture_stop']['acknowledged']


@pytest.mark.parametrize('fault,reason', [('missing_ack', 'did not acknowledge'),
    ('missing_final', 'without its final chunk'), ('rejected', 'rejected capstop')])
def test_fast_stop_drain_still_rejects_real_stop_failures(fault, reason, monkeypatch):
    client = StreamingClient(count=3)
    session = cap.CaptureSession(client, client.config, [(2, 0)], background_read=True, poll_timeout=.001)
    session.start();assert client.produced.wait(3)

    def stop_with_fault():
        if fault != 'missing_final':
            client.wire.put(('chunk', client.chunk(client.count, final=True)), timeout=1)
        if fault != 'missing_ack':client.wire.put(('ack', fault != 'rejected'), timeout=1)

    monkeypatch.setattr(client, 'capture_stop', stop_with_fault)
    monkeypatch.setattr(cap, 'STOP_DRAIN_S', .02)
    result = session.stop()
    assert not result.valid
    assert any(reason in r for r in result.reasons())
    assert not session._receiver.thread.is_alive()


def test_deferred_fit_preserves_all_statistics_and_fit_windows():
    from test_force_startup import fixture
    backend, samples = fixture(14)
    settings = StartupSettings(fit_duration_s=10)
    immediate = copy.deepcopy(backend).startup('drift_fit', gain=300e-12, settings=settings)
    deferred = copy.deepcopy(backend).startup('drift_fit', gain=300e-12, settings=settings)
    expected = immediate.update(samples)
    ready = deferred.feed(samples, defer_drift_fit=True)
    assert ready['status'] == 'ready_to_fit' and ready['state'] == 'running'
    assert not ready['routes']  # no statistics calculated while acquisition is active
    actual = deferred.feed({})
    assert actual == expected
