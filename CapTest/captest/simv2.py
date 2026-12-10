"""capv2 for the TestBoard_7953 simulator: an independent event-based generator of the v2
transient (it does not use the engine's predictor).

Physics per frame (CS fall at t_i, MUX switch at t_i + delta_mux, the second falling SCLK edge):
  * the ADC samples the MUX output (drain) node at the CS fall;
  * Vmid -> sensor: the drain (reset to the Vmid reading V_r) and the floating sensor share
    charge, node = gamma * v_s + (1 - gamma) * V_r + injection;
  * sensor -> Vmid: the sensor keeps the node voltage and floats; the drain is reset to V_r;
  * connected: node decays toward the Thevenin target of R_m (to Vmid) and R_l (to the leak
    target) with tau = (R_l || R_m) * C_tot;
  * disconnected: the sensor decays toward the leak target with tau = R_l * C_pz.
Between consecutive sensor samples this is an affine map with slope gamma * exp(-T_dis / (R_l C_pz))
* exp(-T_con / (R_eff C_tot)), so the measured V_inf differs from V_vmid (injection) while the
requested model's structure holds. The MUX is open from every CS fall until the second falling
SCLK edge (board behaviour, confirmed 2026-11-23), so the sensor disconnects at its sampling CS
fall and reconnects at the next CS fall + delta_mux: T_l = T_CS,l + delta_mux, T_m = T_CS,m -
delta_mux. ``SimConfig.mux_opens_at_cs = False`` keeps the sensor connected until the second
falling edge instead (no break at the CS fall); it is kept only to show the size of that effect.

Switch timing (firmware 1.12.0): delta_mux follows an LPSPI model - CS store, TDR store, launch,
(PCSSCK + 1) / f_lpspi with Teensy's CCR, then 1.5 SCLK - plus ``v2_unverified_delay_ns`` that
software cannot see. ``capv2timing`` reports what the firmware would measure (counter overhead
and poll granularity included), and the info line carries the CCR and an independent pattern
duration. Simulator agreement is not evidence about the real MUX switching time.
"""

from __future__ import annotations

import math
import time
from typing import Optional

import numpy as np

from pzt_force_engine.boards.testboard_7953.v2 import switch_delay

from . import protocol, v2_protocol
from .link import VirtualClock
from .settings import ADC_NUMBERS, key, routed_channels


