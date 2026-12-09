"""Batching changes host work granularity, never wire bytes or fault boundaries."""
from dataclasses import replace

import numpy as np
import pytest

from captest import capture as cap

REFS = tuple((2, ch) for ch in range(5))


def packets(count=300, origin=0xffff0000):
    result = []
    for seq in range(count):
        conn = ((origin + seq * 118800 + np.arange(5) * 1600) & 0xffffffff)[None, :].astype(np.uint32)
        rel = ((conn.astype(np.uint64) + 780) & 0xffffffff).astype(np.uint32)
        words = np.array([[(ch << 12) | (2048 + seq % 7) for ch in range(5)]], dtype=np.uint16)
        chunk = cap.Chunk(7, 8, seq, seq, 5, 0, 0, 600_000_000,
            conn, rel, words, np.full((1, 5), (15 << 12) | 2048, dtype=np.uint16))
        result.append(cap.encode_chunk(chunk))
    last = replace(chunk, seq=count, first_sweep=count, flags=cap.FLAG_FINAL | cap.FLAG_STOPPED,
        ts_conn=conn[:0], ts_rel=rel[:0], sensor=words[:0], vmid=words[:0])
    result.append(cap.encode_chunk(last))
    return result


def assemble(raw, batch):
    emitted = []
    asm = cap.CaptureAssembler(cap.ScanConfig(REFS), on_samples=emitted.append)
    for start in range(0, len(raw), batch):
        if batch == 1:asm.feed_bytes(raw[start])
        else:asm.feed_many(raw[start:start + batch])
    return asm, emitted


def assert_equal(raw):
    plain, plain_emitted = assemble(raw, 1)
    batched, batched_emitted = assemble(raw, 64)
    assert batched.finished == plain.finished
    assert batched._next_seq == plain._next_seq
    assert batched._next_sweep == plain._next_sweep
    before, after = plain.result(), batched.result()
    assert after.reasons() == before.reasons()
    assert after.tag_errors == before.tag_errors and after.reset_failures == before.reset_failures
    assert after.vd_by_adc == before.vd_by_adc
    for ref, data in before.samples.items():
        for key, values in data.items():
            np.testing.assert_array_equal(after.samples[ref][key], values)
            a = np.concatenate([row[ref][key] for row in plain_emitted])
            b = np.concatenate([row[ref][key] for row in batched_emitted])
            np.testing.assert_array_equal(b, a)


def test_batching_retains_every_timestamp_word_callback_and_wrap():
    assert_equal(packets())


@pytest.mark.parametrize('fault', ['crc', 'truncated', 'gap', 'sweep', 'session', 'boot',
    'overrun', 'tag_flag', 'bad_tag', 'reset', 'time', 'cpu', 'routes'])
def test_faults_keep_exact_individual_packet_reports_and_intact_prefix(fault):
    raw = packets();index = 93
    chunk = cap.decode_chunk(raw[index])
    if fault == 'crc':raw[index] = raw[index][:-1] + bytes([raw[index][-1] ^ 1])
    elif fault == 'truncated':raw[index] = raw[index][:12]
    elif fault == 'gap':del raw[index]
    else:
        if fault == 'sweep':chunk = replace(chunk, first_sweep=chunk.first_sweep + 1)
        elif fault == 'session':chunk = replace(chunk, session=99)
        elif fault == 'boot':chunk = replace(chunk, boot_id=99)
        elif fault == 'overrun':chunk = replace(chunk, flags=cap.FLAG_OVERRUN, dropped_total=1)
        elif fault == 'tag_flag':chunk = replace(chunk, flags=cap.FLAG_TAG_ERRORS)
        elif fault == 'bad_tag':chunk.sensor[0, 0] = (7 << 12) | 2048
        elif fault == 'reset':chunk.vmid[0, 0] += 100
        elif fault == 'time':chunk.ts_rel[0, 2] = chunk.ts_conn[0, 2] - 100
        elif fault == 'cpu':chunk = replace(chunk, cpu_hz=500_000_000)
        elif fault == 'routes':chunk = replace(chunk, n_routes=4, ts_conn=chunk.ts_conn[:, :4],
            ts_rel=chunk.ts_rel[:, :4], sensor=chunk.sensor[:, :4], vmid=chunk.vmid[:, :4])
        raw[index] = cap.encode_chunk(chunk)
    assert_equal(raw)


def test_clean_batches_reduce_numpy_assembly_calls_without_omitting_sweeps(monkeypatch):
    raw = packets(1000)
    asm = cap.CaptureAssembler(cap.ScanConfig(REFS))
    sizes = []
    original = asm._add_records

    def observe(chunk):
        sizes.append(chunk.n_sweeps)
        return original(chunk)

    monkeypatch.setattr(asm, '_add_records', observe)
    for start in range(0, len(raw), 64):asm.feed_many(raw[start:start + 64])
    assert asm.result().valid and asm.sweeps == 1000
    assert sum(sizes) == 1000 and len(sizes) < 100
    assert max(sizes) == 64
