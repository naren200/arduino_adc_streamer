"""Command/response client for the capacitance-test firmware."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from . import protocol
from .link import Link, LinkError


class CommandCancelled(protocol.ProtocolError):
    """A long firmware wait (capoff, capscope) was cancelled by the host (converters parked)."""


class OffStateCancelled(CommandCancelled):
    """A capoff wait was cancelled by the host (the converters were parked)."""


class ScopeCancelled(CommandCancelled):
    """A capscope settling run was cancelled by the host (the converters were parked)."""


class V2Cancelled(CommandCancelled):
    """A capv2 transient was cancelled by the host (the converters were parked, no record)."""


@dataclass
class FirmwareInfo:
    kind: str                       # "captest" | "production" | "diagnostic" | "unknown"
    status: Optional[protocol.DeviceStatus] = None
    detail: str = ""
    board_id: str = ""              # registry board the attached firmware belongs to ("" = unknown)
    mcu: str = ""                   # answer of mcu* (without the '# ')

    @property
    def label(self) -> str:
        if self.kind == "captest" and self.status:
            return "capacitance-test firmware %s (git %s, boot 0x%X)" % (
                self.status.version, self.status.git, self.status.boot_id)
        if self.kind == "production":
            return "production firmware is running (no capacitance-test commands)"
        if self.kind == "diagnostic":
            return "PCB-diagnostic firmware is running (no capacitance-test commands)"
        return "no recognised firmware reply (%s)" % (self.detail or "no answer")


class CapTestClient:
    def __init__(self, link: Link, command_timeout: float = 2.0, burst_timeout: float = 5.0):
        self.link = link
        self.command_timeout = command_timeout
        self.burst_timeout = burst_timeout
        self._pending = bytearray()      # bytes read ahead while telling chunks from text lines
        self._streaming = False

    # ------------------------------------------------------------------ basic
    def command(self, text: str, timeout: Optional[float] = None) -> Tuple[bool, List[str]]:
        """Send one '*'-terminated command; return (ok, comment lines).

        Raises ProtocolError when no #OK / #NOT_OK arrives in time."""
        if not text.endswith("*"):
            text += "*"
        self.link.write(text.encode("ascii"))
        return self._read_reply(timeout or self.command_timeout)

    def _read_reply(self, timeout: float) -> Tuple[bool, List[str]]:
        comments: List[str] = []
        while True:
            raw = self.link.readline(timeout)
            if raw is None:
                raise protocol.ProtocolError("no reply within %.1f s" % timeout)
            line = raw.decode("ascii", "replace").strip()
            if line.startswith("#OK"):
                return True, comments
            if line.startswith("#NOT_OK"):
                return False, comments
            if line.startswith("#"):
                comments.append(line)

    # ----------------------------------------------------------------- queries
    def identify(self) -> FirmwareInfo:
        """Tell a capacitance-test firmware from a production / diagnostic firmware and
        say which registry board it belongs to (FirmwareInfo.board_id)."""
        from .boards import get_registry

        registry = get_registry()
        try:
            self.link.reset_input()
            ok, comments = self.command("capstatus*", timeout=1.0)
        except (protocol.ProtocolError, LinkError) as exc:
            return FirmwareInfo("unknown", detail=str(exc))
        if ok:
            for line in comments:
                # Only the capstatus reply: the boot banner '# firmware=...' can still be waiting
                # in the reply stream right after a reboot (e.g. just after flashing).
                if line.startswith("# capstatus ") and "firmware=" in line:
                    try:
                        status = protocol.parse_status_line(line)
                    except protocol.ProtocolError:
                        continue
                    entry, kind = registry.match_firmware(firmware=status.firmware)
                    if entry is not None:
                        return FirmwareInfo("captest", status, board_id=entry.id,
                                            mcu=status.firmware)
        # capstatus unknown: the production firmware answers #NOT_OK; ask who it is.
        mcu = ""
        try:
            ok, comments = self.command("mcu*", timeout=1.0)
            if ok:
                for line in comments:
                    if line.startswith("# "):
                        mcu = line[2:].strip()
                        break
        except (protocol.ProtocolError, LinkError) as exc:
            return FirmwareInfo("unknown", detail=str(exc))
        entry, kind = registry.match_firmware(mcu=mcu)
        if entry is not None and kind in ("production", "diagnostic"):
            return FirmwareInfo(kind, detail=mcu, board_id=entry.id, mcu=mcu)
        try:
            ok, comments = self.command("status*", timeout=1.0)
        except (protocol.ProtocolError, LinkError) as exc:
            return FirmwareInfo("unknown", detail=str(exc), mcu=mcu)
        if ok and any("Current mode" in line for line in comments):
            return FirmwareInfo("production", detail="status reply: " + "; ".join(comments[:2]),
                                board_id="TestBoard_7953", mcu=mcu)
        return FirmwareInfo("unknown", detail="unexpected status reply" + (
            " (mcu %s)" % mcu if mcu else ""), mcu=mcu)

    def status(self) -> protocol.DeviceStatus:
        ok, comments = self.command("capstatus*")
        if not ok:
            raise protocol.NotOkError("capstatus rejected")
        for line in comments:
            if line.startswith("# capstatus ") and "firmware=" in line:
                return protocol.parse_status_line(line)
        raise protocol.FormatError("capstatus reply has no status line")

    def vmid(self, adc: int, count: int = 16) -> dict:
        ok, comments = self.command("capvmid %d %d*" % (adc, count))
        if not ok:
            raise protocol.NotOkError("capvmid rejected")
        for line in comments:
            if line.startswith("# capvmid"):
                values = protocol.parse_key_values(line)
                return {"adc": int(values["adc"]), "n": int(values["n"]),
                        "mean_code": float(values["mean_code"]),
                        "min": int(values["min"]), "max": int(values["max"]),
                        "tag_errors": int(values["tag_errors"])}
        raise protocol.FormatError("capvmid reply has no data line")

    def abort(self) -> bool:
        ok, _ = self.command("capabort*")
        return ok

    def set_spi_clock(self, hz: int) -> bool:
        ok, _ = self.command("spiclock %d*" % hz)
        return ok

    # ------------------------------------------------------------------- burst
    def burst_packet(self, text: str, header_bytes: int, length_from_header) -> bytes:
        """Send a burst command and return the raw packet that follows the ack.

        An incomplete burst is acknowledged #NOT_OK but still sends its packet; a
        rejected command sends none (NotOkError)."""
        self.link.write(text.encode("ascii"))
        ok, _ = self._read_reply(self.burst_timeout)
        # The packet follows the ack immediately, so a rejection need not wait long.
        header = self.link.read(header_bytes, self.burst_timeout if ok else 0.5)
        if len(header) < header_bytes:
            if not ok:
                raise protocol.NotOkError("capburst rejected: %s" % text.rstrip("*"))
            raise protocol.TruncatedPacketError("burst header incomplete (%d bytes)" % len(header))
        total = length_from_header(header)
        rest = self.link.read(total - header_bytes, self.burst_timeout)
        return header + rest

    def burst(self, adc: int, channel: int, samples, park_us: int, gap_ns: int,
              first_clock_delay_ns: Optional[int] = None) -> protocol.BurstData:
        """TestBoard_7953 burst (the ADC124 driver builds its own command)."""
        text = protocol.format_burst_command(adc, channel, samples, park_us, gap_ns,
                                             first_clock_delay_ns)
        packet = self.burst_packet(text, protocol.HEADER_BYTES, protocol.packet_length_from_header)
        return protocol.decode_burst_packet(packet)

    # ------------------------------------------------------------ off-state (capoff)
    def offstate_burst(self, adc: int, channel: int, prep_frames: int, wait_us: int,
                       probe_frames: int, park_us: int, gap_ns: int, sensor_run: int,
                       vmid_run: int, first_clock_delay_ns: Optional[int] = None,
                       should_cancel=None, poll_s: float = 0.25, prep_hold_us: int = 0):
        """Run one prepare / disconnected wait / probe and return (OffStateBurst, packet).

        The reply only comes after the wait, so the read polls in short steps; when
        ``should_cancel()`` turns true a ``capabort`` is sent once (the firmware parks the
        converters and answers #NOT_OK without a packet) and OffStateCancelled is raised
        after the line has been drained. An incomplete burst still returns its partial packet."""
        text = protocol.format_offstate_command(adc, channel, prep_frames, wait_us, probe_frames,
                                                park_us, gap_ns, sensor_run, vmid_run,
                                                first_clock_delay_ns, prep_hold_us=prep_hold_us)
        ok, comments = self._await_long_reply(text, (wait_us + prep_hold_us) * 1e-6, should_cancel,
                                              poll_s, "capoff", OffStateCancelled,
                                              "off-state measurement cancelled")
        header = self.link.read(protocol.HEADER_BYTES, self.burst_timeout if ok else 0.5)
        if len(header) < protocol.HEADER_BYTES:
            if not ok:
                raise protocol.NotOkError("capoff rejected: %s" % text.rstrip("*"))
            raise protocol.TruncatedPacketError("capoff header incomplete (%d bytes)" % len(header))
        total = protocol.packet_length_from_header(header)
        packet = header + self.link.read(total - protocol.HEADER_BYTES, self.burst_timeout)
        info = next((c for c in comments if c.startswith("# capoff")), "")
        if not info:
            raise protocol.FormatError("capoff reply has no info line")
        return protocol.offstate_burst_from(packet, info), packet, info

    def _await_long_reply(self, text: str, wait_s: float, should_cancel, poll_s: float,
                          name: str, cancelled_error, cancelled_text: str) -> Tuple[bool, List[str]]:
        """Send a command whose acknowledgement only comes after a firmware wait of about
        ``wait_s`` and read it in short steps. When ``should_cancel()`` turns true a
        ``capabort`` is sent once (the firmware ends the wait, parks the converters and answers
        #NOT_OK without a packet) and ``cancelled_error`` is raised after the abort's own
        acknowledgement has been drained. Returns (ok, comment lines)."""
        self.link.write(text.encode("ascii"))
        deadline = time.monotonic() + wait_s + self.burst_timeout
        comments: List[str] = []
        cancelled = False
        ok = None
        while ok is None:
            raw = self.link.readline(poll_s)
            if raw is None:
                if should_cancel is not None and not cancelled and should_cancel():
                    self.link.write(b"capabort*")
                    cancelled = True
                if time.monotonic() > deadline:
                    # End an outstanding wait before any later command is sent.
                    # A timeout is terminal for this batch, not a condition to retry
                    # against possibly delayed acknowledgements.
                    try:
                        self.link.write(b"capabort*")
                        self._drain_acks(2, timeout=0.25)
                        self.link.reset_input()
                    except LinkError:
                        pass  # retain the original timeout as the failure reason
                    raise protocol.ProtocolError("no reply to %s within %.1f s" % (name, wait_s + self.burst_timeout))
                continue
            line = raw.decode("ascii", "replace").strip()
            if line.startswith("#OK"):
                ok = True
            elif line.startswith("#NOT_OK"):
                ok = False
            elif line.startswith("#"):
                comments.append(line)
        if cancelled or (not ok and should_cancel is not None and should_cancel()):
            # Drain the abort's own acknowledgement, then report the cancellation.
            if cancelled:
                self._drain_acks(1)
            raise cancelled_error(cancelled_text)
        return ok, comments

    def scope_burst(self, adc: int, mode: int, channel: int, commands: int, park_us: int,
                    gap_ns: int, settle_us: int, tail_frames: int,
                    first_clock_delay_ns: Optional[int] = None, should_cancel=None,
                    poll_s: float = 0.25, warmup_frames: Optional[int] = None):
        """Run one capscope (firmware 1.9.0; warmup_frames needs 1.10.0) and return (ScopeBurst,
        packet, info line). Cancelling during the settling run raises ScopeCancelled (the board
        is parked)."""
        text = protocol.format_scope_command(adc, mode, channel, commands, park_us, gap_ns,
                                             settle_us, tail_frames, first_clock_delay_ns,
                                             warmup_frames)
        ok, comments = self._await_long_reply(text, settle_us * 1e-6, should_cancel, poll_s,
                                              "capscope", ScopeCancelled, "scope test cancelled")
        header = self.link.read(protocol.HEADER_BYTES, self.burst_timeout if ok else 0.5)
        if len(header) < protocol.HEADER_BYTES:
            if not ok:
                raise protocol.NotOkError("capscope rejected: %s" % text.rstrip("*"))
            raise protocol.TruncatedPacketError("capscope header incomplete (%d bytes)" % len(header))
        total = protocol.packet_length_from_header(header)
        packet = header + self.link.read(total - protocol.HEADER_BYTES, self.burst_timeout)
        info = next((c for c in comments if c.startswith("# capscope")), "")
        if not info:
            raise protocol.FormatError("capscope reply has no info line")
        return protocol.scope_burst_from(packet, info), packet, info

    # ------------------------------------------------------------- v2 test (capv2, 1.11.0)
    def v2_caps(self) -> Optional[dict]:
        """The capv2 capability line as a dict, or None when the firmware has no capv2
        (older firmware answers #NOT_OK)."""
        from . import v2_protocol

        ok, comments = self.command("capv2caps*")
        if not ok:
            return None
        for line in comments:
            if line.startswith("# capv2caps"):
                return v2_protocol.parse_v2_caps(line)
        return None

    def v2_timing(self, adc: int, frames: int = 32) -> Optional[dict]:
        """Software characterisation of the frame start (``capv2timing``, firmware 1.12.0), or None
        when the firmware does not have it."""
        from . import v2_protocol

        ok, comments = self.command(v2_protocol.format_v2_timing_command(adc, frames))
        line = next((c for c in comments if c.startswith("# capv2timing")), None)
        if not ok or line is None:
            return None
        values = v2_protocol.parse_v2_timing(line)
        values["line"] = line
        return values

    def v2_record(self, adc: int, channel: int, park_frames: int, pattern_frames: int, lag_m_ns: int,
                  lag_l_ns: int, first_clock_delay_ns: Optional[int] = None, expected_s: float = 1.0,
                  should_cancel=None, poll_s: float = 0.25):
        """Run one capv2 transient and return (V2Record, chunks, info line). Cancelling raises
        V2Cancelled (the board parks, no record is sent). A failed transfer is acknowledged
        #NOT_OK but still returns the frames recorded so far (flag INCOMPLETE)."""
        from . import v2_protocol

        text = v2_protocol.format_v2_command(adc, channel, park_frames, pattern_frames, lag_m_ns, lag_l_ns,
                                             first_clock_delay_ns)
        ok, comments = self._await_long_reply(text, expected_s, should_cancel, poll_s, "capv2",
                                              V2Cancelled, "v2 measurement cancelled")
        size = v2_protocol.CHUNK_HEADER_BYTES
        head = self.link.read(size, self.burst_timeout if ok else 0.5)
        if len(head) < size:
            if not ok:
                raise protocol.NotOkError("capv2 rejected: %s" % text.rstrip("*"))
            raise protocol.TruncatedPacketError("capv2 run header incomplete (%d bytes)" % len(head))
        chunks = []
        total = v2_protocol.chunk_length_from_header(head)
        first = head + self.link.read(total - size, self.burst_timeout)
        chunks.append(first)
        if len(first) < total:
            raise protocol.TruncatedPacketError("capv2 run header truncated")
        n_chunks = int.from_bytes(first[size + 44:size + 46], "little")
        for _ in range(n_chunks):
            head = self.link.read(size, self.burst_timeout)
            if len(head) < size:
                raise protocol.TruncatedPacketError("capv2 frame chunk header incomplete")
            total = v2_protocol.chunk_length_from_header(head)
            chunks.append(head + self.link.read(total - size, self.burst_timeout))
        info = next((c for c in comments if c.startswith("# capv2")), "")
        if not info:
            raise protocol.FormatError("capv2 reply has no info line")
        return v2_protocol.decode_record(chunks), chunks, info

    def _drain_acks(self, count: int, timeout: float = 1.0) -> None:
        seen = 0
        while seen < count:
            raw = self.link.readline(timeout)
            if raw is None:
                return
            if raw.decode("ascii", "replace").strip().startswith(("#OK", "#NOT_OK")):
                seen += 1

    # ------------------------------------------------------- continuous capture
    def capture_require(self) -> dict:
        """Ask the firmware for the capture feature (capcaps). Older firmware answers #NOT_OK:
        raises CaptureUnavailable, the burst workflows keep working."""
        from .capture import CaptureUnavailable

        try:
            ok, comments = self.command("capcaps*")
        except (protocol.ProtocolError, LinkError) as exc:
            raise CaptureUnavailable("no answer to capcaps: %s" % exc) from exc
        if not ok:
            raise CaptureUnavailable("this firmware has no continuous capture (flash a newer "
                                     "capacitance-test firmware); burst measurements still work")
        for line in comments:
            if line.startswith("# capcaps"):
                values = protocol.parse_key_values(line)
                if int(values.get("capture", 0)) != 1:
                    raise CaptureUnavailable("unsupported capture protocol %s" % values.get("capture"))
                return values
        raise CaptureUnavailable("capcaps reply has no capability line")

    def capture_configure(self, config) -> dict:
        """Send the scan configuration (begin / route... / commit); returns the commit values."""
        info: dict = {}
        for line in config.command_lines():
            ok, comments = self.command(line)
            if not ok:
                raise protocol.NotOkError("capture configuration rejected at: %s" % line.rstrip("*"))
            for comment in comments:
                if comment.startswith("# capcfg"):
                    info = protocol.parse_key_values(comment)
        return info

    def capture_start(self, max_sweeps: int = 0) -> None:
        self._pending.clear()
        ok, _ = self.command("capstart %d*" % max_sweeps)
        if not ok:
            raise protocol.NotOkError("capstart rejected")
        self._streaming = True

    def capture_stop(self) -> None:
        """Ask the board to stop; the final chunk(s) and the acknowledgement follow."""
        self.link.write(b"capstop*")

    def capture_streaming(self) -> bool:
        return self._streaming

    def resync(self, quiet_s: float = 0.25, max_s: float = 3.0) -> None:
        """Bring the line to a known state before a capture: abort anything still running,
        discard what the board still sends (stale chunks, a late acknowledgement) until the line
        is quiet, then check that the board answers and is idle. Without this a failed capture
        can leave bytes that the next command would read as its own reply."""
        self._pending.clear()
        self._streaming = False
        try:
            self.link.write(b"capabort*")
        except LinkError:
            raise
        deadline = time.monotonic() + max_s
        while time.monotonic() < deadline:
            if not self.link.read(65536, quiet_s):
                break
        self.link.reset_input()
        self._pending.clear()
        ok, comments = self.command("capstat*", timeout=1.0)
        state = ""
        for line in comments:
            if line.startswith("# capstat"):
                state = protocol.parse_key_values(line).get("state", "")
        if not ok and not state:
            return                      # firmware without capture commands: nothing can be running
        if not ok or state != "idle":
            raise protocol.ProtocolError("the board is not idle after capabort (state=%s)" % (state or "?"))

    def capture_status(self) -> dict:
        ok, comments = self.command("capstat*")
        if not ok:
            raise protocol.NotOkError("capstat rejected")
        for line in comments:
            if line.startswith("# capstat"):
                return protocol.parse_key_values(line)
        raise protocol.FormatError("capstat reply has no status line")

    def _take(self, size: int, timeout: float) -> bool:
        while len(self._pending) < size:
            part = self.link.read(size - len(self._pending), timeout)
            if not part:
                return False
            self._pending += part
        return True

    def capture_items(self, timeout: float):
        """Yield ('chunk', bytes), ('line', text) and ('ack', ok) items that arrive within
        ``timeout`` of each other. Chunks and text lines may interleave, so each item is
        framed: 'CK' starts a binary chunk of header-given length, anything else is a line."""
        from .capture import CHUNK_MAGIC, HEADER_BYTES, chunk_length_from_header

        while True:
            if not self._take(2, timeout):
                return
            if bytes(self._pending[:2]) == CHUNK_MAGIC:
                if not self._take(HEADER_BYTES, self.burst_timeout):
                    raise protocol.TruncatedPacketError("capture chunk header incomplete")
                total = chunk_length_from_header(bytes(self._pending[:HEADER_BYTES]))
                if not self._take(total, self.burst_timeout):
                    raise protocol.TruncatedPacketError("capture chunk incomplete")
                data = bytes(self._pending[:total])
                del self._pending[:total]
                yield "chunk", data
                continue
            head = bytes(self._pending)
            self._pending.clear()
            if b"\n" in head:
                line_bytes, _, rest = head.partition(b"\n")
                self._pending += rest
            else:
                tail = self.link.readline(timeout)
                if tail is None:
                    self._pending += head      # keep the partial line for the next call
                    return
                line_bytes = head + tail
            line = line_bytes.decode("ascii", "replace").strip()
            if line.startswith("#OK") or line.startswith("#NOT_OK"):
                self._streaming = False
                yield "ack", line.startswith("#OK")
            elif line:
                yield "line", line