class V2Simulator:
    def __init__(self, device):
        self.device = device
        self.pending = None          # (deadline, info line, arguments, chunks)
        self.counter = 0

    # ---------------------------------------------------------------------------- commands
    def caps_line(self) -> str:
        return ("# capv2caps layout=%d max_frames=%d frames_per_chunk=%d min_park=%d max_park=%d "
                "max_lag_ns=%d long_wait_ns=%d block_us=%d max_run_s=%d lags=independent "
                "switch_edge=second_falling spi_mode=0" % (
                    v2_protocol.LAYOUT, v2_protocol.MAX_FRAMES, v2_protocol.FRAMES_PER_CHUNK,
                    v2_protocol.MIN_PARK_FRAMES, v2_protocol.MAX_PARK_FRAMES, v2_protocol.MAX_LAG_NS,
                    v2_protocol.LONG_WAIT_NS, v2_protocol.BLOCK_US, v2_protocol.MAX_RUN_S)
                + (" timing=1 batch=1" if self._timing_firmware() else ""))

    def _timing_firmware(self) -> bool:
        return self.device._version() >= v2_protocol.V2_TIMING_FIRMWARE

    def lpspi(self) -> "switch_delay.LpspiClock":
        cfg = self.device.config
        return switch_delay.LpspiClock.from_divider_formula(self.device.spi_clock_hz, cfg.v2_lpspi_src_hz)

    def true_cs_to_first_rising_s(self) -> float:
        cfg = self.device.config
        if cfg.v2_true_cs_to_first_rising_ns is not None:
            return cfg.v2_true_cs_to_first_rising_ns * 1e-9
        software = (cfg.v2_cs_store_cycles + cfg.v2_launch_cycles) / float(cfg.cpu_hz)
        return software + self.lpspi().pcs_to_sck_s + cfg.v2_unverified_delay_ns * 1e-9

    def true_delta_mux_s(self) -> float:
        clock = self.lpspi()
        cfg = self.device.config
        return self.true_cs_to_first_rising_s() + clock.t_sclk_s * (1.0 + cfg.v2_sclk_high_fraction)

    def handle_timing(self, arguments: str) -> None:
        """capv2timing <adc> [<frames>]: cycle counts as the firmware would measure them."""
        dev = self.device
        cfg = dev.config
        tokens = arguments.split()
        try:
            adc = int(tokens[0])
            frames = int(tokens[1]) if len(tokens) > 1 else 32
        except (ValueError, IndexError):
            return dev._ack(False, arguments)
        if adc not in ADC_NUMBERS or not 1 <= frames <= v2_protocol.TIMING_MAX_FRAMES or len(tokens) > 2:
            return dev._ack(False, arguments)
        rng = dev._rng
        ov, poll = cfg.v2_counter_overhead_cycles, cfg.v2_poll_cycles
        cs = cfg.v2_cs_store_cycles + ov + rng.integers(0, 2, frames)
        # The FIFO empties launch cycles after the TDR store; the poll sees it up to one poll later.
        launch = cfg.v2_launch_cycles + ov + rng.integers(0, max(poll, 1), frames)
        start = cfg.v2_cs_store_cycles + 4 + ov + rng.integers(0, 2, frames)
        clock = self.lpspi()
        ccr = clock.sckdiv | (clock.dbt << 8) | (clock.pcssck << 16)
        parts = {"cs_to_tdr": cs, "launch": launch, "start": start}
        text = ("# capv2timing layout=%d adc=%d cpu_hz=%d spi_clock_hz=%d lpspi_src_hz=%d ccr=0x%X frames=%d "
                "counter_overhead_cycles=%d poll_cycles=%d" % (v2_protocol.LAYOUT, adc, cfg.cpu_hz, dev.spi_clock_hz,
                                                               cfg.v2_lpspi_src_hz, ccr, frames, ov, poll))
        for name, values in parts.items():
            text += " %s_min=%d %s_med=%d %s_max=%d" % (name, values.min(), name, int(np.sort(values)[frames // 2]),
                                                        name, values.max())
        dev._say(text)
        dev._ack(True, arguments)

    def busy(self) -> bool:
        return self.pending is not None

    def cancel(self) -> None:
        """A received byte ends a running capv2: cancelled info line, #NOT_OK, no record."""
        deadline, info, arguments, _chunks = self.pending
        self.pending = None
        self.device.parked = True
        self.device._say(info + " cancelled=1")
        self.device._ack(False, arguments)

    def service(self) -> None:
        if self.pending is None:
            return
        deadline, info, arguments, chunks = self.pending
        if deadline is None or time.monotonic() < deadline:
            return
        self.pending = None
        self.device._say(info)
        self.device._ack(True, arguments)
        for chunk in chunks:
            self.device._send_packet(chunk)

    def handle(self, arguments: str) -> None:
        dev = self.device
        cfg = dev.config
        tokens = arguments.split()
        try:
            if not 6 <= len(tokens) <= 7:
                raise ValueError
            adc, channel, park, pattern, lag_m, lag_l = (int(t) for t in tokens[:6])
            fcd = int(tokens[6]) if len(tokens) == 7 else 25
        except ValueError:
            return dev._ack(False, arguments)
        hz = dev.spi_clock_hz
        guard = v2_protocol.mandatory_guard_ns(hz, fcd)
        base_ns = 16_000_000_000 // hz + guard
        run_ns = park * base_ns + (pattern // 2) * (2 * base_ns + lag_m + lag_l)
        if (adc not in ADC_NUMBERS or channel not in routed_channels(adc) or dev.fail_next_burst
                or not v2_protocol.MIN_PARK_FRAMES <= park <= v2_protocol.MAX_PARK_FRAMES
                or pattern < v2_protocol.MIN_PATTERN_FRAMES or pattern % 2
                or park + pattern > v2_protocol.MAX_FRAMES
                or not 0 <= lag_m <= v2_protocol.MAX_LAG_NS or not 0 <= lag_l <= v2_protocol.MAX_LAG_NS
                or fcd > 1000 or hz > 20_000_000 or run_ns / 1000 > v2_protocol.MAX_RUN_S * 1e6):
            dev.fail_next_burst = False
            return dev._ack(False, arguments)
        record, duration_s = self.generate(adc, channel, park, pattern, lag_m, lag_l, fcd)
        chunks = v2_protocol.encode_record(record)
        new = self._timing_firmware()
        info = ("# capv2 layout=%d run=0x%X adc=%d channel=%d park=%d pattern=%d lag_m_ns=%d %s=%d "
                "guard_ns=%d fcd_ns=%d spi_clock_hz=%d frames=%d chunks=%d frames_per_chunk=%d "
                "max_pause_cycles=%d long_waits=%d" % (
                    v2_protocol.LAYOUT, record.run_id, adc, channel, park, pattern, lag_m,
                    "lag_l_ns" if new else "lag_e_ns", lag_l,
                    record.guard_ns, fcd, hz, record.n_frames, len(chunks) - 1, record.frames_per_chunk,
                    record.max_pause_cycles, record.long_wait_frames))
        if new:
            clock = self.lpspi()
            cycles, intervals, release = self.last_batch
            info += (" ccr=0x%X lpspi_src_hz=%d pattern_cycles_hi=%d pattern_cycles_lo=%d pattern_intervals=%d "
                     "release_ts=%d" % (clock.sckdiv | (clock.dbt << 8) | (clock.pcssck << 16), cfg.v2_lpspi_src_hz,
                                        cycles >> 32, cycles & 0xFFFFFFFF, intervals, release))
        if cfg.v2_block_until_cancel:
            deadline = None                                     # TEST HOOK: runs until a byte arrives
        elif isinstance(dev.clock, VirtualClock):
            deadline = 0.0
        else:
            deadline = time.monotonic() + min(duration_s, cfg.v2_real_time_cap_s)
        self.pending = (deadline, info, arguments, chunks)
        self.service()

    # ----------------------------------------------------------------------------- physics
    def generate(self, adc: int, channel: int, park: int, pattern: int, lag_m_ns: int, lag_l_ns: int,
                 fcd_ns: int):
        dev = self.device
        cfg = dev.config
        rng = dev._rng
        hz_cmd = dev.spi_clock_hz
        hz = protocol.actual_spi_hz(hz_cmd)
        guard = v2_protocol.mandatory_guard_ns(hz_cmd, fcd_ns)
        n = park + pattern
        base_s = 16.0 / hz + (guard + cfg.overhead_ns) * 1e-9
        delta = self.true_delta_mux_s()
        long_l = guard + lag_l_ns > v2_protocol.LONG_WAIT_NS
        long_m = guard + lag_m_ns > v2_protocol.LONG_WAIT_NS

        # Period after every frame (the CS-high wait follows the MUX state after the frame).
        periods = np.full(n, base_s)
        f = np.arange(n) - park
        pattern_mask = f >= 0
        connected_wait = pattern_mask & (f % 2 == 1)
        periods[pattern_mask & ~connected_wait] += lag_l_ns * 1e-9
        periods[connected_wait] += lag_m_ns * 1e-9
        periods += np.abs(rng.normal(0.0, cfg.frame_jitter_ns * 1e-9, n))
        long_wait = (pattern_mask & ~connected_wait & long_l) | (connected_wait & long_m)
        periods[long_wait] += rng.uniform(0.0, cfg.v2_long_wait_overrun_ns * 1e-9, int(long_wait.sum()))
        # Interrupt pauses at masked-block boundaries: only after a frame whose wait is disconnected.
        pauses = np.zeros(n)
        masked = 0.0
        block = v2_protocol.BLOCK_US * 1e-6
        for i in range(n):
            if long_wait[i]:
                masked = 0.0
                continue
            masked += periods[i]
            boundary_ok = (not pattern_mask[i]) or (not connected_wait[i])
            if masked >= block and boundary_ok:
                pauses[i] = rng.uniform(*cfg.v2_pause_us) * 1e-6
                masked = 0.0
        periods = periods + pauses
        t = np.concatenate(([0.0], np.cumsum(periods[:-1])))

        k = key(adc, channel)
        c_pz, c_d = dev.c_sensor[k], dev.c_d(adc)
        c_tot = c_pz + c_d
        gamma = c_pz / c_tot
        r_m, r_l = dev.r_actual[k], cfg.v2_r_l_ohm
        r_eff = r_l * r_m / (r_l + r_m)
        v_r = dev._v_d()
        leak_target = cfg.off_target_v
        v_th = (cfg.vmid * r_l + leak_target * r_m) / (r_l + r_m)
        tau_c, tau_l = r_eff * c_tot, r_l * c_pz
        v_s = dev._sensor_voltage_now(k)
        node, connected = v_r, False
        sensor_cmd = pattern_mask & (f % 2 == 0)

        volts = np.empty(n)
        tags = np.empty(n, dtype=np.int64)
        for i in range(n):
            volts[i] = node
            tags[i] = channel if connected else protocol.VMID_CHANNEL
            want = bool(sensor_cmd[i - 1]) if i >= 1 else False
            early = cfg.mux_opens_at_cs and connected and not want
            first = 0.0 if early else delta
            # Evolve to the switch instant.
            if connected and not early:
                node = v_th + (node - v_th) * math.exp(-first / tau_c)
                v_s = node
            elif not connected:
                v_s = leak_target + (v_s - leak_target) * math.exp(-first / tau_l)
            if want and not connected:
                node = gamma * v_s + (1.0 - gamma) * v_r + cfg.v2_injection_v
            elif connected and not want:
                v_s = node
                node = v_r
            connected = want
            rest = periods[i] - first
            if connected:
                node = v_th + (node - v_th) * math.exp(-rest / tau_c)
                v_s = node
            else:
                v_s = leak_target + (v_s - leak_target) * math.exp(-rest / tau_l)
                node = v_r
        if cfg.display_slow_settling_lsb:
            if cfg.display_slow_tau_s<=0:raise ValueError('Slow settling time constant must be positive')
            elapsed=np.r_[0.,np.cumsum(periods[:-1])]
            slow=cfg.display_slow_settling_lsb*cfg.vref/4096*np.exp(-elapsed/cfg.display_slow_tau_s)
            volts=volts+np.where(tags!=15,slow,0.)
        codes = dev._adc_noise_code(volts)
        words = ((tags << 12) | codes).astype(np.uint16)

        start = cfg.v2_timestamp_start if cfg.v2_timestamp_start is not None else int(rng.integers(0, 1 << 32))
        cycles = np.rint(t * cfg.cpu_hz).astype(np.int64)
        stamps = ((cycles + int(start)) & 0xFFFFFFFF).astype(np.uint32)
        duration = float(t[-1] + periods[-1])
        dev._sensor_state[k] = (v_s, dev.clock.now() + duration)
        dev.parked = True
        dev.last_adc = adc
        dev.bursts_served += 1
        self.counter += 1

        deltas = np.diff(cycles)
        # Independent pattern duration (counter read just before each CS fall, a few cycles of
        # read-point jitter) from the first pattern frame to the first release frame, and the
        # release frame's timestamp.
        t_release = float(t[-1] + periods[-1])
        jitter = rng.integers(-2, 3, 2)
        batch = int(round((t_release - t[park]) * cfg.cpu_hz)) + int(jitter[1] - jitter[0]) + cfg.v2_batch_fault_cycles
        intervals = pattern
        if cfg.v2_drop_interval and pattern > 1:
            batch -= int(round(periods[park] * cfg.cpu_hz))
            intervals -= 1
        release_ts = (int(round(t_release * cfg.cpu_hz)) + int(start)) & 0xFFFFFFFF
        self.last_batch = (max(batch, 0), intervals, release_ts)
        record = v2_protocol.V2Record(
            run_id=(dev.boot_id * 2654435761 + self.counter * 40503) & 0xFFFFFFFF or 1,
            adc=adc, channel=channel, flags=0, cpu_hz=cfg.cpu_hz, spi_clock_hz=hz_cmd,
            first_clock_delay_ns=fcd_ns, guard_ns=guard, lag_m_ns=lag_m_ns, lag_l_ns=lag_l_ns,
            boot_id=dev.boot_id, park_frames=park, pattern_frames=pattern, words=words, timestamps=stamps)
        tag_errors = int(np.count_nonzero(record.tags != record.expected_tags()))
        record.tag_errors = tag_errors
        f_before = f[:-1]
        l_sel = f_before >= 0
        l_sel &= f_before % 2 == 0
        m_sel = (f_before >= 0) & (f_before % 2 == 1)
        record.l_min_cycles = int(deltas[l_sel].min()) if l_sel.any() else 0
        record.l_max_cycles = int(deltas[l_sel].max()) if l_sel.any() else 0
        record.m_min_cycles = int(deltas[m_sel].min()) if m_sel.any() else 0
        record.m_max_cycles = int(deltas[m_sel].max()) if m_sel.any() else 0
        record.max_pause_cycles = int(round(pauses.max() * cfg.cpu_hz)) if pauses.any() else 0
        record.long_wait_frames = int(long_wait.sum())
        flags = 0
        min_ns = deltas.min() * 1e9 / cfg.cpu_hz if len(deltas) else 1e9
        clock_ns = 1e9 // hz_cmd
        if min_ns < 1000:
            flags |= v2_protocol.FLAG_PERIOD_TOO_SHORT
        if min_ns < fcd_ns + 13 * clock_ns + 325:
            flags |= v2_protocol.FLAG_ACQUISITION_SHORT
        if tag_errors:
            flags |= v2_protocol.FLAG_TAG_ERRORS
        if record.long_wait_frames:
            flags |= v2_protocol.FLAG_LONG_WAITS
        if record.max_pause_cycles:
            flags |= v2_protocol.FLAG_BLOCK_PAUSES
        record.flags = flags
        return record, duration

    def truth(self, adc: int, channel: int) -> dict:
        """Ground truth of the v2 quantities (tests)."""
        dev = self.device
        k = key(adc, channel)
        return {"c_pz_f": dev.c_sensor[k], "c_d_f": dev.c_d(adc), "r_m_ohm": dev.r_actual[k],
                "r_l_ohm": dev.config.v2_r_l_ohm, "v_vmid": dev._v_d()}
