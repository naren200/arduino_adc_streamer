"""Live delivery must remain responsive while integrating every captured visit."""
from types import SimpleNamespace

import numpy as np

from captest import capture as cap, force_display as fd
from test_force_display_v2 import fixture
from test_capture_batching import packets, REFS


def test_live_frames_refresh_within_fifty_milliseconds(tmp_path, monkeypatch):
    params, _ = fixture()
    run = fd.ForceDisplaySession(params, SimpleNamespace(), tmp_path, simulated=False)
    assert run.capture.assembly_batch_chunks == 64
    run.capture.running = True
    monkeypatch.setattr(run.capture, 'poll', lambda: None)
    monkeypatch.setattr(run, '_consume', lambda: None)
    frames = []
    monkeypatch.setattr(run.accumulator, 'frame', lambda: frames.append(True))
    clock = [0.]
    monkeypatch.setattr(fd, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    for moment, count in ((.049, 0), (.05, 1), (.099, 1), (.100, 2)):
        clock[0] = moment
        assert run.tick()
        assert len(frames) == count


def test_batched_v2_live_force_and_drift_are_bit_identical_to_individual_packets():
    raw = packets(6000)
    params, _ = fixture()
    params.startup = dict(state='completed', mode='display_start', t0=0.,
        seeds={'%d:%d' % r: dict(sample_index=1, timestamp_s=(i * 1600 + 780) / 600e6)
               for i, r in enumerate(REFS)})
    # The assembler uses the first connection timestamp as its origin.
    first = cap.decode_chunk(raw[0]);origin = int(first.ts_conn[0, 0])
    for i, ref in enumerate(REFS):
        params.startup['seeds']['%d:%d' % ref]['timestamp_s'] = (((int(first.ts_rel[0, i]) - origin) & 0xffffffff) + 118800) / 600e6
    params.startup['t0'] = max(s['timestamp_s'] for s in params.startup['seeds'].values())
    frames = []
    for batch in (1, 64):
        chunks = [];asm = cap.CaptureAssembler(cap.ScanConfig(REFS), on_samples=chunks.append)
        acc = fd.ForceAccumulator(params)
        for start in range(0, len(raw), batch):
            if batch == 1:asm.feed_bytes(raw[start])
            else:asm.feed_many(raw[start:start + batch])
            if not chunks:continue
            data = {r:{k:np.concatenate([c[r][k] for c in chunks]) for k in chunks[0][r]} for r in REFS}
            chunks.clear()
            for d in data.values():d.update(t_m=d['tc'], t_l=d['toff'])
            acc.append(data)
        assert asm.result().valid and asm.sweeps == 6000
        frames.append(acc.frame(full=True))
    for field in ('t', 'force', 'param_force', 'drift_force'):
        np.testing.assert_array_equal(getattr(frames[0], field), getattr(frames[1], field))
    for ref in REFS:
        np.testing.assert_array_equal(frames[0].channels[ref][1], frames[1].channels[ref][1])


def test_batched_poll_and_stop_keep_original_raw_packets_and_replay(tmp_path):
    from test_capture_receiver import StreamingClient

    class FiveRouteClient(StreamingClient):
        def __init__(self):
            super().__init__(count=2000)
            self.config = cap.ScanConfig(REFS)
            self.raw = packets(self.count)
        def chunk(self, seq, final=False):return self.raw[-1] if final else self.raw[seq]

    client = FiveRouteClient()
    session = cap.CaptureSession(client, client.config, REFS, record_path=tmp_path / 'batch.cap',
        background_read=True, assembly_batch_chunks=64, poll_timeout=.001)
    session.start();assert client.produced.wait(3)
    assert session.poll() == session.max_chunks_per_poll
    result = session.stop()
    assert result.valid and result.sweeps == client.count
    data = (tmp_path / 'batch.cap').read_bytes()
    assert data.endswith(b''.join(client.raw))
    replay = cap.replay_file(result.raw_file)
    assert replay.valid and replay.raw_sha256 == result.raw_sha256
    for ref in REFS:
        for key, value in result.samples[ref].items():
            np.testing.assert_array_equal(value, replay.samples[ref][key])
