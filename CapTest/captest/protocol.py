"""Wire protocol of the TestBoard_7953_CapTest firmware (GUI- and serial-free).

Binary burst packet layout is documented in
docs/architecture/firmware/TESTBOARD_7953_CAPTEST.md (little-endian).
"""

from __future__ import annotations

import binascii
import struct
from dataclasses import dataclass, field
from typing import Dict, Optional

import numpy as np

PROTOCOL_VERSION = 1
MAGIC = b"CB"
HEADER_BYTES = 56
MAX_VMID_WORDS = 16
MAX_SAMPLES = 2048
LEAD_FRAMES = 2
VMID_CHANNEL = 15
FIRMWARE_NAME = "TestBoard_7953_CapTest"

FLAG_PERIOD_TOO_SHORT = 1 << 0
FLAG_ACQUISITION_SHORT = 1 << 1
FLAG_INCOMPLETE = 1 << 2
FLAG_TAG_ERRORS = 1 << 3
FLAG_CONTINUE_MODE = 1 << 4
FLAG_ALTERNATE = 1 << 5
FLAG_OFFSTATE = 1 << 6             # capoff (firmware 1.5.0): prepare / disconnected wait / probe
MAX_RUN_FRAMES = 8
MAX_OFF_WAIT_US = 60_000_000       # longest disconnected wait of one capoff (firmware limit)
OFFSTATE_MIN_FIRMWARE = (1, 5, 0)
OFFSTATE_PREP_MIN_FIRMWARE = (1, 6, 0)
FLAG_SCOPE = 1 << 7                # capscope: burst and settled tail in one packet
SCOPE_MIN_FIRMWARE = (1, 10, 0)    # 1.10.0: warmup frames and lags up to 1 ms (1.9.0: settling run)
MAX_SETTLE_US = MAX_OFF_WAIT_US
SCOPE_BATCH_US = 5000             # settling batch; the last one is the pre-roll right before the group
SCOPE_MODES = (0, 1, 2)            # 0 Vmid only, 1 channel held, 2 channel with Vmid between
SCOPE_MAX_GAP_NS = 1_000_000       # capscope lag limit (1.10.0)
SCOPE_LONG_LAG_NS = 100_000        # above this capscope runs in long-lag mode (interrupts during the lag)
MIN_WARMUP_FRAMES = 4              # capscope minimum Vmid park frames (also the pre-1.10.0 behaviour)
MAX_WARMUP_FRAMES = 2000

# Teensy 4.x LPSPI clock (both boards): the Teensy SPI library sets the LPSPI clock to
# 720 MHz / 3 = 240 MHz and uses only the SCK divider, capped at 257 (SPI.h), so the clock that
# runs is 240 MHz / d with d = ceil(240 MHz / requested), at most 257: never below 933.85 kHz.
LPSPI_CLOCK_HZ = 240_000_000
LPSPI_MAX_DIVIDER = 257


def spi_divider(requested_hz: float) -> int:
    """The Teensy SPI library's SCK divider for a requested clock (SPI.h, beginTransaction)."""
    requested = int(requested_hz)
    if requested <= 0:
        return LPSPI_MAX_DIVIDER
    d = LPSPI_CLOCK_HZ // requested
    if d and LPSPI_CLOCK_HZ / d > requested:
        d += 1
    return int(min(max(d, 1), LPSPI_MAX_DIVIDER))


def actual_spi_hz(requested_hz: float) -> float:
    """The SPI clock the board actually runs for a requested value."""
    return LPSPI_CLOCK_HZ / spi_divider(requested_hz)


def mux_select_delay_s(first_clock_delay_ns: float, spi_hz: float) -> float:
    """ADS7953 MUX-open window: the MUX opens at every CS fall and closes on the commanded input
    at the 2nd falling SCLK edge, first_clock_delay + 1.5 SCLK periods later (50 % duty) at the
    clock the board actually runs. A connected time measured CS fall to CS fall is this much
    longer than the real one; the following off time is this much shorter."""
    return float(first_clock_delay_ns) * 1e-9 + 1.5 / actual_spi_hz(spi_hz)


