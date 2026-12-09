"""Emulated TestBoard_7953_CapTest device speaking the real wire protocol.

The simulator is a byte-stream device: commands go in through ``feed`` and the
replies (text lines and binary burst packets) are read back, exactly like the
serial port of the firmware. Physics: each sensor node (PZT + trace + mux pin)
holds a charge that leaks away between connections; connecting it to the shared
MXO node (parked at Vmid) shares charge, then the bias resistor pulls the
combined node to Vmid with tau = R_bias * (C_D + C_sensor).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import protocol
from .link import VirtualClock
from .simscan import ScanSimulator
from .simv2 import V2Simulator
from .simbase import SimBase, SimLink  # noqa: F401  (SimLink is re-exported)
from .settings import ADC_NUMBERS, default_bias_table, key, routed_channels

BOOT_ID_BASE = 0x7953C000


@dataclass
class SimConfig:
    c_pzt_pf: float = 70.0             # mean sensor-side capacitance (PZT + trace + pin)
    c_pzt_spread: float = 0.15         # +/- fractional spread between channels
    c_d_pf: float = 12.0               # shared MXO node capacitance
    r_bias_tolerance: float = 0.01     # actual R_bias = nominal * (1 +/- tol)
    vmid: float = 1.25
    vmid_pedestal_v: float = 0.0       # charge-injection pedestal: V_D = vmid - pedestal
    v_s_start: float = 0.0             # sensor voltage at power-up
    leak_tau_s: float = 0.005          # sensor discharge time constant when floating
    noise_lsb: float = 1.0
    vref: float = 2.5
    frame_jitter_ns: float = 3.0
    overhead_ns: float = 100.0         # per-frame software overhead beyond 16T + gap
    true_first_clock_delay_ns: float = 25.0
    # The ADS7953 MUX is open from every CS fall to the 2nd falling SCLK edge, even when the same
    # channel is commanded again (board, confirmed 2026-11-23): a connected sensor floats during
    # that window while the drain charges alone through R_bias, then they share charge again.
    # False: the older model, connected straight through the CS fall (kept for comparison).
    mux_opens_at_cs: bool = True
    cpu_hz: int = 600_000_000
    spi_clock_hz: int = 20_000_000
    kind: str = "captest"              # captest | production | silent
    seed: int = 7953
    c_pzt_overrides: Dict[str, float] = field(default_factory=dict)   # "adc:ch" -> pF
    c_d_overrides: Dict[int, float] = field(default_factory=dict)     # adc -> pF
    frame_pattern_lsb: float = 0.0     # optional alternating-frame offset (fault injection)
    fast_fraction: float = 0.0         # share of the step carried by a fast component (0 = one exponential)
    fast_tau_ratio: float = 0.4        # tau_fast / tau_slow
    v_s_overrides: Dict[str, float] = field(default_factory=dict)     # "adc:ch" -> sensor start voltage
    max_samples: int = protocol.MAX_SAMPLES
    firmware_version: str = "1.12.0"
    off_gap_overhead_s: float = 30e-6     # capoff: end/begin of the SPI session around the wait
    off_wait_jitter_s: float = 4e-6       # capoff: spread of the actual wait
    off_target_v: float = 0.0             # voltage a floating sensor discharges toward
    off_leak_tau_overrides: Dict[str, float] = field(default_factory=dict)   # "adc:ch" -> tau_off (s)
    off_stretch: float = 1.0              # 1: exponential; <1: stretched (non-single-exponential) discharge
    alt_off_extra_ns: int = 0             # TEST HOOK: capalt keeps the sensor disconnected this much longer
                                          # per cycle (the real firmware cannot; used to test long-Toff fits)
    # capv2 (firmware 1.11.0, captest/simv2.py)
    display_slow_settling_lsb: float = 0.0  # optional additive slow voltage process; default bytes unchanged
    display_slow_tau_s: float = 8.0
    v2_capture_k_cd_per_v: float = 0.0  # opt-in continuous V2 force physics only
    v2_capture_v_cd_ref_v: float = 1.25
    v2_r_l_ohm: float = 10e9              # sensor leakage resistance while disconnected
    v2_injection_v: float = -0.004        # charge per sensor selection, as volts on C_tot (V_inf != V_vmid)
    v2_sclk_high_fraction: float = 0.5
    v2_pause_us: tuple = (1.0, 3.0)       # interrupt pause at a masked-block boundary
    v2_long_wait_overrun_ns: float = 500.0
    v2_timestamp_start: Optional[int] = None
    v2_real_time_cap_s: float = 5.0       # RealClock: reply after the run time (capped)
    v2_block_until_cancel: bool = False   # TEST HOOK: capv2 never finishes until a byte arrives
    # capv2 switch timing (1.12.0): the LPSPI frame start as the firmware sees it. The true CS-to-
    # first-rising delay is software launch + (PCSSCK + 1) / f_lpspi + a hidden latency software
    # cannot see (v2_unverified_delay_ns), unless v2_true_cs_to_first_rising_ns overrides it.
    v2_lpspi_src_hz: int = 240_000_000
    v2_cs_store_cycles: int = 3           # CS store -> TDR store issue (CPU cycles)
    v2_launch_cycles: int = 14            # TDR store -> word leaves the TX FIFO
    v2_counter_overhead_cycles: int = 2   # one cycle-counter read
    v2_poll_cycles: int = 9               # one FSR poll
    v2_unverified_delay_ns: float = 0.0
    v2_true_cs_to_first_rising_ns: Optional[float] = None
    v2_batch_fault_cycles: int = 0        # TEST HOOK: added to the independent pattern duration
    v2_drop_interval: bool = False        # TEST HOOK: the independent duration misses one interval

    def create_device(self, clock=None, r_bias_table=None) -> "SimulatedDevice":
        return SimulatedDevice(self, clock=clock, r_bias_table=r_bias_table)


class SimulatedDevice(SimBase):
    def __init__(self, config: Optional[SimConfig] = None, clock=None, r_bias_table=None):
        super().__init__(clock)
        self.config = config or SimConfig()
        self.nominal_bias = default_bias_table()
        self.nominal_bias.update(r_bias_table or {})
        self._rng = np.random.default_rng(self.config.seed)
        self.last_adc = 0
        self.spi_clock_hz = self.config.spi_clock_hz
        self.scan = ScanSimulator(self)
        self.v2 = V2Simulator(self)
        self._draw_hardware()
        self.power_cycle()

    # --------------------------------------------------------------- hardware
    def _draw_hardware(self) -> None:
        rng = np.random.default_rng(self.config.seed + 1)
        cfg = self.config
        self.c_sensor: Dict[str, float] = {}
        self.r_actual: Dict[str, float] = {}
        for adc in ADC_NUMBERS:
            for ch in routed_channels(adc):
                k = key(adc, ch)
                spread = 1.0 + cfg.c_pzt_spread * rng.uniform(-1, 1)
                self.c_sensor[k] = cfg.c_pzt_overrides.get(k, cfg.c_pzt_pf * spread) * 1e-12
                nominal = self.nominal_bias[k]
                self.r_actual[k] = nominal * (1.0 + cfg.r_bias_tolerance * rng.uniform(-1, 1))

    def c_d(self, adc: int) -> float:
        return self.config.c_d_overrides.get(adc, self.config.c_d_pf) * 1e-12

    def true_values(self, adc: int, channel: int) -> Dict[str, float]:
        """Ground truth for comparisons in tests."""
        k = key(adc, channel)
        c_total = self.c_sensor[k] + self.c_d(adc)
        return {"c_total": c_total, "c_d": self.c_d(adc), "c_sensor": self.c_sensor[k],
                "ratio": self.c_d(adc) / c_total, "r_bias": self.r_actual[k],
                "tau": self.r_actual[k] * c_total}

    def power_cycle(self) -> None:
        """Reboot: new boot id, uptime 0, every sensor uncharged again."""
        self.boot_time = self.clock.now()
        self._boot_count = getattr(self, "_boot_count", 0) + 1
        self.boot_id = (BOOT_ID_BASE + self._boot_count * 0x1F3) & 0xFFFFFFFF
        self._sensor_state: Dict[str, Tuple[float, float]] = {}
        if hasattr(self, "scan"):
            self.scan.reset()
        self._inbox.clear()
        self._outbox.clear()
        self.parked = True

    # --------------------------------------------------------------- commands
    def _handle(self, line: str) -> None:
        parts = line.split(None, 1)
        command = parts[0].lower()
        arguments = parts[1].strip() if len(parts) > 1 else ""
        cfg = self.config
        if cfg.kind == "silent":
            return
        if cfg.kind == "captest" and getattr(self, "v2", None) is not None and self.v2.busy():
            self.v2.cancel()                   # any received byte ends a running capv2
        if cfg.kind == "production":
            # Production firmware: normal status reply, unknown commands #NOT_OK.
            if command == "status":
                self._say("# Current mode: PZT")
                self._say("# array=both scanorder=interleaved adcseq=manual")
                self._ack(True, arguments)
            elif command == "mcu":
                self._say("# TestBoard_7953")
                self._ack(True, arguments)
            else:
                self._ack(False, arguments)
            return
        if command in ("capstatus", "status"):
            uptime_ms = int((self.clock.now() - self.boot_time) * 1000)
            self._say(
                "# capstatus firmware=%s version=%s protocol=%d git=simulated "
                "build=Oct_23_2026_00:00:00 boot_id=0x%X uptime_ms=%d cpu_hz=%d "
                "spi_clock_hz=%d max_samples=%d min_period_ns=1000%s"
                % (protocol.FIRMWARE_NAME, cfg.firmware_version, protocol.PROTOCOL_VERSION,
                   self.boot_id, uptime_ms, cfg.cpu_hz, self.spi_clock_hz, cfg.max_samples,
                   " v2_layout=1" if self._version() >= (1, 11, 0) else ""))
            self._ack(True, arguments)
        elif command == "capvmid":
            self._cmd_vmid(arguments)
        elif command == "capburst":
            self._cmd_burst(arguments)
        elif command == "capalt" and self._version() >= (1, 2, 0):
            self._cmd_alternate(arguments)
        elif command == "capoff" and self._version() >= protocol.OFFSTATE_MIN_FIRMWARE:
            self._cmd_offstate(arguments)
        elif command == "capscope" and self._version() >= (1, 9, 0):
            self._cmd_scope(arguments)
        elif command == "capv2" and self._version() >= (1, 11, 0):
            self.v2.handle(arguments)
        elif command == "capv2caps" and self._version() >= (1, 11, 0):
            self._say(self.v2.caps_line())
            self._ack(True, arguments)
        elif command == "capv2timing" and self._version() >= (1, 12, 0):
            self.v2.handle_timing(arguments)
        elif self.scan.handle(command, arguments):
            pass
        elif command in ("capabort", "stop"):
            if self.scan.streaming:
                self.scan.streaming = False        # abort ends a running capture, then parks
            self.parked = True
            self._ack(True, arguments)
        elif command == "spiclock":
            try:
                hz = int(arguments)
            except ValueError:
                return self._ack(False, arguments)
            ok = 100_000 <= hz <= 20_000_000
            if ok:
                self.spi_clock_hz = hz
            self._ack(ok, arguments)
        elif command == "mcu":
            self._say("# TestBoard_7953")
            self._ack(True, arguments)
        else:
            self._ack(False, arguments)

    def _adc_noise_code(self, volts: np.ndarray) -> np.ndarray:
        cfg = self.config
        codes = volts / cfg.vref * 4096.0
        codes = codes + self._rng.normal(0.0, cfg.noise_lsb, size=np.shape(codes))
        return np.clip(np.round(codes), 0, 4095).astype(np.int64)

    def _v_d(self) -> float:
        return self.config.vmid - self.config.vmid_pedestal_v

    def _cmd_vmid(self, arguments: str) -> None:
        tokens = arguments.split()
        try:
            adc = int(tokens[0])
            count = int(tokens[1]) if len(tokens) > 1 else 16
        except (ValueError, IndexError):
            return self._ack(False, arguments)
        if adc not in ADC_NUMBERS or not 1 <= count <= 64:
            return self._ack(False, arguments)
        codes = self._adc_noise_code(np.full(count, self._v_d()))
        self.parked = True
        self._say("# capvmid adc=%d n=%d mean_code=%.3f min=%d max=%d tag_errors=0"
                  % (adc, count, codes.mean(), codes.min(), codes.max()))
        self._ack(True, arguments)

    def _cmd_burst(self, arguments: str) -> None:
        cfg = self.config
        tokens = arguments.split()
        try:
            if not 5 <= len(tokens) <= 7:
                raise ValueError
            adc, channel = int(tokens[0]), int(tokens[1])
            park_us, gap_ns = int(tokens[3]), int(tokens[4])
            fcd_ns = int(tokens[5]) if len(tokens) >= 6 else 25
            hold_mode = int(tokens[6]) if len(tokens) == 7 else 0
            if hold_mode not in (0, 1):
                raise ValueError
            auto = tokens[2] == "auto"
            n = 0 if auto else int(tokens[2])
        except ValueError:
            return self._ack(False, arguments)
        if adc not in ADC_NUMBERS or channel not in routed_channels(adc) or self.fail_next_burst:
            self.fail_next_burst = False
            return self._ack(False, arguments)
        clock_t = 1e9 / self.spi_clock_hz
        nominal_ns = 16 * clock_t + gap_ns
        if auto:
            r = self.nominal_bias[key(adc, channel)]
            n = int(min(1024, max(32, 6 * r * 100e-12 * 1e9 / nominal_ns + 1)))
        if (not 8 <= n <= cfg.max_samples or nominal_ns < 1000
                or nominal_ns < fcd_ns + 13 * clock_t + 325
                or park_us > 10000 or gap_ns > 100000 or fcd_ns > 1000
                or park_us + (n + 12) * nominal_ns / 1000.0 > 20000):
            return self._ack(False, arguments)
        burst = self._generate_burst(adc, channel, n, park_us, gap_ns, fcd_ns)
        if hold_mode:
            burst.flags |= protocol.FLAG_CONTINUE_MODE
        self._ack(True, arguments)
        self._send_packet(protocol.encode_burst_packet(burst))

    def _pump(self) -> None:
        self.scan.pump()
        self.v2.service()

    def take_line(self):
        self.v2.service()
        return super().take_line()

    def _version(self) -> Tuple[int, ...]:
        return tuple(int(part) for part in self.config.firmware_version.split("."))

    def _cmd_alternate(self, arguments: str) -> None:
        cfg = self.config
        tokens = arguments.split()
        try:
            max_tokens = 9 if self._version() >= (1, 3, 0) else 8
            if not 7 <= len(tokens) <= max_tokens:
                raise ValueError
            adc, channel, n, park_us, gap_ns, sensor_run, vmid_run = (int(t) for t in tokens[:7])
            fcd_ns = int(tokens[7]) if len(tokens) >= 8 else 25
            gap_long_ns = int(tokens[8]) if len(tokens) == 9 else 0
        except ValueError:
            return self._ack(False, arguments)
        runs_ok = all(1 <= run <= protocol.MAX_RUN_FRAMES for run in (sensor_run, vmid_run))
        if adc not in ADC_NUMBERS or channel not in routed_channels(adc) or not runs_ok:
            return self._ack(False, arguments)
        clock_t = 1e9 / self.spi_clock_hz
        nominal_ns = 16 * clock_t + gap_ns
        longest_ns = 16 * clock_t + max(gap_ns, gap_long_ns)
        if (not 8 <= n <= cfg.max_samples or nominal_ns < 1000
                or nominal_ns < fcd_ns + 13 * clock_t + 325
                or park_us > 10000 or gap_ns > 100000 or fcd_ns > 1000
                or gap_long_ns > 100000 or (gap_long_ns and gap_long_ns < gap_ns)
                or park_us + (n + 12) * longest_ns / 1000.0 > 20000):
            return self._ack(False, arguments)
        burst = self._generate_alternate(adc, channel, n, park_us, gap_ns, fcd_ns, sensor_run, vmid_run,
                                         gap_long_ns)
        self._ack(True, arguments)
        self._send_packet(protocol.encode_burst_packet(burst))

    def _cmd_offstate(self, arguments: str) -> None:
        """capoff <adc> <ch> <prep> <wait_us> <probe> <park_us> <gap_ns> <S> <V> [<fcd_ns>]"""
        cfg = self.config
        tokens = arguments.split()
        try:
            if not 9 <= len(tokens) <= (11 if self._version() >= (1, 6, 0) else 10):
                raise ValueError
            adc, channel, prep, wait_us, probe, park_us, gap_ns, sensor_run, vmid_run = (
                int(t) for t in tokens[:9])
            fcd_ns = int(tokens[9]) if len(tokens) >= 10 else 25
            prep_hold_us = int(tokens[10]) if len(tokens) == 11 else 0
        except ValueError:
            return self._ack(False, arguments)
        runs_ok = all(1 <= run <= protocol.MAX_RUN_FRAMES for run in (sensor_run, vmid_run))
        length = sensor_run + vmid_run
        clock_t = 1e9 / self.spi_clock_hz
        nominal_ns = 16 * clock_t + gap_ns
        if (adc not in ADC_NUMBERS or channel not in routed_channels(adc) or not runs_ok
                or self.fail_next_burst or prep % length or probe % length
                or prep < 2 * length or probe < length or prep + probe + 4 > cfg.max_samples
                or not 0 <= wait_us <= protocol.MAX_OFF_WAIT_US or nominal_ns < 1000
                or not 0 <= prep_hold_us <= 10_000_000
                or nominal_ns < fcd_ns + 13 * clock_t + 325 or park_us > 10000
                or gap_ns > 100000 or fcd_ns > 1000
                or park_us + (prep + 12) * nominal_ns / 1000.0 > 20000
                or (probe + 12) * nominal_ns / 1000.0 > 20000):
            self.fail_next_burst = False
            return self._ack(False, arguments)
        burst, gap_cycles = self._generate_offstate(adc, channel, prep, wait_us, probe, park_us,
                                                    gap_ns, fcd_ns, sensor_run, vmid_run, prep_hold_us)
        self._say("# capoff prep=%d probe=%d sensor_run=%d vmid_run=%d wait_us=%d gap_hi=%d gap_lo=%d "
                  "probe_park=4 prep_hold_hi=%d prep_hold_lo=%d prep_hold_us=%d" % (
                      prep, probe, sensor_run, vmid_run, wait_us, gap_cycles >> 32, gap_cycles & 0xFFFFFFFF,
                      int(prep_hold_us * cfg.cpu_hz // 1_000_000) >> 32,
                      int(prep_hold_us * cfg.cpu_hz // 1_000_000) & 0xFFFFFFFF, prep_hold_us))
        self._ack(True, arguments)
        self._send_packet(protocol.encode_burst_packet(burst))

    def _cmd_scope(self, arguments: str) -> None:
        """capscope <adc> <mode> <ch> <commands> <park_us> <gap_ns> <settle_us> <tail>
        [<fcd_ns> [<warmup_frames>]] (warmup and lags above 100 us: 1.10.0)"""
        cfg = self.config
        tokens = arguments.split()
        new = self._version() >= (1, 10, 0)
        try:
            if not 8 <= len(tokens) <= (10 if new else 9):
                raise ValueError
            adc, mode, channel, commands, park_us, gap_ns, settle_us, tail = (int(t) for t in tokens[:8])
            fcd_ns = int(tokens[8]) if len(tokens) >= 9 else 25
            warmup = int(tokens[9]) if len(tokens) == 10 else protocol.MIN_WARMUP_FRAMES
        except ValueError:
            return self._ack(False, arguments)
        clock_t = 1e9 / self.spi_clock_hz
        nominal_ns = 16 * clock_t + gap_ns
        max_gap = protocol.SCOPE_MAX_GAP_NS if new else protocol.SCOPE_LONG_LAG_NS
        long_lag = gap_ns > protocol.SCOPE_LONG_LAG_NS
        park_eff_us = max(park_us, warmup * nominal_ns / 1000.0)
        masked_too_long = (not long_lag) and (
            park_eff_us + (commands + 12) * nominal_ns / 1000.0 > 20000
            or (tail + 12) * nominal_ns / 1000.0 + protocol.SCOPE_BATCH_US > 20000)
        channel_ok = (channel == protocol.VMID_CHANNEL) if mode == 0 else (
            adc in ADC_NUMBERS and channel in routed_channels(adc))
        if (adc not in ADC_NUMBERS or mode not in protocol.SCOPE_MODES or not channel_ok
                or self.fail_next_burst or tail < 1 or commands < 8
                or commands + protocol.LEAD_FRAMES + tail > cfg.max_samples + protocol.LEAD_FRAMES
                or not 0 <= settle_us <= protocol.MAX_SETTLE_US or nominal_ns < 1000
                or nominal_ns < fcd_ns + 13 * clock_t + 325 or park_us > 10000
                or gap_ns > max_gap or fcd_ns > 1000
                or not protocol.MIN_WARMUP_FRAMES <= warmup <= protocol.MAX_WARMUP_FRAMES
                or masked_too_long):
            self.fail_next_burst = False
            return self._ack(False, arguments)
        burst, settle_cycles, settle_frames, tail_first = self._generate_scope(
            adc, mode, channel, commands, park_us, gap_ns, fcd_ns, settle_us, tail)
        burst.park_frames = max(burst.park_frames, warmup)
        preroll = max(int(protocol.SCOPE_BATCH_US * 1000 // nominal_ns) // 2 * 2, 2)
        extra = (" warmup=%d park_frames=%d long_lag=%d" % (warmup, burst.park_frames, int(long_lag))) if new else ""
        self._say("# capscope mode=%d commands=%d tail=%d settle_us=%d settle_hi=%d settle_lo=%d "
                  "settle_frames=%d tail_first=%d preroll_frames=%d preroll_cycles=%d pause_max_cycles=%d%s"
                  % (mode, commands, tail, settle_us, settle_cycles >> 32, settle_cycles & 0xFFFFFFFF,
                     settle_frames, tail_first, preroll,
                     int(preroll * (nominal_ns + self.config.overhead_ns) * 1e-9 * self.config.cpu_hz),
                     int(5e-6 * self.config.cpu_hz), extra))
        self._ack(True, arguments)
        self._send_packet(protocol.encode_burst_packet(burst))

    SCOPE_SETTLE_SIM_FRAMES = 4000     # frames of the settling run simulated (the rest is steady)

    def _generate_scope(self, adc, mode, channel, commands, park_us, gap_ns, fcd_ns, settle_us, tail):
        """capscope physics: the capalt node/sensor model over one continuous command pattern:
        the burst, the settling run (at most SCOPE_SETTLE_SIM_FRAMES simulated; by then the
        node is in its steady state) and the tail."""
        cfg = self.config
        clock_t = 1.0 / self.spi_clock_hz
        sensor = mode != 0
        k = key(adc, channel) if sensor else None
        v_d = self._v_d()
        if sensor:
            c_s, c_d = self.c_sensor[k], self.c_d(adc)
            c_tot = c_s + c_d
            tau = self.r_actual[k] * c_tot
            r_bias = self.r_actual[k]
            v_s = self._sensor_voltage_now(k)
        else:
            c_s = c_d = c_tot = tau = r_bias = 1.0
            v_s = v_d
        state = {"v_s": v_s, "v_node": v_d, "connected": False, "prev": False}
        t_select = cfg.true_first_clock_delay_ns * 1e-9 + 1.5 * clock_t

        def evolve(dt):
            if state["connected"]:
                state["v_node"] = cfg.vmid - (cfg.vmid - state["v_node"]) * math.exp(-dt / tau)
                state["v_s"] = state["v_node"]
            elif sensor:
                state["v_s"] *= math.exp(-dt / cfg.leak_tau_s)

        def wants(first, count):
            index = np.arange(first, first + count)
            if not sensor:
                return np.zeros(count, dtype=bool)
            return (index % 2 == 0) if mode == 2 else np.ones(count, dtype=bool)

        def run(want_list, t_frames, period_s, record=True):
            """Word j is sampled at CS fall of frame j; the mux follows the command of the
            previous frame during frame j."""
            volts = np.empty(len(want_list)) if record else None
            tags = np.empty(len(want_list), dtype=np.int64) if record else None
            for j in range(len(want_list)):
                if record:
                    volts[j] = state["v_node"]
                    tags[j] = channel if state["connected"] else protocol.VMID_CHANNEL
                want = state["prev"]
                if cfg.mux_opens_at_cs and sensor and state["connected"]:
                    # MUX open from the CS fall: the sensor floats, the drain charges alone.
                    drain = self._open_drain(state["v_node"], r_bias, c_d, t_select)
                    state["connected"] = False
                    evolve(t_select)
                    state["v_node"] = (c_d * drain + c_s * state["v_s"]) / c_tot if want else v_d
                else:
                    evolve(t_select)
                    if want and not state["connected"]:
                        state["v_node"] = (c_d * state["v_node"] + c_s * state["v_s"]) / c_tot
                    elif state["connected"] and not want:
                        state["v_node"] = v_d
                state["connected"] = want
                step = (t_frames[j + 1] - t_frames[j]) if t_frames is not None and j + 1 < len(want_list) else period_s
                evolve(step - t_select)
                state["prev"] = bool(want_list[j])
            return volts, tags

        burst_frames = commands + protocol.LEAD_FRAMES
        period_s, tf_a, _, _ = self._frame_times(burst_frames, gap_ns)
        vol_a, tag_a = run(wants(0, burst_frames), tf_a, period_s)
        settle_s = max(settle_us * 1e-6, period_s)
        settle_frames = int(settle_s / period_s) // 2 * 2
        simulated = min(settle_frames, self.SCOPE_SETTLE_SIM_FRAMES)
        run(wants(burst_frames, simulated), None, period_s, record=False)
        tail_first = burst_frames + settle_frames
        _, tf_b, _, _ = self._frame_times(tail, gap_ns)
        vol_b, tag_b = run(wants(tail_first, tail), tf_b, period_s)

        times = np.concatenate([tf_a, tf_a[-1] + settle_s + tf_b])
        cycles64 = np.rint(times * cfg.cpu_hz).astype(np.int64)
        start = int(self._rng.integers(0, 1 << 32))
        stamps = ((cycles64 + start) & 0xFFFFFFFF).astype(np.uint32)
        settle_cycles = int(cycles64[burst_frames] - cycles64[burst_frames - 1])
        volts = np.concatenate([vol_a, vol_b])
        tags = np.concatenate([tag_a, tag_b])
        words = ((tags << 12) | self._adc_noise_code(volts)).astype(np.uint16)
        command = np.concatenate([np.arange(-2, burst_frames - 2), np.arange(tail_first - 2, tail_first - 2 + tail)])
        hold_input = channel if sensor else protocol.VMID_CHANNEL
        expected = np.where((mode == 2) & (command % 2 == 1), protocol.VMID_CHANNEL, hold_input)
        tag_errors = int(np.sum(tags[protocol.LEAD_FRAMES:] != expected[protocol.LEAD_FRAMES:]))
        if sensor:
            self._sensor_state[k] = (state["v_s"], self.clock.now() + float(times[-1]) + 3 * period_s)
        deltas = np.concatenate([np.diff(cycles64[:burst_frames]), np.diff(cycles64[burst_frames:])])
        burst = self._burst_data(adc, channel, commands, park_us, gap_ns, fcd_ns, period_s,
                                 cycles64, stamps, words, tag_errors)
        burst.period_min_cycles = int(deltas.min())
        burst.period_max_cycles = int(deltas.max())
        burst.period_sum_cycles = int(deltas.sum())
        burst.flags |= protocol.FLAG_SCOPE | (protocol.FLAG_ALTERNATE if mode == 2 else 0)
        if tag_errors:
            burst.flags |= protocol.FLAG_TAG_ERRORS
        return burst, settle_cycles, settle_frames, tail_first

    # ----------------------------------------------------------------- physics
    def _open_drain(self, v_node: float, r_bias: float, c_d: float, dt: float) -> float:
        """The drain alone while the MUX is open (CS fall to the 2nd falling SCLK edge): it charges
        through R_bias toward Vmid with tau = R_bias * C_d."""
        vmid = self.config.vmid
        return vmid - (vmid - v_node) * math.exp(-dt / (r_bias * c_d))

    def off_tau(self, adc: int, channel: int) -> float:
        """Ground truth: the off-state time constant of one channel (tests compare to it)."""
        return self.config.off_leak_tau_overrides.get(key(adc, channel), self.config.leak_tau_s)

    def _float_decay(self, v: float, dt: float, tau: float) -> float:
        """Voltage of a floating sensor after dt: discharge toward off_target_v."""
        cfg = self.config
        factor = math.exp(-((max(dt, 0.0) / tau) ** cfg.off_stretch))
        return cfg.off_target_v + (v - cfg.off_target_v) * factor

    def _alt_phase(self, k, adc, channel, n, gap_ns, sensor_run, vmid_run, v_s, tau_off):
        """One capalt-style phase of n commands (+2 frames): (volts, tags, t_frames, period_s,
        v_s at the end). Same electrical model as _generate_alternate, with the floating
        sensor discharging toward off_target_v with its own off-state law."""
        cfg = self.config
        clock_t = 1.0 / self.spi_clock_hz
        frames = n + protocol.LEAD_FRAMES
        period_s, t_frames, _, _ = self._frame_times(frames, gap_ns)
        sensor_cmd = np.zeros(frames, dtype=bool)
        sensor_cmd[:n] = protocol.alternate_commands_sensor(n, sensor_run, vmid_run)
        t_select = cfg.true_first_clock_delay_ns * 1e-9 + 1.5 * clock_t
        v_d = self._v_d()
        c_s, c_d = self.c_sensor[k], self.c_d(adc)
        c_tot = c_s + c_d
        tau = self.r_actual[k] * c_tot
        v_node, connected = v_d, False
        state = {"v_s": v_s, "v_node": v_node}

        def evolve(dt, connected):
            if connected:
                state["v_node"] = cfg.vmid - (cfg.vmid - state["v_node"]) * math.exp(-dt / tau)
                state["v_s"] = state["v_node"]
            else:
                state["v_s"] = self._float_decay(state["v_s"], dt, tau_off)

        volts = np.empty(frames)
        tags = np.empty(frames, dtype=np.int64)
        for j in range(frames):
            volts[j] = state["v_node"]
            tags[j] = channel if connected else protocol.VMID_CHANNEL
            want = j >= 1 and sensor_cmd[j - 1]
            if cfg.mux_opens_at_cs and connected:
                drain = self._open_drain(state["v_node"], self.r_actual[k], c_d, t_select)
                evolve(t_select, False)
                state["v_node"] = (c_d * drain + c_s * state["v_s"]) / c_tot if want else v_d
            else:
                evolve(t_select, connected)
                if want and not connected:
                    state["v_node"] = (c_d * state["v_node"] + c_s * state["v_s"]) / c_tot
                elif connected and not want:
                    state["v_node"] = v_d
            connected = want
            evolve((t_frames[j + 1] - t_frames[j] if j + 1 < frames else period_s) - t_select, connected)
        return volts, tags, t_frames, period_s, state["v_s"], sensor_cmd

    def _generate_offstate(self, adc, channel, prep, wait_us, probe, park_us, gap_ns, fcd_ns,
                           sensor_run, vmid_run, prep_hold_us=0):
        cfg = self.config
        k = key(adc, channel)
        tau_off = self.off_tau(adc, channel)
        v_s = self._sensor_voltage_now(k)
        if prep_hold_us:
            # A linear one-state simulator has no slow dielectric state. Run to
            # its preparation equilibrium, then advance the requested extra time.
            for _ in range(3):
                _, _, _, _, v_s, _ = self._alt_phase(
                    k, adc, channel, prep, gap_ns, sensor_run, vmid_run, v_s, tau_off)
            self.clock.sleep(prep_hold_us * 1e-6)
        vol_a, tag_a, tf_a, period_s, v_s, cmd_a = self._alt_phase(
            k, adc, channel, prep, gap_ns, sensor_run, vmid_run, v_s, tau_off)
        # After the last recorded frame: its own period, one more Vmid frame, the end of the
        # SPI session, the wait, the start of the next session and four Vmid park frames.
        wait_s = wait_us * 1e-6 + abs(self._rng.normal(0.0, cfg.off_wait_jitter_s))
        gap_s = 2 * period_s + 2 * cfg.off_gap_overhead_s + wait_s + 4 * period_s
        v_s = self._float_decay(v_s, gap_s, tau_off)
        vol_b, tag_b, tf_b, _, v_s_end, cmd_b = self._alt_phase(
            k, adc, channel, probe, gap_ns, sensor_run, vmid_run, v_s, tau_off)

        # One continuous cycle counter over both phases (64-bit truth, 32-bit stamps).
        t_a_last = tf_a[-1]
        t_b = tf_b + t_a_last + gap_s
        times = np.concatenate([tf_a, t_b])
        cycles64 = np.rint(times * cfg.cpu_hz).astype(np.int64)
        start = int(self._rng.integers(0, 1 << 32))
        stamps = ((cycles64 + start) & 0xFFFFFFFF).astype(np.uint32)
        n_a = len(tf_a)
        gap_cycles = int(cycles64[n_a] - cycles64[n_a - 1])

        volts = np.concatenate([vol_a, vol_b])
        tags = np.concatenate([tag_a, tag_b])
        words = ((tags << 12) | self._adc_noise_code(volts)).astype(np.uint16)
        expected = np.concatenate([np.where(cmd_a[:prep], channel, protocol.VMID_CHANNEL),
                                   np.where(cmd_b[:probe], channel, protocol.VMID_CHANNEL)])
        got = np.concatenate([tags[2:2 + prep], tags[n_a + 2:n_a + 2 + probe]])
        tag_errors = int(np.sum(got != expected))
        self._sensor_state[k] = (v_s_end, self.clock.now() + float(times[-1]) + 3 * period_s)

        deltas = np.concatenate([np.diff(cycles64[:n_a]), np.diff(cycles64[n_a:])])
        clock_t = 1.0 / self.spi_clock_hz
        min_ns = deltas.min() * 1e9 / cfg.cpu_hz
        flags = protocol.FLAG_ALTERNATE | protocol.FLAG_OFFSTATE
        if min_ns < 1000:
            flags |= protocol.FLAG_PERIOD_TOO_SHORT
        if min_ns < fcd_ns + 13 * clock_t * 1e9 + 325:
            flags |= protocol.FLAG_ACQUISITION_SHORT
        n_vmid = min(max(int(park_us / (period_s * 1e6)) + 4, 4), protocol.MAX_VMID_WORDS)
        v_d = self._v_d()
        vmid_words = ((protocol.VMID_CHANNEL << 12)
                      | self._adc_noise_code(np.full(n_vmid, v_d))).astype(np.uint16)
        self.parked = True
        self.last_adc = adc
        self.bursts_served += 1
        burst = protocol.BurstData(
            adc=adc, channel=channel, n_samples=prep, words=words, timestamps=stamps,
            vmid_words=vmid_words, cpu_hz=cfg.cpu_hz, spi_clock_hz=self.spi_clock_hz,
            gap_ns=gap_ns, first_clock_delay_ns=fcd_ns, boot_id=self.boot_id, park_us=park_us,
            park_frames=int(park_us / (period_s * 1e6)) + 4,
            period_min_cycles=int(deltas.min()), period_sum_cycles=int(deltas.sum()),
            period_max_cycles=int(deltas.max()), timeout_errors=0, tag_errors=tag_errors,
            flags=flags)
        return burst, gap_cycles

    def _decay(self, dt: float, tau: float) -> float:
        """Normalised remaining step: one exponential, or fast + slow components."""
        f = self.config.fast_fraction
        if f <= 0:
            return math.exp(-dt / tau)
        return (1.0 - f) * math.exp(-dt / tau) + f * math.exp(-dt / (tau * self.config.fast_tau_ratio))

    def _frame_times(self, frames: int, gap_ns: int, extra_s: Optional[np.ndarray] = None):
        """Nominal period, CS-fall times, cycle counts and timestamps of one burst.
        extra_s: per-frame additional period (capalt's long gap)."""
        cfg = self.config
        clock_t = 1.0 / self.spi_clock_hz
        period_s = 16 * clock_t + gap_ns * 1e-9 + cfg.overhead_ns * 1e-9
        jitter = self._rng.normal(0.0, cfg.frame_jitter_ns * 1e-9, size=frames)
        periods = np.maximum(period_s + jitter, 16 * clock_t + 50e-9)
        if extra_s is not None:
            periods = periods + extra_s
        t_frames = np.concatenate([[0.0], np.cumsum(periods[:-1])])   # CS fall of frame j
        cycles = np.rint(t_frames * cfg.cpu_hz).astype(np.int64)
        start = int(self._rng.integers(0, 1 << 32))
        timestamps = ((cycles + start) & 0xFFFFFFFF).astype(np.uint32)
        return period_s, t_frames, cycles, timestamps

    def _sensor_voltage_now(self, k: str) -> float:
        cfg = self.config
        v_start, t_rel = self._sensor_state.get(
            k, (cfg.v_s_overrides.get(k, cfg.v_s_start), self.boot_time))
        return v_start * math.exp(-max(self.clock.now() - t_rel, 0.0) / cfg.leak_tau_s)

    def _generate_burst(self, adc, channel, n, park_us, gap_ns, fcd_ns) -> protocol.BurstData:
        cfg = self.config
        k = key(adc, channel)
        clock_t = 1.0 / self.spi_clock_hz
        frames = n + protocol.LEAD_FRAMES
        period_s, t_frames, cycles, timestamps = self._frame_times(frames, gap_ns)

        # Sensor state at connection time.
        now = self.clock.now()
        v_s = self._sensor_voltage_now(k)
        c_s, c_d = self.c_sensor[k], self.c_d(adc)
        c_tot = c_s + c_d
        v_d = self._v_d()
        v0 = (c_d * v_d + c_s * v_s) / c_tot
        tau = self.r_actual[k] * c_tot
        t_c = t_frames[1] + cfg.true_first_clock_delay_ns * 1e-9 + 1.5 * clock_t

        volts = np.empty(frames)
        tags = np.empty(frames, dtype=np.int64)
        if cfg.mux_opens_at_cs and cfg.fast_fraction <= 0:
            volts, tags, v_end = self._burst_frames(k, adc, channel, n, t_frames, period_s, v_s)
        else:
            # Analytic: one connection held through every CS fall (also the two-exponential fault model).
            for j in range(frames):
                if j < protocol.LEAD_FRAMES:
                    volts[j], tags[j] = v_d, protocol.VMID_CHANNEL
                else:
                    dt = max(t_frames[j] - t_c, 0.0)
                    volts[j] = cfg.vmid - (cfg.vmid - v0) * self._decay(dt, tau)
                    tags[j] = channel
            v_end = cfg.vmid - (cfg.vmid - v0) * self._decay(t_frames[-1] - t_c, tau)
        codes = self._adc_noise_code(volts)
        if cfg.frame_pattern_lsb:
            codes = codes + np.where(np.arange(frames) % 2 == 0, 1, -1) * int(cfg.frame_pattern_lsb)
            codes = np.clip(codes, 0, 4095)
        words = ((tags << 12) | codes).astype(np.uint16)

        # Leave the sensor floating at its end voltage; it leaks from release on.
        t_end = t_frames[-1]
        self._sensor_state[k] = (v_end, now + t_end + 3 * period_s)
        tag_errors = int(np.sum(tags[protocol.LEAD_FRAMES:] != channel))
        return self._burst_data(adc, channel, n, park_us, gap_ns, fcd_ns, period_s, cycles, timestamps,
                                words, tag_errors)

    def _burst_frames(self, k, adc, channel, n, t_frames, period_s, v_s):
        """capburst frame by frame: the channel is commanded in frames 0..n-1 and connected from the
        2nd falling SCLK edge of frame 1; the MUX opens at every CS fall and reconnects at the next
        2nd falling edge (sensor floating, drain charging alone in between)."""
        cfg = self.config
        frames = n + protocol.LEAD_FRAMES
        t_select = cfg.true_first_clock_delay_ns * 1e-9 + 1.5 / self.spi_clock_hz
        v_d = self._v_d()
        c_s, c_d = self.c_sensor[k], self.c_d(adc)
        c_tot = c_s + c_d
        r_bias = self.r_actual[k]
        tau = r_bias * c_tot
        node, connected = v_d, False
        volts = np.empty(frames)
        tags = np.empty(frames, dtype=np.int64)
        for j in range(frames):
            volts[j] = node
            tags[j] = channel if connected else protocol.VMID_CHANNEL
            want = 1 <= j <= n
            if connected:
                drain = self._open_drain(node, r_bias, c_d, t_select)
                v_s = node * math.exp(-t_select / cfg.leak_tau_s)
                node = (c_d * drain + c_s * v_s) / c_tot if want else v_d
            else:
                v_s *= math.exp(-t_select / cfg.leak_tau_s)
                if want:
                    node = (c_d * node + c_s * v_s) / c_tot
            connected = want
            rest = (t_frames[j + 1] - t_frames[j] if j + 1 < frames else period_s) - t_select
            if connected:
                node = cfg.vmid - (cfg.vmid - node) * math.exp(-rest / tau)
                v_s = node
            else:
                v_s *= math.exp(-rest / cfg.leak_tau_s)
        return volts, tags, v_s

    def _generate_alternate(self, adc, channel, n, park_us, gap_ns, fcd_ns,
                            sensor_run, vmid_run, gap_long_ns=0) -> protocol.BurstData:
        """capalt: the mux follows the commands one frame late (it switches at the 2nd SCLK
        of the next frame) and each word is sampled at CS fall, so word j is the input
        commanded in frame j - 2. On a sensor connection the node, held at V_D by the
        Vmid input, shares charge with the sensor; while connected R_bias pulls both
        toward Vmid; while on Vmid the sensor floats and leaks."""
        cfg = self.config
        k = key(adc, channel)
        clock_t = 1.0 / self.spi_clock_hz
        frames = n + protocol.LEAD_FRAMES
        extra = None
        index = np.arange(frames)
        cycle, phase = index // (sensor_run + vmid_run), index % (sensor_run + vmid_run)
        if gap_long_ns:
            # Odd cycles: the frames of phases 1..S (sensor connected) use the long gap.
            stretched = (cycle % 2 == 1) & (phase >= 1) & (phase <= sensor_run) & (index < n)
            extra = np.where(stretched, (gap_long_ns - gap_ns) * 1e-9, 0.0)
        if cfg.alt_off_extra_ns:
            # The sensor floats during the frames of phases S+1..L-1 and phase 0 of the next cycle.
            floating = (phase > sensor_run) | ((phase == 0) & (index >= sensor_run + vmid_run))
            more = np.where(floating, cfg.alt_off_extra_ns * 1e-9, 0.0)
            extra = more if extra is None else extra + more
        period_s, t_frames, cycles, timestamps = self._frame_times(frames, gap_ns, extra)
        sensor_cmd = np.zeros(frames, dtype=bool)
        sensor_cmd[:n] = protocol.alternate_commands_sensor(n, sensor_run, vmid_run)
        t_select = cfg.true_first_clock_delay_ns * 1e-9 + 1.5 * clock_t

        v_d = self._v_d()
        c_s, c_d = self.c_sensor[k], self.c_d(adc)
        c_tot = c_s + c_d
        tau = self.r_actual[k] * c_tot
        v_s, v_node, connected = self._sensor_voltage_now(k), v_d, False

        def evolve(dt):
            nonlocal v_s, v_node
            if connected:
                v_node = cfg.vmid - (cfg.vmid - v_node) * math.exp(-dt / tau)
                v_s = v_node
            else:
                v_s *= math.exp(-dt / cfg.leak_tau_s)

        volts = np.empty(frames)
        tags = np.empty(frames, dtype=np.int64)
        for j in range(frames):
            volts[j] = v_node
            tags[j] = channel if connected else protocol.VMID_CHANNEL
            want = j >= 1 and sensor_cmd[j - 1]
            if cfg.mux_opens_at_cs and connected:
                drain = self._open_drain(v_node, self.r_actual[k], c_d, t_select)
                connected = False
                evolve(t_select)
                v_node = (c_d * drain + c_s * v_s) / c_tot if want else v_d
            else:
                evolve(t_select)
                if want and not connected:
                    v_node = (c_d * v_node + c_s * v_s) / c_tot
                elif connected and not want:
                    v_node = v_d
            connected = want
            evolve((t_frames[j + 1] - t_frames[j] if j + 1 < frames else period_s) - t_select)
        words = ((tags << 12) | self._adc_noise_code(volts)).astype(np.uint16)

        self._sensor_state[k] = (v_s, self.clock.now() + t_frames[-1] + 3 * period_s)
        expected = np.where(sensor_cmd[:n], channel, protocol.VMID_CHANNEL)
        tag_errors = int(np.sum(tags[protocol.LEAD_FRAMES:] != expected))
        burst = self._burst_data(adc, channel, n, park_us, gap_ns, fcd_ns, period_s, cycles, timestamps,
                                 words, tag_errors)
        burst.flags |= protocol.FLAG_ALTERNATE
        return burst

    def _burst_data(self, adc, channel, n, park_us, gap_ns, fcd_ns, period_s, cycles, timestamps,
                    words, tag_errors) -> protocol.BurstData:
        cfg = self.config
        clock_t = 1.0 / self.spi_clock_hz
        v_d = self._v_d()
        self.parked = True
        self.last_adc = adc
        self.bursts_served += 1

        n_vmid = min(max(int(park_us / (period_s * 1e6)) + 4, 4), protocol.MAX_VMID_WORDS)
        vmid_words = ((protocol.VMID_CHANNEL << 12) | self._adc_noise_code(np.full(n_vmid, v_d))).astype(np.uint16)
        deltas = np.diff(cycles)
        flags = 0
        min_ns = deltas.min() * 1e9 / cfg.cpu_hz
        if min_ns < 1000:
            flags |= protocol.FLAG_PERIOD_TOO_SHORT
        if min_ns < fcd_ns + 13 * clock_t * 1e9 + 325:
            flags |= protocol.FLAG_ACQUISITION_SHORT
        return protocol.BurstData(
            adc=adc, channel=channel, n_samples=n, words=words, timestamps=timestamps,
            vmid_words=vmid_words, cpu_hz=cfg.cpu_hz, spi_clock_hz=self.spi_clock_hz,
            gap_ns=gap_ns, first_clock_delay_ns=fcd_ns, boot_id=self.boot_id,
            park_us=park_us, park_frames=int(park_us / (period_s * 1e6)) + 4,
            period_min_cycles=int(deltas.min()), period_sum_cycles=int(deltas.sum()),
            period_max_cycles=int(deltas.max()), timeout_errors=0, tag_errors=tag_errors,
            flags=flags)
