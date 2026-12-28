"""Scope Test (TestBoard_7953, CapTest firmware 1.10.0 `capscope`): one channel under three
switching patterns, the ADC samples of every frame, and V_inf, the settled baseline: the
median (and standard deviation, the noise level) of a group of samples taken after the same
pattern has run for the V_inf time.

Widget-free: the GUI tab (`scope_test_panel.py`) and the tests use it.

Scenarios (every burst starts parked on Vmid, input 15):
  0  Vmid only: every frame commands input 15.
  1  Channel held: every frame commands the channel.
  2  Channel with Vmid between samples: channel, Vmid, channel, ...

Sample times: the word of frame j is sampled at the CS fall of frame j; t = 0 is the CS fall of
the first burst frame. The mux follows a command one frame late (it selects about 175 ns into
the next frame), so frames 0 and 1 are still Vmid readings.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from . import protocol
from . import settings as settings_module

VMID_CHANNEL = protocol.VMID_CHANNEL
MIN_SPI_HZ = 100_000                  # requests below 933.85 kHz run at 933.85 kHz (protocol.actual_spi_hz)
MAX_SPI_HZ = 20_000_000
MAX_LAG_US = protocol.SCOPE_MAX_GAP_NS / 1000.0          # 1000 us (firmware 1.10.0)
LONG_LAG_US = protocol.SCOPE_LONG_LAG_NS / 1000.0        # above 100 us: long-lag mode
MAX_VINF_S = protocol.MAX_SETTLE_US / 1e6
MAX_PARK_US = 10_000
MAX_CRITICAL_US = 20_000              # interrupts masked for the park and the burst (lag <= 100 us)
DEFAULT_WARMUP_FRAMES = 20            # minimum Vmid park frames before the pattern (1.10.0)
MIN_WARMUP_FRAMES = protocol.MIN_WARMUP_FRAMES
MAX_WARMUP_FRAMES = protocol.MAX_WARMUP_FRAMES
FRAME_OVERHEAD_NS = 580               # per-frame overhead beyond 16 clocks + lag (board: 1380 ns at 20 MHz, lag 0.2 us)
DEFAULT_VINF_SAMPLES = 256          # samples of the measured input in the baseline group
MIN_VINF_SAMPLES = 8
MAX_VINF_SAMPLES = 1024
COUNTDOWN_S = 3
SUBFOLDER = "GUI_Scope_Tests"


@dataclass(frozen=True)
class Scenario:
    mode: int
    slug: str
    title: str
    detail: str


SCENARIOS: Dict[int, Scenario] = {
    0: Scenario(0, "vmid-only", "1. Vmid only",
                "Only input 15 (Vmid) is commanded; no other channel is selected."),
    1: Scenario(1, "channel-held", "2. Channel held",
                "The channel is commanded every frame; no switch back to Vmid during the burst."),
    2: Scenario(2, "vmid-switch", "3. Channel with Vmid between samples",
                "Channel, Vmid, channel, ... (one Vmid frame between channel samples)."),
}


class ScopeTestError(Exception):
    pass


# ------------------------------------------------------------------------------ setup / plan

@dataclass
class ScopeTestSetup:
    adc: int = 2
    channel: int = 5
    spi_hz: int = 20_000_000
    lag_us: float = 0.2
    length: float = 2.0
    length_unit: str = "ms"           # "ms" | "samples" (samples of the measured input)
    vinf_s: float = 5.0
    park_us: int = 1000
    vinf_samples: int = DEFAULT_VINF_SAMPLES
    first_clock_delay_ns: int = 25
    warmup_frames: int = DEFAULT_WARMUP_FRAMES

    @property
    def gap_ns(self) -> int:
        return int(round(self.lag_us * 1000.0))

    @property
    def actual_spi_hz(self) -> float:
        """The SPI clock the board runs for the requested one (Teensy LPSPI divider)."""
        return protocol.actual_spi_hz(self.spi_hz)

    @property
    def command_spi_hz(self) -> int:
        """The value sent to the firmware: it selects the same divider and makes the firmware's
        nominal period that of the real clock."""
        return protocol.spi_command_hz(self.spi_hz)

    @property
    def long_lag(self) -> bool:
        """Lag above 100 us: interrupts run during each lag wait, no 20 ms masked limit."""
        return self.gap_ns > protocol.SCOPE_LONG_LAG_NS

    @property
    def nominal_period_ns(self) -> int:
        """The firmware's nominal frame period (16 clocks + lag), used for its limits."""
        return int(16_000_000_000 // self.command_spi_hz) + self.gap_ns

    @property
    def park_effective_us(self) -> float:
        """The park lasts park_us and at least warmup_frames frames."""
        return max(float(self.park_us), self.warmup_frames * self.nominal_period_ns / 1000.0)

    @property
    def expected_period_s(self) -> float:
        """The period the board actually runs, about 100 ns above the nominal one."""
        return (self.nominal_period_ns + FRAME_OVERHEAD_NS) * 1e-9


@dataclass
class ScopePlan:
    mode: int
    commands: int                     # burst frame commands sent to the firmware
    channel_samples: int              # samples of the measured input inside the burst
    duration_s: float                 # expected burst duration (commands + 2 frames)
    period_s: float
    channel_rate_hz: float
    ok: bool
    notes: List[str] = field(default_factory=list)
    tail_frames: int = 0              # frames of the baseline group (2 per sample in scenario 3)
    vinf_samples: int = 0             # samples of the measured input in the baseline group

    @property
    def scenario(self) -> Scenario:
        return SCENARIOS[self.mode]


def input_for(setup: ScopeTestSetup, mode: int) -> int:
    """The input the scenario measures."""
    return VMID_CHANNEL if mode == 0 else int(setup.channel)


def validate_setup(setup: ScopeTestSetup) -> List[str]:
    """Problems that make every scenario impossible (empty when the setup can run)."""
    problems = []
    if not MIN_SPI_HZ <= setup.spi_hz <= MAX_SPI_HZ:
        problems.append("SPI clock must be 100 kHz - 20 MHz.")
        return problems
    if not 0 <= setup.lag_us <= MAX_LAG_US:
        problems.append("Lag must be 0 - %g us." % MAX_LAG_US)
    if not 0 <= setup.vinf_s <= MAX_VINF_S:
        problems.append("V_inf time must be 0 - %g s." % MAX_VINF_S)
    if not 0 <= setup.park_us <= MAX_PARK_US:
        problems.append("Park time must be 0 - %d us." % MAX_PARK_US)
    if not MIN_WARMUP_FRAMES <= setup.warmup_frames <= MAX_WARMUP_FRAMES:
        problems.append("Warmup must be %d - %d Vmid frames." % (MIN_WARMUP_FRAMES, MAX_WARMUP_FRAMES))
    if not MIN_VINF_SAMPLES <= setup.vinf_samples <= MAX_VINF_SAMPLES:
        problems.append("V_inf samples must be %d - %d." % (MIN_VINF_SAMPLES, MAX_VINF_SAMPLES))
    if setup.adc not in settings_module.ADC_NUMBERS or setup.channel not in settings_module.routed_channels(setup.adc):
        problems.append("ADC %s channel %s is not a routed input." % (setup.adc, setup.channel))
    clock_ns = 1e9 / setup.command_spi_hz
    period = setup.nominal_period_ns
    if period < 1000:
        problems.append("Frame period %.0f ns is below the 1 us minimum: raise the lag to at least %.3f us."
                        % (period, (1000 - 16 * clock_ns) / 1000.0))
    elif period < setup.first_clock_delay_ns + 13 * clock_ns + 325:
        problems.append("Acquisition time below 325 ns: raise the lag.")
    return problems


def plan_scenario(setup: ScopeTestSetup, mode: int) -> ScopePlan:
    """Convert the burst length into firmware commands and apply the firmware limits."""
    period = setup.expected_period_s
    per_sample = 2 if mode == 2 else 1
    notes: List[str] = []
    problems = validate_setup(setup)
    actual = setup.actual_spi_hz
    if abs(actual - setup.spi_hz) > 1e-3 * setup.spi_hz:
        notes.append("SPI clock: %s requested, %s runs (240 MHz / %d, the Teensy SPI divider%s)." % (
            format_hz(setup.spi_hz), format_hz(actual), protocol.spi_divider(setup.spi_hz),
            "; 933.85 kHz is the lowest" if protocol.spi_divider(setup.spi_hz) == protocol.LPSPI_MAX_DIVIDER else ""))
    if setup.long_lag:
        notes.append("Lag above %g us: long-lag mode. Interrupts run during each lag wait, and the 20 ms "
                     "masked-time limits do not apply." % LONG_LAG_US)
    if setup.length_unit == "samples":
        commands = int(round(setup.length)) * per_sample
    else:
        commands = int(setup.length * 1e-3 / period)
    # The baseline group runs in one masked block with the 5 ms pre-roll (20 ms in all), and it shares
    # the 2050-frame packet with the burst. In long-lag mode only the packet limits apply.
    vinf_samples = int(setup.vinf_samples)
    if setup.long_lag:
        tail_limit = protocol.MAX_SAMPLES - 8
    else:
        tail_limit = int((MAX_CRITICAL_US - protocol.SCOPE_BATCH_US) * 1000 // max(setup.nominal_period_ns, 1)) - 12
    if vinf_samples * per_sample > tail_limit:
        reduced = max(tail_limit // per_sample, 1)
        notes.append("V_inf samples reduced from %d to %d: the group and its 5 ms pre-roll must fit in "
                     "20 ms with interrupts masked." % (vinf_samples, reduced))
        vinf_samples = reduced
    tail_frames = vinf_samples * per_sample
    limit_frames = protocol.MAX_SAMPLES - tail_frames                  # commands + 2 + tail <= 2050
    if setup.long_lag:
        limit_time = limit_frames
    else:
        limit_time = int((MAX_CRITICAL_US - setup.park_effective_us) * 1000 // max(setup.nominal_period_ns, 1)) - 12
    limit = min(limit_frames, limit_time)
    if commands > limit:
        why = ("2048 frames per packet (with the %d V_inf frames)" % tail_frames if limit == limit_frames
               else "20 ms with interrupts masked (park and warmup included)")
        notes.append("Reduced from %d to %d frames: firmware limit of %s." % (commands, limit, why))
        commands = limit
    if mode == 2 and commands % 2:
        commands -= 1
    if commands < 8:
        notes.append("At least 8 frames are needed (%d requested)." % max(commands, 0))
        commands = 8
    if commands > limit:
        problems.append("The park time leaves no room for a burst.")
    channel_samples = commands // per_sample
    rate = 1.0 / (period * per_sample)
    return ScopePlan(mode, commands, channel_samples, (commands + protocol.LEAD_FRAMES) * period,
                     period, rate, not problems, problems + notes, tail_frames, vinf_samples)


# ------------------------------------------------------------------- scope recommendations

def _nice_125(value: float) -> float:
    """Smallest 1-2-5 step >= value."""
    if value <= 0:
        return 1e-9
    exponent = math.floor(math.log10(value))
    for mantissa in (1, 2, 5, 10):
        step = mantissa * 10 ** exponent
        if step >= value * (1 - 1e-9):
            return step
    return 10 ** (exponent + 1)


def format_hz(hz: float) -> str:
    hz = float(hz)
    if hz >= 1e6:
        return "%g MHz" % round(hz / 1e6, 4)
    return "%g kHz" % round(hz / 1e3, 2)


def format_time(seconds: float) -> str:
    seconds = float(seconds)
    for unit, scale in (("s", 1.0), ("ms", 1e-3), ("us", 1e-6), ("ns", 1e-9)):
        if abs(seconds) >= scale or unit == "ns":
            return "%g %s" % (round(seconds / scale, 3), unit)
    return "%g s" % seconds


def scope_recommendations(setup: ScopeTestSetup, plan: ScopePlan) -> Dict[str, str]:
    """Rigol DHO800-class settings for one scenario (also stored in the run's metadata)."""
    window = plan.duration_s * 1.2
    per_div = _nice_125(window / 10.0)
    depth_points = 10 * per_div * 625e6          # 625 MSa/s: the DHO800 rate with two channels on
    depth_value, depth = next(((points, label) for points, label in (
        (1e3, "1k"), (1e4, "10k"), (1e5, "100k"), (1e6, "1M"), (1e7, "10M"), (2.5e7, "25M"))
        if points >= depth_points), (2.5e7, "25M"))
    rate = min(625e6, depth_value / (10 * per_div))
    rec = {
        "probe": "CH1: 10x probe on the MXO node / OPA365 output of ADC%d, short ground spring to board "
                 "ground next to the ADC. Optional CH2: 10x probe on CS of ADC%d." % (setup.adc, setup.adc),
        "timebase": "%s/div (burst %s, window %s)" % (format_time(per_div), format_time(plan.duration_s),
                                                       format_time(10 * per_div)),
        "horizontal_position": "Put the trigger one division from the left edge (horizontal delay "
                               "+%s)." % format_time(4 * per_div),
        "acquisition": "Normal acquisition, memory depth %s or more (about %s sample rate); "
                       "bandwidth limit off." % (depth, "%g MSa/s" % round(rate / 1e6, 1)),
        "coupling": "DC coupling on every channel.",
        "csv_export": "Storage > Save > type CSV, source CH1 (and CH2), data 'Displayed'; copy the file "
                      "to the PC and use 'Import scope CSV' here.",
    }
    if plan.mode == 0:
        rec["vertical"] = ("CH1 10 mV/div, offset -1.25 V (Vmid in the middle). The node stays near "
                           "Vmid; frame-locked steps are a few mV.")
        rec["trigger"] = ("Edge, CH2 (CS) falling, Single. The first CS edge is the start of the "
                          "%d us park: add the park time to the horizontal delay. Without a CS probe: "
                          "CH1 edge either slope at Vmid + 5 mV." % round(setup.park_effective_us))
    else:
        rec["vertical"] = ("Overview: CH1 200 mV/div, offset -0.7 V (0 - 1.4 V on screen). Detail of the "
                           "per-frame steps: 10-20 mV/div with the offset at the level of interest.")
        rec["trigger"] = ("Edge, CH1 falling, level 1.00 V, Single (the node falls from Vmid 1.25 V "
                          "to the sensor's voltage at the connection). If the sensor is still charged "
                          "(start within 0.2 V of Vmid) trigger on CS (CH2) falling and add the "
                          "%d us park to the horizontal delay." % round(setup.park_effective_us))
    rec["vinf"] = ("V_inf: after the burst the same pattern keeps running for %g s (in 5 ms batches with "
                   "short pauses between them; the last 5 ms run without a pause), then %d samples of the input "
                   "are recorded; "
                   "V_inf is their median and the noise their standard deviation. On the scope, read the "
                   "settled level near the end of that time (Average or cursor at 500 ms/div, Roll or "
                   "Auto mode; the frames make it a band, not a line)." % (setup.vinf_s, plan.vinf_samples))
    return rec


def instructions_text(setup: ScopeTestSetup, plans: List[ScopePlan]) -> str:
    """Plain-text step list for the GUI."""
    lines = [
        "1. Connect the probe(s): see 'probe' below. Close any other program that uses the COM port.",
        "2. Set the scope as recommended for the first scenario and press SINGLE.",
        "3. Press Start. Each scenario starts after a %d s countdown; re-arm SINGLE (and adjust the "
        "trigger) during the countdown of the next scenario." % COUNTDOWN_S,
        "4. After each capture save the scope CSV, then 'Import scope CSV' with that scenario shown.",
        "",
    ]
    for plan in plans:
        rec = scope_recommendations(setup, plan)
        lines.append("%s  (%d frames, %s, channel rate %.1f kSa/s)" % (
            plan.scenario.title, plan.commands, format_time(plan.duration_s), plan.channel_rate_hz / 1e3))
        for name in ("timebase", "vertical", "trigger"):
            lines.append("   %s: %s" % (name, rec[name]))
        lines.append("")
    if plans:
        rec = scope_recommendations(setup, plans[0])
        for name in ("probe", "horizontal_position", "acquisition", "coupling", "vinf", "csv_export"):
            lines.append("%s: %s" % (name, rec[name]))
    return "\n".join(lines)


# ------------------------------------------------------------------------------------- run

@dataclass
class ScopeRun:
    setup: ScopeTestSetup
    plan: ScopePlan
    scope: protocol.ScopeBurst
    packet: bytes
    info_line: str
    started: datetime
    board_id: str
    vref: float
    firmware_version: str = ""
    paths: Dict[str, str] = field(default_factory=dict)
    r_bias_ohm: Optional[float] = None   # bias resistor on the ADC's MUX output node (settings table)

    array_labels: dict = field(default_factory=lambda: {"1": None, "2": None})

    # -- derived arrays (burst frames only unless named tail)
    @property
    def mode(self) -> int:
        return self.plan.mode

    @property
    def scenario(self) -> Scenario:
        return SCENARIOS[self.mode]

    @property
    def measured_input(self) -> int:
        return input_for(self.setup, self.mode)

    @property
    def burst(self) -> protocol.BurstData:
        return self.scope.burst

    @property
    def n_burst_frames(self) -> int:
        return self.scope.tail_offset

    def _volts(self, codes: np.ndarray) -> np.ndarray:
        return codes.astype(np.float64) / 4096.0 * self.vref

    @property
    def times_s(self) -> np.ndarray:
        stamps = self.burst.timestamps[:self.n_burst_frames]
        return protocol.timestamps_to_seconds(stamps, self.burst.cpu_hz)

    @property
    def volts(self) -> np.ndarray:
        return self._volts(self.burst.codes[:self.n_burst_frames])

    @property
    def tags(self) -> np.ndarray:
        return self.burst.tags[:self.n_burst_frames]

    @property
    def is_measured(self) -> np.ndarray:
        """Frames whose word is a sample of the measured input."""
        return self.tags == self.measured_input

    @property
    def channel_times_s(self) -> np.ndarray:
        return self.times_s[self.is_measured]

    @property
    def channel_volts(self) -> np.ndarray:
        return self.volts[self.is_measured]

    @property
    def diffs_v(self) -> np.ndarray:
        """Difference between adjacent samples of the measured input (later minus earlier),
        at the time of the later sample."""
        return np.diff(self.channel_volts)

    @property
    def diff_times_s(self) -> np.ndarray:
        return self.channel_times_s[1:]

    @property
    def tail_volts(self) -> np.ndarray:
        return self._volts(self.burst.codes[self.n_burst_frames:])

    @property
    def tail_tags(self) -> np.ndarray:
        return self.burst.tags[self.n_burst_frames:]

    @property
    def tail_times_s(self) -> np.ndarray:
        """Tail sample times from the first tail frame."""
        stamps = self.burst.timestamps[self.n_burst_frames:]
        return protocol.timestamps_to_seconds(stamps, self.burst.cpu_hz) if len(stamps) else np.zeros(0)

    @property
    def tail_is_measured(self) -> np.ndarray:
        return self.tail_tags == self.measured_input

    @property
    def vinf_times_s(self) -> np.ndarray:
        return self.tail_times_s[self.tail_is_measured]

    @property
    def vinf_samples_v(self) -> np.ndarray:
        """The baseline group: samples of the measured input after the settling run."""
        return self.tail_volts[self.tail_is_measured]

    @property
    def vinf_v(self) -> float:
        """V_inf: the median of the baseline group (1.8.0 files: the first sample after the hold)."""
        if self.scope.legacy_hold:
            return float(self.tail_volts[0])
        values = self.vinf_samples_v
        return float(np.median(values)) if len(values) else float("nan")

    @property
    def vinf_sd_v(self) -> float:
        """Standard deviation of the baseline group (the noise level)."""
        if self.scope.legacy_hold:
            return float("nan")
        values = self.vinf_samples_v
        return float(np.std(values, ddof=1)) if len(values) > 1 else float("nan")

    @property
    def vinf_drift_v(self) -> float:
        """Change across the baseline group from a straight-line fit (near 0 when settled)."""
        t, v = self.vinf_times_s, self.vinf_samples_v
        if len(v) < 3 or np.ptp(t) <= 0:
            return float("nan")
        return float(np.polyfit(t, v, 1)[0] * np.ptp(t))

    def tail_vmid_stats(self) -> Optional[Tuple[float, float]]:
        """(median, sd) of the Vmid readings in the baseline group (scenario 3 only)."""
        if self.mode != 2:
            return None
        values = self.tail_volts[self.tail_tags == VMID_CHANNEL]
        if len(values) < 2:
            return None
        return float(np.median(values)), float(np.std(values, ddof=1))

    @property
    def measured_period_s(self) -> float:
        times = self.times_s
        return float(np.mean(np.diff(times))) if len(times) > 1 else float("nan")

    def metadata(self) -> Dict[str, object]:
        b = self.burst
        per_sample = 2 if self.mode == 2 else 1
        period = self.measured_period_s
        times = self.times_s
        flags = [name for name, bit in (
            ("PERIOD_TOO_SHORT", protocol.FLAG_PERIOD_TOO_SHORT),
            ("ACQUISITION_SHORT", protocol.FLAG_ACQUISITION_SHORT),
            ("INCOMPLETE", protocol.FLAG_INCOMPLETE), ("TAG_ERRORS", protocol.FLAG_TAG_ERRORS),
            ("ALTERNATE", protocol.FLAG_ALTERNATE), ("SCOPE", protocol.FLAG_SCOPE)) if b.flags & bit]
        return {
            "date_time": self.started.isoformat(timespec="seconds"),
            "board": self.board_id,
            **({"array_labels": self.array_labels} if self.board_id == "TestBoard_7953" else {}),
            "scenario": self.scenario.title,
            "scenario_slug": self.scenario.slug,
            "mode": self.mode,
            "adc": self.setup.adc,
            "channel": self.measured_input,
            "channel_requested": self.setup.channel,
            "vmid_between_samples": self.mode == 2,
            # The clock that ran (240 MHz / divider); the packet carries the value sent.
            "spi_clock_hz": round(protocol.actual_spi_hz(b.spi_clock_hz), 1),
            "spi_clock_requested_hz": self.setup.spi_hz,
            "spi_clock_sent_hz": b.spi_clock_hz,
            "spi_divider": protocol.spi_divider(b.spi_clock_hz),
            "lag_us": b.gap_ns / 1000.0,
            "long_lag": bool(self.scope.long_lag or b.gap_ns > protocol.SCOPE_LONG_LAG_NS),
            "first_clock_delay_ns": b.first_clock_delay_ns,
            "park_us": b.park_us,
            "warmup_frames": self.scope.warmup_frames or None,
            "park_frames": int(b.park_frames),
            "frame_period_nominal_ns": self.setup.nominal_period_ns,
            "frame_period_measured_ns": period * 1e9,
            "channel_sample_rate_nominal_hz": 1.0 / (self.setup.expected_period_s * per_sample),
            "channel_sample_rate_measured_hz": 1.0 / (period * per_sample) if period > 0 else float("nan"),
            "test_length_ms": float(times[-1] - times[0]) * 1e3 if len(times) else 0.0,
            "num_samples": int(np.count_nonzero(self.is_measured)),
            "num_frames": int(self.n_burst_frames),
            "commands": self.scope.commands,
            "length_requested": "%g %s" % (self.setup.length, self.setup.length_unit),
            "vinf_method": ("legacy 1.8.0: first sample after a hold with no frames" if self.scope.legacy_hold
                            else "median of the baseline group after the pattern ran for the V_inf time"),
            "vinf_requested_s": self.setup.vinf_s,
            "vinf_settle_actual_s": self.scope.settle_s,
            "vinf_settle_frames": self.scope.settle_frames,
            "vinf_preroll_frames": self.scope.preroll_frames,
            "vinf_preroll_ms": self.scope.preroll_cycles / float(b.cpu_hz) * 1e3,
            "settle_pause_max_us": self.scope.pause_max_cycles / float(b.cpu_hz) * 1e6,
            "vinf_v": self.vinf_v,
            "vinf_sd_v": self.vinf_sd_v,
            "vinf_sd_lsb": self.vinf_sd_v / (self.vref / 4096.0) if self.vinf_sd_v == self.vinf_sd_v else float("nan"),
            "vinf_n": int(len(self.vinf_samples_v)),
            "vinf_min_v": float(np.min(self.vinf_samples_v)) if len(self.vinf_samples_v) else float("nan"),
            "vinf_max_v": float(np.max(self.vinf_samples_v)) if len(self.vinf_samples_v) else float("nan"),
            "vinf_drift_v": self.vinf_drift_v,
            "vinf_group_ms": float(np.ptp(self.vinf_times_s)) * 1e3 if len(self.vinf_times_s) else 0.0,
            **({"vinf_vmid_v": self.tail_vmid_stats()[0], "vinf_vmid_sd_v": self.tail_vmid_stats()[1]}
               if self.tail_vmid_stats() else {}),
            "vmid_park_v": [float(v) for v in self._volts((b.vmid_words & 0x0FFF).astype(np.int64))],
            "vref_v": self.vref,
            "r_bias_ohm": self.r_bias_ohm,
            "r_bias_source": "CapTest settings R_bias table (ADC %d, channel %d)" % (
                self.setup.adc, self.setup.channel) if self.r_bias_ohm else "not recorded",
            "flags": flags,
            "tag_errors": b.tag_errors,
            "firmware_version": self.firmware_version,
            "boot_id": "0x%X" % b.boot_id,
            "scope_recommendations": scope_recommendations(self.setup, self.plan),
            "plan_notes": list(self.plan.notes),
        }

    def summary(self) -> str:
        md = self.metadata()
        diffs = self.diffs_v
        bias = ("  R_bias %g kOhm" % (self.r_bias_ohm / 1e3)) if self.r_bias_ohm else ""
        return ("%s  ADC%d:%d%s  SPI %g MHz  lag %g us  %d samples in %.3f ms  (%.1f kSa/s)  "
                "first %.4f V  last %.4f V  max |step| %.1f mV  V_inf %.4f V (median of %d, SD %.2f mV) "
                "after %.3f s"
                % (self.scenario.title, md["adc"], md["channel"], bias, md["spi_clock_hz"] / 1e6, md["lag_us"],
                   md["num_samples"], md["test_length_ms"], md["channel_sample_rate_measured_hz"] / 1e3,
                   self.channel_volts[0] if len(self.channel_volts) else float("nan"),
                   self.channel_volts[-1] if len(self.channel_volts) else float("nan"),
                   float(np.max(np.abs(diffs))) * 1e3 if len(diffs) else 0.0,
                   self.vinf_v, len(self.vinf_samples_v), self.vinf_sd_v * 1e3, self.scope.settle_s))


def firmware_version_tuple(text: str) -> Tuple[int, ...]:
    try:
        return tuple(int(part) for part in str(text).split(".")[:3])
    except ValueError:
        return (0,)


def run_scenario(client, setup: ScopeTestSetup, mode: int, *, board_id: str, vref: float,
                 r_bias_ohm: Optional[float] = None, restore_spi_hz: Optional[int] = None, should_stop: Callable[[], bool] = lambda: False,
                 log: Callable[[str], None] = lambda text: None) -> ScopeRun:
    """Run one scenario on the board: SPI clock, capscope, and the SPI clock restored."""
    plan = plan_scenario(setup, mode)
    if not plan.ok:
        raise ScopeTestError("; ".join(plan.notes))
    status = client.status()
    if firmware_version_tuple(status.version) < protocol.SCOPE_MIN_FIRMWARE:
        raise ScopeTestError("the scope test needs CapTest firmware %s or newer (the board runs %s); "
                             "press 'Flash test firmware'"
                             % (".".join(str(p) for p in protocol.SCOPE_MIN_FIRMWARE), status.version))
    started = datetime.now()
    if not client.set_spi_clock(setup.command_spi_hz):
        raise ScopeTestError("the firmware rejected SPI clock %d Hz" % setup.command_spi_hz)
    try:
        log("Scope test %s: ADC%d input %d, %d frames, SPI %s (requested %s), lag %g us%s, warmup %d Vmid "
            "frames, V_inf after %g s (median of %d samples)"
            % (plan.scenario.title, setup.adc, input_for(setup, mode), plan.commands, format_hz(setup.actual_spi_hz),
               format_hz(setup.spi_hz), setup.lag_us, " (long-lag mode)" if setup.long_lag else "",
               setup.warmup_frames, setup.vinf_s, plan.vinf_samples))
        scope, packet, info = client.scope_burst(
            setup.adc, mode, input_for(setup, mode), plan.commands, setup.park_us, setup.gap_ns,
            int(round(setup.vinf_s * 1e6)), plan.tail_frames, setup.first_clock_delay_ns,
            should_cancel=should_stop, warmup_frames=setup.warmup_frames)
    finally:
        if restore_spi_hz:
            try:
                client.set_spi_clock(int(restore_spi_hz))
            except Exception as exc:  # the scope result (or its error) matters more
                log("Could not restore SPI clock %d Hz: %s" % (restore_spi_hz, exc))
    run = ScopeRun(setup, plan, scope, packet, info, started, board_id, vref, status.version,
                   r_bias_ohm=r_bias_ohm)
    log(run.summary())
    return run


# ----------------------------------------------------------------------------------- files

def output_dir(board_id: str, when: datetime) -> Path:
    path = settings_module.results_dir(board_id) / SUBFOLDER / when.strftime("%Y-%m-%d")
    path.mkdir(parents=True, exist_ok=True)
    return path


def base_name(run: ScopeRun) -> str:
    md = run.metadata()
    # No dots in the name ('lag0p2us'), so the extension is always the part after the last dot.
    return ("%s_%s_A%dCH%d_spi%gkHz_lag%gus" % (
        run.started.strftime("%Y-%m-%d_%H%M%S"), run.scenario.slug, md["adc"], md["channel"],
        round(md["spi_clock_hz"] / 1e3, 3), round(md["lag_us"], 3))).replace(".", "p")


def samples_csv_text(run: ScopeRun) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["frame", "t_us", "input", "measured_input", "code", "volts", "diff_v"])
    measured = run.is_measured
    previous = None
    for index, (t, tag, code, volts) in enumerate(zip(run.times_s, run.tags, run.burst.codes, run.volts)):
        diff = ""
        if measured[index]:
            if previous is not None:
                diff = "%.6f" % (volts - previous)
            previous = volts
        writer.writerow([index, "%.4f" % (t * 1e6), int(tag), int(bool(measured[index])), int(code),
                         "%.6f" % volts, diff])
    # The baseline group (after the V_inf time); t_us from its first frame.
    measured_tail = run.tail_is_measured
    for index, (t, tag, code, volts) in enumerate(zip(run.tail_times_s, run.tail_tags,
                                                       run.burst.codes[run.n_burst_frames:], run.tail_volts)):
        writer.writerow(["vinf%d" % index, "%.4f" % (t * 1e6), int(tag), int(bool(measured_tail[index])),
                         int(code), "%.6f" % volts, ""])
    return out.getvalue()


def save_run(run: ScopeRun, folder: Optional[Path] = None) -> Dict[str, str]:
    folder = Path(folder) if folder is not None else output_dir(run.board_id, run.started)
    folder.mkdir(parents=True, exist_ok=True)
    stem = folder / base_name(run)
    document = {
        "kind": "captest_scope_test",
        "version": 2 if run.board_id == "TestBoard_7953" else 1,
        "metadata": run.metadata(),
        "setup": asdict(run.setup),
        "plan": {"commands": run.plan.commands, "channel_samples": run.plan.channel_samples,
                 "notes": run.plan.notes},
        "samples": {
            "t_us": [round(float(t) * 1e6, 4) for t in run.times_s],
            "input": [int(t) for t in run.tags],
            "volts": [round(float(v), 6) for v in run.volts],
            "measured_t_us": [round(float(t) * 1e6, 4) for t in run.channel_times_s],
            "measured_volts": [round(float(v), 6) for v in run.channel_volts],
            "diff_v": [round(float(v), 6) for v in run.diffs_v],
        },
        "vinf_group": {
            "t_us": [round(float(t) * 1e6, 4) for t in run.tail_times_s],
            "input": [int(t) for t in run.tail_tags],
            "volts": [round(float(v), 6) for v in run.tail_volts],
        },
        "info_line": run.info_line,
        "packet_hex": run.packet.hex(),
    }
    json_path = stem.with_suffix(".json")
    csv_path = stem.with_suffix(".csv")
    if run.board_id == "TestBoard_7953":
        from .array_labels import stamp
        stamp(document, run.array_labels, 1 if run.setup.adc <= 2 else 2)
    json_path.write_text(json.dumps(document, indent=1), encoding="utf-8")
    csv_path.write_text(samples_csv_text(run), encoding="utf-8")
    run.paths = {"json": str(json_path), "csv": str(csv_path), "folder": str(folder), "stem": str(stem)}
    return run.paths


def load_run(path) -> ScopeRun:
    """Re-create a run from its saved JSON (the raw packet is decoded again)."""
    path = Path(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("kind") != "captest_scope_test":
        raise ScopeTestError("%s is not a CapTest scope-test file" % path.name)
    md = document["metadata"]
    if md.get("board", "TestBoard_7953") == "TestBoard_7953":
        if document.get("version") != 2 or "array_labels" not in document:
            raise ScopeTestError("Obsolete: %s has no array labels. Repeat the measurement." % path.name)
    fields = dict(document["setup"])
    fields.pop("tail_frames", None)                   # 1.8.0 files: a short tail, not a group size
    fields.setdefault("warmup_frames", MIN_WARMUP_FRAMES)   # before 1.10.0 the park had at least 4 frames
    setup = ScopeTestSetup(**fields)
    scope = protocol.scope_burst_from(bytes.fromhex(document["packet_hex"]), document["info_line"])
    plan = plan_scenario(setup, scope.mode)
    plan.commands = scope.commands
    plan.tail_frames = scope.tail_frames
    plan.vinf_samples = scope.tail_frames // (2 if scope.mode == 2 else 1)
    plan.notes = list(document.get("plan", {}).get("notes", plan.notes))
    run = ScopeRun(setup, plan, scope, bytes.fromhex(document["packet_hex"]), document["info_line"],
                   datetime.fromisoformat(md["date_time"]), md.get("board", "TestBoard_7953"),
                   float(md.get("vref_v", 2.5)), md.get("firmware_version", ""),
                   r_bias_ohm=md.get("r_bias_ohm"))
    run.array_labels = md.get("array_labels", {"1": None, "2": None})
    stem = path.with_suffix("")
    run.paths = {"json": str(path), "csv": str(stem.with_suffix(".csv")), "folder": str(path.parent),
                 "stem": str(stem)}
    return run


# ------------------------------------------------------------------------- scope CSV import

@dataclass
class ScopeTrace:
    t_s: np.ndarray
    channels: Dict[str, np.ndarray]
    source: str = ""
    t0: Optional[float] = None
    t_inc: Optional[float] = None

    @property
    def names(self) -> List[str]:
        return list(self.channels)


_NUMBER = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$")


def _is_number(text: str) -> bool:
    return bool(_NUMBER.match(text.strip()))


def _cells(line: str) -> List[str]:
    return [cell.strip() for cell in line.replace(";", ",").split(",")]


def parse_scope_csv(text: str, source: str = "") -> ScopeTrace:
    """Rigol CSV exports: DHO800/900 ('t0 = ..., tInc = ...' header, one column per channel),
    DS1000Z ('X,CH1,Start,Increment' + 'Sequence,Volt,<start>,<inc>'), or plain time/value
    columns with an optional header."""
    lines = [line for line in text.splitlines() if line.strip()]
    t0 = t_inc = None
    header: List[List[str]] = []
    start = 0
    for index, line in enumerate(lines[:6]):
        m0 = re.search(r"t0\s*=\s*([-+0-9.eE]+)", line)
        mi = re.search(r"tInc\s*=\s*([-+0-9.eE]+)", line)
        if m0:
            t0 = float(m0.group(1))
        if mi:
            t_inc = float(mi.group(1))
        cells = [c for c in _cells(line) if c]
        if cells and all(_is_number(c) for c in cells):
            start = index
            break
        header.append(cells)
        start = index + 1
    first = header[0] if header else []
    ds1000z = "Start" in first and "Increment" in first and len(header) >= 2
    if ds1000z:
        values = header[1]
        try:
            t0 = float(values[first.index("Start")])
            t_inc = float(values[first.index("Increment")])
        except (ValueError, IndexError) as exc:
            raise ScopeTestError("unreadable Start/Increment in %s" % (source or "the CSV")) from exc
    rows = []
    width = None
    for line in lines[start:]:
        cells = [c for c in _cells(line) if c]
        if not cells:
            continue
        try:
            numbers = [float(c) for c in cells]
        except ValueError:
            continue
        if width is None:
            width = len(numbers)
        if len(numbers) >= width:
            rows.append(numbers[:width])
    if not rows:
        raise ScopeTestError("no numeric rows in %s" % (source or "the CSV"))
    data = np.asarray(rows, dtype=np.float64)
    names = [c for c in first if "=" not in c and c not in ("Start", "Increment")]
    time_names = ("x", "time", "time(s)", "sequence", "t", "t(s)", "time (s)")
    first_is_time = bool(names) and names[0].lower() in time_names
    if ds1000z:
        t = t0 + data[:, 0] * t_inc
        columns = data[:, 1:]
        names = names[1:]
    elif t0 is not None and t_inc is not None and not first_is_time:
        t = t0 + np.arange(len(data)) * t_inc
        columns = data
    elif data.shape[1] >= 2:
        t = data[:, 0]
        columns = data[:, 1:]
        names = names[1:] if first_is_time else []
    elif t_inc is not None:
        t = (t0 or 0.0) + np.arange(len(data)) * t_inc
        columns = data
    else:
        raise ScopeTestError("%s has one column and no time step (tInc)" % (source or "the CSV"))
    if columns.shape[1] == 0:
        raise ScopeTestError("no channel column in %s" % (source or "the CSV"))
    if len(names) != columns.shape[1]:
        names = ["CH%d" % (i + 1) for i in range(columns.shape[1])]
    channels = {name: columns[:, i] for i, name in enumerate(names)}
    return ScopeTrace(t, channels, source, t0, t_inc)


def load_scope_csv(path) -> ScopeTrace:
    path = Path(path)
    return parse_scope_csv(path.read_text(encoding="utf-8", errors="replace"), path.name)


@dataclass
class Alignment:
    shift_s: float                   # scope time = ADC time + shift
    offset_v: float                  # median(scope - ADC) after the shift
    spread_v: float                  # median |scope - ADC - offset|
    n_points: int


def compare(trace_t: np.ndarray, trace_v: np.ndarray, sample_t: np.ndarray, sample_v: np.ndarray,
            shift_s: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(sample times, ADC volts, scope volts) for the samples inside the trace at `shift_s`."""
    when = sample_t + shift_s
    inside = (when >= trace_t[0]) & (when <= trace_t[-1])
    return sample_t[inside], sample_v[inside], np.interp(when[inside], trace_t, trace_v)


def align(trace_t: np.ndarray, trace_v: np.ndarray, sample_t: np.ndarray, sample_v: np.ndarray,
          search: Optional[Tuple[float, float]] = None) -> Alignment:
    """Shift that best matches the trace to the ADC samples: minimises the median absolute
    difference after removing the median offset (the scope may read with a ground offset)."""
    trace_t = np.asarray(trace_t, float)
    trace_v = np.asarray(trace_v, float)
    sample_t = np.asarray(sample_t, float)
    sample_v = np.asarray(sample_v, float)
    if len(trace_t) < 2 or len(sample_t) < 3:
        raise ScopeTestError("not enough points to align")
    span = trace_t[-1] - trace_t[0]
    fitting = int(np.count_nonzero(sample_t - sample_t[0] <= span))
    need = max(3, int(0.5 * min(len(sample_t), max(fitting, 1))))
    lo, hi = search if search else (trace_t[0] - sample_t[-1], trace_t[-1] - sample_t[0])
    dt = float(np.median(np.diff(trace_t)))

    def cost(shift):
        _, adc, scope = compare(trace_t, trace_v, sample_t, sample_v, shift)
        if len(adc) < need:
            return math.inf
        diff = scope - adc
        return float(np.median(np.abs(diff - np.median(diff))))

    step = max(dt, (hi - lo) / 4000.0)
    grid = np.arange(lo, hi + step, step)
    costs = np.array([cost(s) for s in grid])
    if not np.isfinite(costs).any():
        raise ScopeTestError("the trace and the samples do not overlap")
    best = float(grid[int(np.argmin(costs))])
    if step > dt:
        fine = np.arange(best - 2 * step, best + 2 * step + dt, max(dt, 4 * step / 2000.0))
        fine_costs = np.array([cost(s) for s in fine])
        best = float(fine[int(np.argmin(fine_costs))])
    _, adc, scope = compare(trace_t, trace_v, sample_t, sample_v, best)
    diff = scope - adc
    offset = float(np.median(diff))
    return Alignment(best, offset, float(np.median(np.abs(diff - offset))), len(adc))


def comparison_csv_text(run: ScopeRun, trace: ScopeTrace, channel: str, shift_s: float,
                        offset_v: float = 0.0) -> str:
    """ADC samples of the measured input next to the scope trace (shifted, offset removed)."""
    t, adc, scope = compare(trace.t_s, trace.channels[channel], run.channel_times_s, run.channel_volts,
                            shift_s)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["t_us", "adc_v", "scope_v", "scope_minus_offset_v", "difference_v"])
    for ti, a, s in zip(t, adc, scope):
        writer.writerow(["%.4f" % (ti * 1e6), "%.6f" % a, "%.6f" % s, "%.6f" % (s - offset_v),
                         "%.6f" % (s - offset_v - a)])
    return out.getvalue()
