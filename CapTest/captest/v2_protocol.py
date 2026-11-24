"""Wire protocol of the CapTest ``capv2`` command (TestBoard_7953_CapTest firmware 1.11.0).

``capv2`` runs one sensor alternating with Vmid with two independent added waits and records
every frame (pre-switch Vmid group, transient and settled tail) into RAM. The reply is an info
line, ``#OK``, then a record in CRC-checked ``CV`` chunks (record layout 1, little-endian):

Chunk header (16 bytes): magic 'CV', layout u8, kind u8 (1 run header, 2 frames), total bytes
u16 (incl. CRC), sequence u16 (0 for the run header, 1.. for frame chunks), run id u32, and a
kind-specific u32 (run header: frames recorded; frames: index of the first frame). The payload
follows, then CRC-16/CCITT-FALSE over everything before it.

Frame chunk payload: n response words (u16, tag in the top 4 bits) then n timestamps (u32
cycle counter right after CS falls). Run header payload: see ``_RUN_HEADER``.

The existing ``CB`` burst packet and its flags are not touched.

Firmware 1.12.0 adds to the info line the LPSPI CCR and source clock, an independent 64-bit
pattern duration (``pattern_cycles_hi``/``_lo`` over ``pattern_intervals`` intervals, read just
before each CS fall) and the first release frame's timestamp (``release_ts``), and answers
``capv2timing`` (software characterisation of the frame start). The disconnected wait is
``lag_l_ns`` (1.11.0 printed ``lag_e_ns``; both are accepted; the command is positional).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from .protocol import (FormatError, CrcError, TruncatedPacketError, VMID_CHANNEL, crc16_ccitt_false,
                       parse_key_values)

V2_MIN_FIRMWARE = (1, 11, 0)
V2_TIMING_FIRMWARE = (1, 12, 0)        # capv2timing, batch duration and CCR in the info line
TIMING_MAX_FRAMES = 64
LAYOUT = 1
MAGIC = b"CV"
CHUNK_HEADER_BYTES = 16
RUN_HEADER_PAYLOAD_BYTES = 80
KIND_RUN_HEADER = 1
KIND_FRAMES = 2
FRAMES_PER_CHUNK = 336
MAX_FRAMES = 32768
MIN_PARK_FRAMES = 16
MAX_PARK_FRAMES = 1024
MIN_PATTERN_FRAMES = 8
MAX_LAG_NS = 1_000_000_000
LONG_WAIT_NS = 100_000              # waits above this run with interrupts enabled
BLOCK_US = 5000
MAX_RUN_S = 600
MAX_CHUNK_BYTES = CHUNK_HEADER_BYTES + 6 * FRAMES_PER_CHUNK + 2
LEAD_FRAMES = 2

FLAG_PERIOD_TOO_SHORT = 1 << 0
FLAG_ACQUISITION_SHORT = 1 << 1
FLAG_INCOMPLETE = 1 << 2
FLAG_TAG_ERRORS = 1 << 3
FLAG_LONG_WAITS = 1 << 4
FLAG_BLOCK_PAUSES = 1 << 5
FLAG_NAMES = {FLAG_PERIOD_TOO_SHORT: "PERIOD_TOO_SHORT", FLAG_ACQUISITION_SHORT: "ACQUISITION_SHORT",
              FLAG_INCOMPLETE: "INCOMPLETE", FLAG_TAG_ERRORS: "TAG_ERRORS", FLAG_LONG_WAITS: "LONG_WAITS",
              FLAG_BLOCK_PAUSES: "BLOCK_PAUSES"}

_CHUNK = struct.Struct("<2sBBHHII")
assert _CHUNK.size == CHUNK_HEADER_BYTES
_RUN_HEADER = struct.Struct("<BBHIIIIIIIHHIIHHIIIIIIII")
assert _RUN_HEADER.size == RUN_HEADER_PAYLOAD_BYTES


def mandatory_guard_ns(command_spi_hz: int, first_clock_delay_ns: int) -> int:
    """The firmware's mandatory CS-high wait beyond 16 clocks (same integer arithmetic as
    ``v2MandatoryGuardNs``): nominal period >= 1000 ns and >= fcd + 13 clocks + 325 ns."""
    hz = int(command_spi_hz)
    if hz <= 0:
        return 0
    clocks_ns = 16_000_000_000 // hz
    clock_ns = 1_000_000_000 // hz
    need = max(1000, int(first_clock_delay_ns) + 13 * clock_ns + 325)
    return max(0, need - clocks_ns)


def legacy_gap_to_lag_ns(gap_ns: int, command_spi_hz: int, first_clock_delay_ns: int = 25) -> int:
    """Translate a legacy total CS-high gap (capscope/capalt ``gap_ns``) into a v2 added lag:
    the part above the mandatory guard (0 when the legacy gap was at or below it)."""
    return max(0, int(gap_ns) - mandatory_guard_ns(command_spi_hz, first_clock_delay_ns))


def format_v2_command(adc: int, channel: int, park_frames: int, pattern_frames: int, lag_m_ns: int,
                      lag_l_ns: int, first_clock_delay_ns: Optional[int] = None) -> str:
    text = "capv2 %d %d %d %d %d %d" % (adc, channel, park_frames, pattern_frames, lag_m_ns, lag_l_ns)
    if first_clock_delay_ns is not None:
        text += " %d" % first_clock_delay_ns
    return text + "*"


def parse_v2_caps(line: str) -> Dict[str, str]:
    values = parse_key_values(line)
    if "layout" not in values:
        raise FormatError("not a capv2caps line: %r" % line)
    return values


def parse_v2_info(line: str) -> Dict[str, int]:
    values = dict(parse_key_values(line))
    if "lag_l_ns" not in values and "lag_e_ns" in values:          # firmware 1.11.0 name
        values["lag_l_ns"] = values["lag_e_ns"]
    try:
        out = {key: int(values[key]) for key in ("layout", "adc", "channel", "park", "pattern", "lag_m_ns",
                                                  "lag_l_ns", "guard_ns", "fcd_ns", "spi_clock_hz", "frames",
                                                  "chunks", "frames_per_chunk")}
        out["run"] = int(values["run"], 16)
    except (KeyError, ValueError) as exc:
        raise FormatError("not a capv2 line: %r" % line) from exc
    out["max_pause_cycles"] = int(values.get("max_pause_cycles", 0))
    out["long_waits"] = int(values.get("long_waits", 0))
    out["cancelled"] = int(values.get("cancelled", 0))
    # 1.12.0: LPSPI configuration and the independent pattern duration (absent: None).
    out["ccr"] = int(values["ccr"], 16) if "ccr" in values else None
    out["lpspi_src_hz"] = int(values["lpspi_src_hz"]) if "lpspi_src_hz" in values else None
    if "pattern_cycles_lo" in values:
        out["pattern_cycles"] = (int(values.get("pattern_cycles_hi", 0)) << 32) | int(values["pattern_cycles_lo"])
        out["pattern_intervals"] = int(values.get("pattern_intervals", 0))
        out["release_ts"] = int(values["release_ts"]) if "release_ts" in values else None
    else:
        out["pattern_cycles"] = out["pattern_intervals"] = out["release_ts"] = None
    return out


def format_v2_timing_command(adc: int, frames: int = 32) -> str:
    return "capv2timing %d %d*" % (adc, frames)


TIMING_KEYS = ("cpu_hz", "spi_clock_hz", "lpspi_src_hz", "frames", "counter_overhead_cycles", "poll_cycles",
               "cs_to_tdr_min", "cs_to_tdr_med", "cs_to_tdr_max", "launch_min", "launch_med", "launch_max",
               "start_min", "start_med", "start_max")


def parse_v2_timing(line: str) -> Dict[str, object]:
    """The ``capv2timing`` reply: cycle counts of the software frame start and the CCR."""
    values = parse_key_values(line)
    try:
        out: Dict[str, object] = {key: int(values[key]) for key in TIMING_KEYS}
        out["adc"] = int(values["adc"])
        out["ccr"] = "0x%X" % int(values["ccr"], 16)
        out["layout"] = int(values.get("layout", LAYOUT))
    except (KeyError, ValueError) as exc:
        raise FormatError("not a capv2timing line: %r" % line) from exc
    return out


@dataclass
class V2Record:
    """One decoded capv2 record. Frames 0..park_frames-1 are the pre-switch Vmid group; pattern
    frame f (global index park_frames + f) commands the sensor for even f and Vmid for odd f and
    returns the input commanded in pattern frame f - 2."""

    run_id: int
    adc: int
    channel: int
    flags: int
    cpu_hz: int
    spi_clock_hz: int                 # value set on the board (the clock that runs: actual_spi_hz)
    first_clock_delay_ns: int
    guard_ns: int
    lag_m_ns: int
    lag_l_ns: int
    boot_id: int
    park_frames: int
    pattern_frames: int
    words: np.ndarray                 # uint16 per recorded frame
    timestamps: np.ndarray            # uint32 per recorded frame
    timeout_errors: int = 0
    tag_errors: int = 0
    l_min_cycles: int = 0
    l_max_cycles: int = 0
    m_min_cycles: int = 0
    m_max_cycles: int = 0
    max_pause_cycles: int = 0
    block_us: int = BLOCK_US
    long_wait_frames: int = 0
    frames_per_chunk: int = FRAMES_PER_CHUNK
    layout: int = LAYOUT
    sequence_ok: bool = True
    notes: List[str] = field(default_factory=list)

    @property
    def n_frames(self) -> int:
        return int(len(self.words))

    @property
    def complete(self) -> bool:
        return self.n_frames == self.park_frames + self.pattern_frames and not self.flags & FLAG_INCOMPLETE

    @property
    def codes(self) -> np.ndarray:
        return (self.words & 0x0FFF).astype(np.int64)

    @property
    def tags(self) -> np.ndarray:
        return (self.words >> 12).astype(np.int64)

    def flag_names(self) -> List[str]:
        return [name for bit, name in FLAG_NAMES.items() if self.flags & bit]

    def expected_tags(self) -> np.ndarray:
        index = np.arange(self.n_frames)
        f = index - self.park_frames
        sensor = (f >= LEAD_FRAMES) & ((f - LEAD_FRAMES) % 2 == 0)
        return np.where(sensor, self.channel, VMID_CHANNEL)

    def frame_deltas_cycles(self) -> np.ndarray:
        """Cycle counts between consecutive frames (mod 2^32: every period is far below 2^31)."""
        stamps = self.timestamps.astype(np.int64)
        return (np.diff(stamps) & 0xFFFFFFFF).astype(np.int64)

    def times_s(self) -> np.ndarray:
        """Unwrapped CS-fall times (s) from frame 0, wrap-safe over any run length."""
        deltas = self.frame_deltas_cycles()
        return np.concatenate(([0.0], np.cumsum(deltas, dtype=np.int64).astype(np.float64))) / float(self.cpu_hz)


def chunk_length_from_header(header: bytes) -> int:
    if len(header) < CHUNK_HEADER_BYTES:
        raise TruncatedPacketError("capv2 chunk header incomplete")
    magic, layout, kind, total, _seq, _run, _extra = _CHUNK.unpack_from(header, 0)
    if magic != MAGIC:
        raise FormatError("bad capv2 chunk magic %r" % magic)
    if layout != LAYOUT:
        raise FormatError("unsupported capv2 record layout %d" % layout)
    if kind not in (KIND_RUN_HEADER, KIND_FRAMES):
        raise FormatError("unknown capv2 chunk kind %d" % kind)
    minimum = CHUNK_HEADER_BYTES + 2 + (RUN_HEADER_PAYLOAD_BYTES if kind == KIND_RUN_HEADER else 0)
    if total < minimum or total > MAX_CHUNK_BYTES:
        raise FormatError("implausible capv2 chunk length %d" % total)
    if kind == KIND_FRAMES and (total - CHUNK_HEADER_BYTES - 2) % 6:
        raise FormatError("capv2 frame chunk length %d is not whole frames" % total)
    if kind == KIND_RUN_HEADER and total != CHUNK_HEADER_BYTES + RUN_HEADER_PAYLOAD_BYTES + 2:
        raise FormatError("capv2 run header length %d" % total)
    return int(total)


def _check_chunk(chunk: bytes):
    total = chunk_length_from_header(chunk[:CHUNK_HEADER_BYTES])
    if len(chunk) < total:
        raise TruncatedPacketError("capv2 chunk: need %d bytes, have %d" % (total, len(chunk)))
    chunk = chunk[:total]
    expected = struct.unpack_from("<H", chunk, total - 2)[0]
    actual = crc16_ccitt_false(chunk[:-2])
    if expected != actual:
        raise CrcError("capv2 chunk CRC mismatch: 0x%04X vs 0x%04X" % (expected, actual))
    return _CHUNK.unpack_from(chunk, 0), chunk


def decode_record(chunks: List[bytes]) -> V2Record:
    """Assemble one record from its chunks (run header first). Checks every CRC, the run id,
    sequence continuity, frame-index continuity and the total frame count."""
    if not chunks:
        raise TruncatedPacketError("capv2: no chunks")
    (magic, layout, kind, total, seq, run_id, n_frames), head = _check_chunk(chunks[0])
    if kind != KIND_RUN_HEADER or seq != 0:
        raise FormatError("capv2 record does not start with its run header")
    fields = _RUN_HEADER.unpack_from(head, CHUNK_HEADER_BYTES)
    (adc, channel, flags, cpu_hz, spi_hz, fcd, guard, lag_m, lag_l, boot_id, park, fpc, pattern,
     total_frames, n_chunks, timeouts, tag_errors, e_min, e_max, m_min, m_max, max_pause, block_us,
     long_waits) = fields
    if total_frames != n_frames:
        raise FormatError("capv2 run header frame counts disagree")
    if len(chunks) - 1 != n_chunks:
        raise TruncatedPacketError("capv2: %d frame chunks expected, %d received" % (n_chunks, len(chunks) - 1))
    words, stamps = [], []
    expected_first = 0
    for number, raw in enumerate(chunks[1:], start=1):
        (_m, _l, kind, total, seq, rid, first), chunk = _check_chunk(raw)
        if kind != KIND_FRAMES:
            raise FormatError("capv2: chunk %d is not a frame chunk" % number)
        if rid != run_id:
            raise FormatError("capv2: chunk %d belongs to another run" % number)
        if seq != number or first != expected_first:
            raise FormatError("capv2: sequence break at chunk %d (seq %d, first frame %d, expected %d)"
                              % (number, seq, first, expected_first))
        count = (total - CHUNK_HEADER_BYTES - 2) // 6
        words.append(np.frombuffer(chunk, "<u2", count, CHUNK_HEADER_BYTES).astype(np.uint16))
        stamps.append(np.frombuffer(chunk, "<u4", count, CHUNK_HEADER_BYTES + 2 * count).astype(np.uint32))
        expected_first += count
    if expected_first != n_frames:
        raise FormatError("capv2: %d frames in chunks, header says %d" % (expected_first, n_frames))
    words_a = np.concatenate(words) if words else np.zeros(0, np.uint16)
    stamps_a = np.concatenate(stamps) if stamps else np.zeros(0, np.uint32)
    return V2Record(run_id, adc, channel, flags, cpu_hz, spi_hz, fcd, guard, lag_m, lag_l, boot_id, park,
                    pattern, words_a, stamps_a, timeouts, tag_errors, e_min, e_max, m_min, m_max, max_pause,
                    block_us, long_waits, fpc)


def encode_record(record: V2Record) -> List[bytes]:
    """Chunks of a record exactly as the firmware sends them (simulator, replay and tests)."""
    n_frames = record.n_frames
    fpc = record.frames_per_chunk or FRAMES_PER_CHUNK
    n_chunks = (n_frames + fpc - 1) // fpc
    payload = _RUN_HEADER.pack(
        record.adc, record.channel, record.flags, record.cpu_hz, record.spi_clock_hz,
        record.first_clock_delay_ns, record.guard_ns, record.lag_m_ns, record.lag_l_ns,
        record.boot_id, record.park_frames, fpc, record.pattern_frames, n_frames, n_chunks,
        record.timeout_errors, record.tag_errors, record.l_min_cycles, record.l_max_cycles,
        record.m_min_cycles, record.m_max_cycles, record.max_pause_cycles, record.block_us,
        record.long_wait_frames)
    total = CHUNK_HEADER_BYTES + RUN_HEADER_PAYLOAD_BYTES + 2
    body = _CHUNK.pack(MAGIC, LAYOUT, KIND_RUN_HEADER, total, 0, record.run_id, n_frames) + payload
    chunks = [body + struct.pack("<H", crc16_ccitt_false(body))]
    for index in range(n_chunks):
        first = index * fpc
        words = np.asarray(record.words[first:first + fpc], "<u2")
        stamps = np.asarray(record.timestamps[first:first + fpc], "<u4")
        total = CHUNK_HEADER_BYTES + 6 * len(words) + 2
        body = (_CHUNK.pack(MAGIC, LAYOUT, KIND_FRAMES, total, index + 1, record.run_id, first)
                + words.tobytes() + stamps.tobytes())
        chunks.append(body + struct.pack("<H", crc16_ccitt_false(body)))
    return chunks