def spi_command_hz(requested_hz: float) -> int:
    """The integer to send so that the firmware's nominal period matches the real clock: the
    smallest value that still selects the same divider (ceil(240 MHz / d))."""
    d = spi_divider(requested_hz)
    return int(-(-LPSPI_CLOCK_HZ // d))

_HEADER = struct.Struct("<2sBBBBHHBBIIIIIIIIIIHH")
assert _HEADER.size == HEADER_BYTES


class ProtocolError(Exception):
    """Base class for malformed device replies."""


class TruncatedPacketError(ProtocolError):
    pass


class CrcError(ProtocolError):
    pass


class FormatError(ProtocolError):
    pass


class NotOkError(ProtocolError):
    """The device answered #NOT_OK."""


def crc16_ccitt_false(data: bytes, crc: int = 0xFFFF) -> int:
    """CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, no xorout.

    ``binascii.crc_hqx`` is exactly this CRC in C (about 100x faster than a Python loop,
    which matters for a capture that delivers thousands of chunks per second)."""
    return binascii.crc_hqx(bytes(data), crc)


def crc16_ccitt_false_reference(data: bytes, crc: int = 0xFFFF) -> int:
    """Bit-by-bit reference implementation (kept to test the fast one against)."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


@dataclass
class BurstData:
    """One decoded burst. Frame index j: 0 = command frame k, 1 = frame k+1
    (the mux switches during it), j >= 2 return samples (sample i = frame 2+i)."""

    adc: int
    channel: int
    n_samples: int
    words: np.ndarray          # uint16, one response word per recorded frame
    timestamps: np.ndarray     # uint32 cycle counter at each frame start
    vmid_words: np.ndarray     # uint16, last park results (chronological)
    cpu_hz: int
    spi_clock_hz: int
    gap_ns: int
    first_clock_delay_ns: int
    boot_id: int
    park_us: int
    park_frames: int
    period_min_cycles: int
    period_sum_cycles: int
    period_max_cycles: int
    timeout_errors: int = 0
    tag_errors: int = 0
    flags: int = 0
    version: int = PROTOCOL_VERSION

    @property
    def n_frames(self) -> int:
        return int(len(self.words))

    @property
    def codes(self) -> np.ndarray:
        return (self.words & 0x0FFF).astype(np.int64)

    @property
    def tags(self) -> np.ndarray:
        return (self.words >> 12).astype(np.int64)

    def period_ns(self) -> Dict[str, float]:
        """min/mean/max frame period in ns from the firmware's cycle statistics."""
        frames = max(self.n_frames - 1, 1)
        to_ns = 1e9 / self.cpu_hz
        return {
            "min": self.period_min_cycles * to_ns,
            "mean": self.period_sum_cycles / frames * to_ns,
            "max": self.period_max_cycles * to_ns,
        }


def encode_burst_packet(burst: BurstData) -> bytes:
    n_frames = len(burst.words)
    n_vmid = len(burst.vmid_words)
    header = _HEADER.pack(
        MAGIC, burst.version, HEADER_BYTES, burst.adc, burst.channel,
        burst.n_samples, n_frames, n_vmid, burst.flags, burst.cpu_hz,
        burst.spi_clock_hz, burst.gap_ns, burst.first_clock_delay_ns,
        burst.boot_id, burst.park_us, burst.park_frames,
        burst.period_min_cycles, burst.period_sum_cycles, burst.period_max_cycles,
        burst.timeout_errors, burst.tag_errors)
    body = (np.asarray(burst.vmid_words, "<u2").tobytes()
            + np.asarray(burst.words, "<u2").tobytes()
            + np.asarray(burst.timestamps, "<u4").tobytes())
    payload = header + body
    return payload + struct.pack("<H", crc16_ccitt_false(payload))


def packet_length_from_header(header: bytes) -> int:
    """Total packet length (incl. CRC) given the first HEADER_BYTES bytes."""
    if len(header) < HEADER_BYTES:
        raise TruncatedPacketError("header incomplete")
    if header[:2] != MAGIC:
        raise FormatError("bad magic %r" % header[:2])
    n_frames = struct.unpack_from("<H", header, 8)[0]
    n_vmid = header[10]
    if n_frames > MAX_SAMPLES + LEAD_FRAMES or n_vmid > MAX_VMID_WORDS:
        raise FormatError("implausible lengths n_frames=%d n_vmid=%d" % (n_frames, n_vmid))
    return HEADER_BYTES + 2 * n_vmid + 6 * n_frames + 2


def decode_burst_packet(packet: bytes) -> BurstData:
    if len(packet) < HEADER_BYTES + 2:
        raise TruncatedPacketError("packet shorter than a header")
    total = packet_length_from_header(packet[:HEADER_BYTES])
    if len(packet) < total:
        raise TruncatedPacketError("need %d bytes, have %d" % (total, len(packet)))
    packet = packet[:total]
    expected = struct.unpack_from("<H", packet, total - 2)[0]
    actual = crc16_ccitt_false(packet[:-2])
    if expected != actual:
        raise CrcError("CRC mismatch: packet 0x%04X, computed 0x%04X" % (expected, actual))
    (_, version, header_len, adc, channel, n_samples, n_frames, n_vmid, flags,
     cpu_hz, spi_clock_hz, gap_ns, fcd_ns, boot_id, park_us, park_frames,
     p_min, p_sum, p_max, timeouts, tag_errors) = _HEADER.unpack_from(packet, 0)
    if version != PROTOCOL_VERSION:
        raise FormatError("unsupported protocol version %d" % version)
    if header_len != HEADER_BYTES:
        raise FormatError("unexpected header length %d" % header_len)
    offset = HEADER_BYTES
    vmid = np.frombuffer(packet, "<u2", n_vmid, offset).astype(np.uint16)
    offset += 2 * n_vmid
    words = np.frombuffer(packet, "<u2", n_frames, offset).astype(np.uint16)
    offset += 2 * n_frames
    stamps = np.frombuffer(packet, "<u4", n_frames, offset).astype(np.uint32)
    return BurstData(
        adc=adc, channel=channel, n_samples=n_samples, words=words,
        timestamps=stamps, vmid_words=vmid, cpu_hz=cpu_hz,
        spi_clock_hz=spi_clock_hz, gap_ns=gap_ns, first_clock_delay_ns=fcd_ns,
        boot_id=boot_id, park_us=park_us, park_frames=park_frames,
        period_min_cycles=p_min, period_sum_cycles=p_sum, period_max_cycles=p_max,
        timeout_errors=timeouts, tag_errors=tag_errors, flags=flags, version=version)


# ---------------------------------------------------------------- text lines

@dataclass
class DeviceStatus:
    firmware: str
    version: str = ""
    protocol: int = 0
    git: str = ""
    build: str = ""
    boot_id: int = 0
    uptime_ms: int = 0
    cpu_hz: int = 0
    spi_clock_hz: int = 0
    max_samples: int = 0
    extra: Dict[str, str] = field(default_factory=dict)


def parse_key_values(line: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for token in line.split():
        if "=" in token:
            key, value = token.split("=", 1)
            result[key] = value
    return result


def parse_status_line(line: str) -> DeviceStatus:
    """Parse '# capstatus firmware=... boot_id=0x...' into a DeviceStatus."""
    values = parse_key_values(line)
    if "firmware" not in values:
        raise FormatError("not a capstatus line: %r" % line)

    def number(key: str) -> int:
        text = values.get(key, "0")
        return int(text, 16) if text.lower().startswith("0x") else int(text)

    known = {"firmware", "version", "protocol", "git", "build", "boot_id",
             "uptime_ms", "cpu_hz", "spi_clock_hz", "max_samples"}
    return DeviceStatus(
        firmware=values["firmware"], version=values.get("version", ""),
        protocol=number("protocol"), git=values.get("git", ""),
        build=values.get("build", ""), boot_id=number("boot_id"),
        uptime_ms=number("uptime_ms"), cpu_hz=number("cpu_hz"),
        spi_clock_hz=number("spi_clock_hz"), max_samples=number("max_samples"),
        extra={k: v for k, v in values.items() if k not in known})


def format_burst_command(adc: int, channel: int, samples, park_us: int, gap_ns: int,
                         first_clock_delay_ns: Optional[int] = None,
                         hold_mode: Optional[int] = None) -> str:
    """hold_mode (firmware 1.1.0): 1 sends "continue" after the connection, 0 re-commands
    the channel every frame. It is positional, so it needs first_clock_delay_ns."""
    if hold_mode is not None and first_clock_delay_ns is None:
        raise ValueError("hold_mode needs first_clock_delay_ns")
    text = "capburst %d %d %s %d %d" % (adc, channel, samples, park_us, gap_ns)
    if first_clock_delay_ns is not None:
        text += " %d" % first_clock_delay_ns
    if hold_mode is not None:
        text += " %d" % hold_mode
    return text + "*"


def format_alternate_command(adc: int, channel: int, frames: int, park_us: int, gap_ns: int,
                             sensor_run: int, vmid_run: int,
                             first_clock_delay_ns: Optional[int] = None,
                             gap_long_ns: Optional[int] = None) -> str:
    """capalt (firmware 1.2.0): after the park, repeat sensor_run commands of the channel
    and vmid_run commands of Vmid, like production with Vmid between channels.
    gap_long_ns (firmware 1.3.0) stretches the connected frames of every second cycle, so
    one burst holds two connected times. It is positional, so it needs first_clock_delay_ns."""
    if gap_long_ns is not None and first_clock_delay_ns is None:
        raise ValueError("gap_long_ns needs first_clock_delay_ns")
    text = "capalt %d %d %d %d %d %d %d" % (adc, channel, frames, park_us, gap_ns, sensor_run, vmid_run)
    if first_clock_delay_ns is not None:
        text += " %d" % first_clock_delay_ns
    if gap_long_ns is not None:
        text += " %d" % gap_long_ns
    return text + "*"


def alternate_pattern(burst: "BurstData") -> Optional[tuple]:
    """(sensor_run, vmid_run) of a capalt burst, read from the returned channel tags
    (the packet does not carry the pattern). None when the tags show no alternation."""
    tags = burst.tags[LEAD_FRAMES:LEAD_FRAMES + burst.n_samples]
    if len(tags) < 4 or tags[0] != burst.channel:
        return None
    runs = []
    value, length = tags[0], 0
    for tag in tags:
        if tag == value:
            length += 1
        else:
            runs.append((int(value), length))
            value, length = tag, 1
        if len(runs) == 2:
            break
    if len(runs) < 2 or runs[1][0] != VMID_CHANNEL:
        return None
    return runs[0][1], runs[1][1]


def alternate_commands_sensor(n_samples: int, sensor_run: int, vmid_run: int) -> np.ndarray:
    """True for each command frame of a capalt burst that selects the sensor. The returned
    word of frame j >= LEAD_FRAMES is the sample of command j - LEAD_FRAMES."""
    frame = np.arange(n_samples)
    return frame % (sensor_run + vmid_run) < sensor_run


def timestamps_to_seconds(timestamps: np.ndarray, cpu_hz: float, origin_index: int = 0) -> np.ndarray:
    """Unwrap uint32 cycle counts into seconds relative to timestamps[origin_index]."""
    deltas = (timestamps.astype(np.int64) - int(timestamps[origin_index])) & 0xFFFFFFFF
    # A burst is far shorter than half the 32-bit range; values above it are
    # frames before the origin.
    deltas = np.where(deltas >= 1 << 31, deltas - (1 << 32), deltas)
    return deltas.astype(np.float64) / float(cpu_hz)


# ------------------------------------------------------------ off-state (capoff, 1.5.0)

def format_offstate_command(adc: int, channel: int, prep_frames: int, wait_us: int,
                            probe_frames: int, park_us: int, gap_ns: int, sensor_run: int,
                            vmid_run: int, first_clock_delay_ns: Optional[int] = None,
                            prep_hold_us: int = 0) -> str:
    """capoff: park, `prep_frames` capalt-style commands that charge the sensor near V_D,
    release, a disconnected wait of `wait_us` (no reads, no recharge of that sensor), then
    `probe_frames` capalt-style commands with the same timing. Both frame counts are whole
    multiples of sensor_run + vmid_run. One packet comes back (prep frames, then probe frames)."""
    text = "capoff %d %d %d %d %d %d %d %d %d" % (
        adc, channel, prep_frames, wait_us, probe_frames, park_us, gap_ns, sensor_run, vmid_run)
    if first_clock_delay_ns is not None or prep_hold_us:
        text += " %d" % (25 if first_clock_delay_ns is None else first_clock_delay_ns)
    if prep_hold_us:
        text += " %d" % prep_hold_us
    return text + "*"


@dataclass
class OffStateBurst:
    """One decoded capoff reply: the combined packet plus the firmware's off-state line.

    Frames 0 .. prep_frames+1 are the preparation phase, the rest the probe phase; inside a
    phase frame j >= 2 returns the sample of command j - 2 (as in any burst). ``gap_cycles`` is
    the firmware's 64-bit cycle count from the last preparation frame to the first probe
    frame (it spans every wrap of the 32-bit counter), so the off time is unambiguous."""

    burst: BurstData
    prep_frames: int            # commands of the preparation phase
    probe_frames: int
    sensor_run: int
    vmid_run: int
    wait_requested_us: int
    gap_cycles: int
    park_frames_probe: int = 0
    prep_hold_cycles: int = 0

    @property
    def prep_offset(self) -> int:
        return 0

    @property
    def probe_offset(self) -> int:
        return self.prep_frames + LEAD_FRAMES

    @property
    def cycle(self) -> int:
        return self.sensor_run + self.vmid_run

    def valid_layout(self) -> bool:
        length = self.cycle
        total = self.prep_frames + self.probe_frames + 2 * LEAD_FRAMES
        return (length > 0 and self.prep_frames % length == 0 and self.probe_frames % length == 0
                and self.prep_frames >= length and self.probe_frames >= length
                and self.burst.n_frames == total)


def parse_offstate_info(line: str) -> Dict[str, int]:
    """'# capoff prep=.. probe=.. ... gap_hi=.. gap_lo=..' -> integers (gap_cycles combined)."""
    values = parse_key_values(line)
    try:
        out = {key: int(values[key]) for key in
               ("prep", "probe", "sensor_run", "vmid_run", "wait_us", "gap_hi", "gap_lo")}
    except (KeyError, ValueError) as exc:
        raise FormatError("not a capoff line: %r" % line) from exc
    out["gap_cycles"] = (out["gap_hi"] << 32) | out["gap_lo"]
    out["probe_park_frames"] = int(values.get("probe_park", 0))
    out["prep_hold_cycles"] = (int(values.get("prep_hold_hi", 0)) << 32) | int(values.get("prep_hold_lo", 0))
    return out


def offstate_burst_from(packet: bytes, info_line: str) -> OffStateBurst:
    info = parse_offstate_info(info_line)
    burst = decode_burst_packet(packet)
    result = OffStateBurst(burst, info["prep"], info["probe"], info["sensor_run"],
                           info["vmid_run"], info["wait_us"], info["gap_cycles"],
                           info["probe_park_frames"], info["prep_hold_cycles"])
    if not result.valid_layout():
        raise FormatError("capoff packet layout does not match its info line")
    return result


# ------------------------------------------------------- scope test (capscope, 1.9.0 / 1.10.0)

def format_scope_command(adc: int, mode: int, channel: int, commands: int, park_us: int,
                         gap_ns: int, settle_us: int, tail_frames: int,
                         first_clock_delay_ns: Optional[int] = None,
                         warmup_frames: Optional[int] = None) -> str:
    """capscope: park on Vmid (at least `warmup_frames` frames and `park_us`, 1.10.0), then one
    continuous command pattern (mode 0 Vmid only with channel 15, 1 the channel every frame,
    2 channel and Vmid alternating). The first `commands` + 2 frames are returned (the burst),
    the pattern runs on unrecorded for `settle_us`, and the next `tail_frames` frames are
    returned (the settled baseline group). The warmup token needs the first-clock delay before it."""
    text = "capscope %d %d %d %d %d %d %d %d" % (
        adc, mode, channel, commands, park_us, gap_ns, settle_us, tail_frames)
    if first_clock_delay_ns is not None or warmup_frames is not None:
        text += " %d" % (25 if first_clock_delay_ns is None else first_clock_delay_ns)
    if warmup_frames is not None:
        text += " %d" % warmup_frames
    return text + "*"


@dataclass
class ScopeBurst:
    """One decoded capscope reply. Frames 0 .. commands+1 are the burst (frame j >= 2 returns
    the sample of command j - 2), the remaining ``tail_frames`` frames the tail: the same
    pattern after ``settle_cycles`` (the firmware's 64-bit count from the last burst frame to
    the first tail frame). ``legacy_hold`` marks a 1.8.0 reply, whose tail followed a hold with
    no frames instead of a settling run."""

    burst: BurstData
    mode: int
    commands: int
    tail_frames: int
    settle_requested_us: int
    settle_cycles: int
    settle_frames: int = 0
    tail_first: int = 0
    legacy_hold: bool = False
    preroll_frames: int = 0          # uninterrupted frames right before the group (same masked block)
    preroll_cycles: int = 0
    pause_max_cycles: int = 0        # longest pause between settling batches
    warmup_frames: int = 0           # requested minimum park frames (0: not reported, before 1.10.0)
    long_lag: bool = False           # lag above 100 us: interrupts enabled during each lag wait

    @property
    def tail_offset(self) -> int:
        return self.commands + LEAD_FRAMES

    @property
    def settle_s(self) -> float:
        return self.settle_cycles / float(self.burst.cpu_hz)

    def valid_layout(self) -> bool:
        return (self.mode in SCOPE_MODES and self.tail_frames >= 1
                and self.burst.n_frames == self.commands + LEAD_FRAMES + self.tail_frames
                and self.burst.n_samples == self.commands
                and bool(self.burst.flags & FLAG_SCOPE))


def parse_scope_info(line: str) -> Dict[str, int]:
    """'# capscope mode=.. commands=.. tail=.. settle_us=.. settle_hi=.. settle_lo=..
    settle_frames=.. tail_first=..' -> integers. The 1.8.0 line (hold_us/hold_hi/hold_lo) is
    read too and marked legacy_hold."""
    values = parse_key_values(line)
    legacy = "settle_us" not in values and "hold_us" in values
    prefix = "hold" if legacy else "settle"
    try:
        out = {key: int(values[key]) for key in ("mode", "commands", "tail")}
        out["settle_us"] = int(values[prefix + "_us"])
        out["settle_cycles"] = (int(values[prefix + "_hi"]) << 32) | int(values[prefix + "_lo"])
    except (KeyError, ValueError) as exc:
        raise FormatError("not a capscope line: %r" % line) from exc
    out["settle_frames"] = int(values.get("settle_frames", 0))
    out["tail_first"] = int(values.get("tail_first", 0))
    for name in ("preroll_frames", "preroll_cycles", "pause_max_cycles", "park_frames", "long_lag"):
        out[name] = int(values.get(name, 0))
    out["warmup"] = int(values.get("warmup", 0))
    out["legacy_hold"] = int(legacy)
    out["cancelled"] = int(values.get("cancelled", 0))
    return out


def scope_burst_from(packet: bytes, info_line: str) -> ScopeBurst:
    info = parse_scope_info(info_line)
    burst = decode_burst_packet(packet)
    result = ScopeBurst(burst, info["mode"], info["commands"], info["tail"], info["settle_us"],
                        info["settle_cycles"], info["settle_frames"], info["tail_first"],
                        bool(info["legacy_hold"]), info["preroll_frames"], info["preroll_cycles"],
                        info["pause_max_cycles"], info["warmup"], bool(info["long_lag"]))
    if not result.valid_layout():
        raise FormatError("capscope packet layout does not match its info line")
    return result
