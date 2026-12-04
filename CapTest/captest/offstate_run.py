"""Acquisition of the off-state (tau_off) characterization of one channel.

Widget- and thread-free: it drives a CapTestClient (real or simulated), reduces every capoff
reply to an ``offstate.OffCondition`` and returns an ``offstate.OffStateRecord`` that holds the
raw evidence even when the run fails or is cancelled. Qualification is a separate step
(``characterize`` does both; neither applies anything).

Scope: TestBoard_7953 firmware 1.5.0 (``capoff``). During the disconnected wait this firmware
reads nothing and recharges nothing, so the other channels are parked: the record is labelled
``scope="parked"``. A production-representative background scan is a different scope until
shown equivalent, and is never claimed here.
"""

from __future__ import annotations

import math
import time
import uuid
import hashlib
from pathlib import Path
from dataclasses import asdict, dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

from . import offstate as off
from . import protocol
from .client import CapTestClient, OffStateCancelled
from .link import LinkError

# Initial, configurable wait set (seconds). Long waits are opt-in: a short production-scale
# interval alone may show too little change above ADC noise, so the GUI offers longer sets.
DEFAULT_WAITS_S = (0.0001, 0.0003, 0.001, 0.003, 0.01, 0.03)
LONG_WAITS_S = (0.1, 0.3)
ADAPTIVE_MAX_WAIT_S = 10.0
MAX_CRITICAL_US = 20000          # firmware limit of one interrupt-masked phase


@dataclass
class OffStateSettings:
    waits_s: Tuple[float, ...] = DEFAULT_WAITS_S
    repeats: int = 3
    seed: int = 20261110
    control_every: int = 6
    prep_frames: int = 0             # 0 = automatic from the electrical settings
    prep_hold_us: int = 0            # extra cycling before the final preparation; firmware 1.6.0
    probe_cycles: int = 3
    sensor_run: int = 1
    vmid_run: int = 1
    park_us: int = 200
    gap_ns: int = 200
    first_clock_delay_ns: int = 25
    spi_clock_hz: int = 20_000_000
    vref: float = 2.5
    scope: str = "parked"
    keep_raw: bool = True
    max_failures: int = 4            # consecutive failed conditions before the run stops
    adaptive: bool = False          # extend the initial set using compensated median decay
    adaptive_max_wait_s: float = ADAPTIVE_MAX_WAIT_S

    @classmethod
    def from_settings(cls, settings, **override) -> "OffStateSettings":
        """Take timing/ADC settings from the CapTest ``Settings`` of the electrical run."""
        base = dict(sensor_run=1, vmid_run=max(1, int(getattr(settings, "vmid_frames", 1))),
                    park_us=int(settings.park_us), gap_ns=int(settings.gap_ns),
                    first_clock_delay_ns=int(settings.first_clock_delay_ns),
                    spi_clock_hz=int(settings.spi_clock_hz), vref=float(settings.vref))
        base.update(override)
        return cls(**base)

    def period_us(self) -> float:
        return 16e6 / self.spi_clock_hz + self.gap_ns * 1e-3 + 0.1

    def cycle(self) -> int:
        return self.sensor_run + self.vmid_run

    def resolve_prep_frames(self, r_bias: float = 470_000.0, c_guess_pf: float = 100.0) -> int:
        """Preparation commands: enough capalt cycles to bring a discharged sensor to its
        near-VD fixed cycle (about 6 tau of the provided C, measured when available), a whole number of cycles and within
        the firmware's interrupt-masked limit."""
        length = self.cycle()
        if self.prep_frames:
            frames = int(self.prep_frames)
        else:
            tau_us = r_bias * c_guess_pf * 1e-12 * 1e6
            frames = int(math.ceil(6.0 * tau_us / self.period_us() * length)) + 4 * length
        limit = int((MAX_CRITICAL_US - self.park_us) / self.period_us()) - 12
        limit = min(limit, protocol.MAX_SAMPLES - 4 - self.probe_cycles * length)
        frames = max(9 * length, min(frames, limit))
        return frames - frames % length

    def probe_frames(self) -> int:
        return self.probe_cycles * self.cycle()

    def validate(self) -> None:
        if (not math.isfinite(self.adaptive_max_wait_s) or
                not 0 < self.adaptive_max_wait_s <= protocol.MAX_OFF_WAIT_US * 1e-6):
            raise off.OffStateError("adaptive maximum wait must be positive and within the firmware limit")
        if not 0 <= self.prep_hold_us <= 10_000_000:
            raise off.OffStateError("extra preparation must be 0..10000 ms")
        if not self.waits_s or any(not math.isfinite(w) or w < 0 for w in self.waits_s):
            raise off.OffStateError("the wait set needs non-negative waits")
        if max(self.waits_s) * 1e6 > protocol.MAX_OFF_WAIT_US:
            raise off.OffStateError("a wait exceeds the firmware limit of %.0f s"
                                    % (protocol.MAX_OFF_WAIT_US * 1e-6))
        if self.repeats < 1:
            raise off.OffStateError("at least one repeat is required")
        if self.adaptive and max(self.waits_s) > self.adaptive_max_wait_s:
            raise off.OffStateError("initial waits exceed the adaptive maximum wait")
        if self.adaptive and max(self.waits_s) <= 0:
            raise off.OffStateError("adaptive acquisition needs a positive initial wait")
        if not (1 <= self.sensor_run <= protocol.MAX_RUN_FRAMES
                and 1 <= self.vmid_run <= protocol.MAX_RUN_FRAMES):
            raise off.OffStateError("sensor and Vmid runs must be 1..%d frames" % protocol.MAX_RUN_FRAMES)


def check_firmware(client: CapTestClient, prep_hold_us: int = 0) -> str:
    """Firmware version when it supports capoff; otherwise raises with an instruction."""
    status = client.status()
    version = tuple(int(p) for p in status.version.split(".")[:3] if p.isdigit())
    if version < protocol.OFFSTATE_MIN_FIRMWARE:
        raise off.OffStateError(
            "firmware %s has no capoff: flash the 1.5.0 capacitance-test firmware to measure tau_off"
            % (status.version or "unknown"))
    if prep_hold_us and version < protocol.OFFSTATE_PREP_MIN_FIRMWARE:
        raise off.OffStateError("longer preparation needs CapTest firmware 1.6.0; flash test firmware "
                                "or set Extra preparation to 0 ms for the legacy sequence")
    return status.version


def next_adaptive_wait(record, model, settings):
    """Choose one longer wait from measured, connected-effect-compensated medians.

    Aim for 40% voltage loss, increasing waits by at most 2x. The apparent
    exponential rate only proposes a wait; it never qualifies a leakage model.
    Stop at electrical coverage, missing repeats or the configured time bound.
    """
    from .offstate_compare import invert_probe

    last = max(item["wait_s"] for item in record.plan)
    decision = {"last_wait_s": last, "next_wait_s": None, "reason": ""}
    if model is None:
        decision["reason"] = "no electrical read map"
        return decision

    def readings(wait):
        values = []
        for c in record.conditions:
            if not c.usable or not math.isclose(c.wait_requested_s, wait, abs_tol=1e-9):
                continue
            try:
                voltage, distance = invert_probe(model, c.v_probe_v, c.tc_s, c.v_d)
            except (ValueError, OverflowError, ZeroDivisionError):
                continue
            if (not math.isfinite(voltage) or voltage < 0 or
                    distance > model.d_max * 1.05 + 1e-9 or distance < model.d_min - .05):
                continue
            values.append(voltage)
        return values

    reference = readings(min(settings.waits_s))
    latest = readings(last)
    minimum = max(1, math.ceil(settings.repeats / 2))
    if len(reference) < minimum or len(latest) < minimum:
        decision["reason"] = "insufficient valid repeats at the reference/latest wait; check electrical coverage and settling"
        return decision
    start, voltage = float(np.median(reference)), float(np.median(latest))
    decision.update(reference_v=start, latest_sensor_v=voltage)
    if start <= 12 * settings.vref / 4096:
        decision["reason"] = "reference voltage too small to resolve decay"
        return decision
    fraction = voltage / start
    decision["remaining_fraction"] = fraction
    if fraction <= .6:
        decision["reason"] = "target reached: at least 40% compensated voltage decay"
        return decision
    # Do not keep extending into a probe inversion outside the measured domain.
    floor = max(0.0, model.v_d - model.d_max * 1.05)
    if voltage <= floor + max(.02 * start, 12 * settings.vref / 4096):
        decision["reason"] = "electrical coverage floor reached"
        return decision
    if last >= settings.adaptive_max_wait_s - 1e-6:
        decision["reason"] = "adaptive maximum wait reached; decay may remain unresolved"
        return decision
    proposed = last * math.log(.6) / math.log(fraction) if 0 < fraction < 1 else last * 2
    next_wait = min(max(proposed, last * 1.25), last * 2, settings.adaptive_max_wait_s)
    # capoff accepts integer microseconds. Never repeat the same rounded wait
    # forever or exceed the configured bound because of rounding.
    previous_us = int(round(last * 1e6))
    next_us = min(int(settings.adaptive_max_wait_s * 1e6), max(previous_us + 1, int(round(next_wait * 1e6))))
    if next_us <= previous_us:
        decision["reason"] = "adaptive maximum wait reached at firmware timing resolution"
        return decision
    decision.update(next_wait_s=next_us * 1e-6,
                    reason="extend from compensated median decay (40% target; at most 2x per stage)")
    return decision


def run_channel(client: CapTestClient, ref: Tuple[int, int], read_map, settings: OffStateSettings, *,
                should_cancel: Optional[Callable[[], bool]] = None,
                progress: Optional[Callable[[int, int, str], None]] = None,
                firmware: str = "", r_bias: Optional[float] = None, sensor_capacitance=None) -> off.OffStateRecord:
    """Acquire the planned conditions of one channel and return the record (always).

    ``read_map`` is the channel's electrical ``force_model.RouteModel`` (kept in the record
    with the evidence). The record's acquisition status is ``acquired``, ``cancelled`` or
    ``failed``; every failed or cancelled condition is listed, nothing is dropped."""
    settings.validate()
    adc, channel = ref
    plan = off.plan_waits(settings.waits_s, settings.repeats, seed=settings.seed,
                          control_every=settings.control_every)
    prep = settings.resolve_prep_frames(r_bias or (read_map.r_bias if read_map else 470_000.0),
                                       read_map.c_total * 1e12 if read_map else 100.0)
    record = off.OffStateRecord(
        tuple(ref), plan=plan, seed=settings.seed, firmware=firmware,
        settings={**asdict(settings), "waits_s": list(settings.waits_s),
                  "prep_frames_used": prep, "probe_frames_used": settings.probe_frames(),
                  "aggregation": "median_per_wait", "reference_estimator": "median",
                  "sensor_capacitance": sensor_capacitance or {},
                  "wait_semantics": "disconnected wait counted from the last preparation frame; "
                                    "the actual Toff is measured per condition"},
        read_map=off.read_map_json(read_map) if read_map is not None else {},
        measured_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    record.acquisition_status = off.ACQ_ACQUIRED
    if settings.adaptive:
        record.settings["adaptive_decisions"] = []
    consecutive = 0
    for item in plan:
        if should_cancel is not None and should_cancel():
            record.acquisition_status = off.ACQ_CANCELLED
            record.failures.append({"order": item["order"], "reason": "cancelled before start"})
            break
        wait_us = int(round(item["wait_s"] * 1e6))
        if progress is not None:
            progress(item["order"], len(plan), "extra preparation %.3g ms; wait %.3g s" % (
                settings.prep_hold_us / 1000.0, item["wait_s"]))
        try:
            burst, packet, info = client.offstate_burst(
                adc, channel, prep, wait_us, settings.probe_frames(), settings.park_us,
                settings.gap_ns, settings.sensor_run, settings.vmid_run,
                settings.first_clock_delay_ns, should_cancel=should_cancel, prep_hold_us=settings.prep_hold_us)
        except OffStateCancelled:
            record.acquisition_status = off.ACQ_CANCELLED
            record.failures.append({"order": item["order"], "wait_s": item["wait_s"],
                                    "reason": "cancelled during the wait"})
            break
        except LinkError as exc:
            record.acquisition_status = off.ACQ_FAILED
            record.failures.append({"order": item["order"], "wait_s": item["wait_s"],
                                    "reason": "link error: %s" % exc})
            break
        except protocol.NotOkError as exc:
            record.failures.append({"order": item["order"], "wait_s": item["wait_s"],
                                    "reason": "%s: %s" % (type(exc).__name__, exc)})
            consecutive += 1
            if consecutive >= settings.max_failures:
                record.acquisition_status = off.ACQ_FAILED
                break
            continue
        except protocol.ProtocolError as exc:
            # A timeout/truncated/corrupt reply may leave the stream out of sync.
            # Sending another capoff could cancel the earlier wait and consume its
            # reply as the next condition. Stop this channel and the batch.
            record.acquisition_status = off.ACQ_FAILED
            record.failures.append({"order": item["order"], "wait_s": item["wait_s"],
                                    "reason": "%s: %s" % (type(exc).__name__, exc)})
            break
        consecutive = 0
        cond = off.condition_from_burst(burst, settings.vref, order=item["order"],
                                        repeat=item["repeat"], is_control=item["control"],
                                        keep_raw=settings.keep_raw, packet=packet, info_line=info)
        cond.wait_requested_s = item["wait_s"]
        if cond.prep_hold_s + 1e-8 < settings.prep_hold_us * 1e-6:
            cond.flags.append(off.PREP_TOO_SHORT)
        record.conditions.append(cond)
        if settings.adaptive and item is plan[-1] and not record.failures:
            decision = next_adaptive_wait(record, read_map, settings)
            record.settings["adaptive_decisions"].append(decision)
            if progress is not None:
                progress(len(record.conditions), len(plan), "adaptive: " + decision["reason"] +
                         ("; next wait %.4g s" % decision["next_wait_s"]
                          if decision["next_wait_s"] is not None else ""))
            if decision["next_wait_s"] is not None:
                # Appending to the same list keeps unique planned orders and means
                # cancellation/failure still cannot qualify a partial acquisition.
                extra = off.plan_waits((decision["next_wait_s"],), settings.repeats,
                    seed=settings.seed + len(plan), control_s=min(settings.waits_s),
                    control_every=settings.control_every)
                offset = len(plan)
                for k, step in enumerate(extra):
                    step["order"] = offset + k
                plan.extend(extra)
                record.settings["waits_s"].append(decision["next_wait_s"])
    if not record.conditions and record.acquisition_status == off.ACQ_ACQUIRED:
        record.acquisition_status = off.ACQ_FAILED
    # A wait the firmware cannot honour (shorter than its own minimum) is reported, not
    # replaced: the condition keeps its actual Toff and this note.
    floor = min((c.toff_s for c in record.conditions if c.is_control and c.usable), default=None)
    if floor is not None:
        record.settings["minimum_achieved_toff_s"] = floor
        record.settings["unsupported_waits_s"] = [
            w for w in settings.waits_s if w < 0.9 * floor]
    return record


def characterize(client: CapTestClient, ref, read_map, settings: OffStateSettings, *,
                 refit=None, **kw) -> off.OffStateRecord:
    """Acquire, then qualify (never apply). The record keeps the raw conditions either way."""
    record = run_channel(client, ref, read_map, settings, **kw)
    if kw.get("progress") is not None:
        kw["progress"](len(record.conditions), len(record.plan), "fitting and validating")
    return qualify_record(record, read_map, settings.vref, refit=refit)


def qualify_record(record: off.OffStateRecord, read_map, vref: float = 2.5, *, refit=None
                   ) -> off.OffStateRecord:
    if not record.acquisition_complete:
        record.fit = off._fail(off.QUAL_NOT_IDENTIFIED, record.acquisition_problem(),
                               n_used=len(record.conditions))
        used = read_map
    else:
        fit, used = off.qualify(record.conditions, read_map, vref, refit=refit,
                                scope=record.settings.get("scope", "parked"))
        record.fit = fit
        record.read_map = off.read_map_json(used)
    if used is not None:
        from . import offstate_compare
        record.fit.comparison = offstate_compare.compare(record.conditions, used,
                                                        record.settings.get("sensor_capacitance"))
    return record


@dataclass
class BatchResult:
    records: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    requested: int = 0
    state: str = "completed"
    stopped_at: Optional[Tuple[int, int]] = None
    reason: str = ""
    comparison_file: str = ""

    def status_text(self) -> str:
        count = "%d/%d channels attempted" % (len(self.records), self.requested or len(self.records))
        text = "tau_off %s: %s" % (self.state, count)
        if self.stopped_at is not None:
            text += " at ADC%d:%d" % self.stopped_at
        if self.reason:
            text += "; " + self.reason
        return text


def run_channels(session, refs, read_maps, settings: OffStateSettings, results_dir,
                 group_map, sensor_capacitances=None) -> BatchResult:
    """Automatic/Manual batch using the existing measurement worker and Stop control.

    Missing electrical inputs are explicit per-channel failures. Every attempted
    channel is saved independently, so cancellation retains completed evidence.
    """
    from .force_evidence import write_json
    from .runner import Progress

    settings.validate()
    firmware = check_firmware(session.client, settings.prep_hold_us)
    output = BatchResult(requested=len(refs))
    directory = Path(results_dir)
    directory.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    try:
        for index, ref in enumerate(refs):
            if session.should_stop():
                output.state = "cancelled"
                output.reason = "Stop requested; completed evidence retained"
                break
            model = read_maps.get(ref)
            fraction_complete = 0.0

            def tick(done, total, text):
                nonlocal fraction_complete
                # Adaptive stages grow their plan. Keep channel-weighted progress
                # monotonic and reserve completion until the channel is saved.
                fraction_complete = max(fraction_complete, min(.95, done / max(1, total)))
                elapsed = time.monotonic() - started
                session.on_progress(Progress(index * 1000 + int(1000 * fraction_complete), len(refs) * 1000,
                                             elapsed, float("nan"), ref,
                                             "tau_off %s: %s" % (session.driver.display(ref), text)))

            if model is None:
                record = off.OffStateRecord(ref, firmware=firmware,
                    measured_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    acquisition_status=off.ACQ_FAILED)
                record.fit = off._fail(off.QUAL_NOT_IDENTIFIED,
                                      "measure usable Vmid-between-samples electrical inputs first")
            else:
                record = characterize(session.client, ref, model, settings,
                                      should_cancel=session.should_stop, progress=tick, firmware=firmware,
                                      sensor_capacitance=(sensor_capacitances or {}).get(ref))
                session._mark_connected(session.driver.single(ref))
            group = group_map.group_of(ref)
            name = "offstate_%s_%d_%d_%s_%s.json" % (
                group.group_id if group else "channel", *ref,
                time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), uuid.uuid4().hex[:6])
            record.array_labels = dict(session.settings.array_labels)
            path = write_json(directory / name, record.to_json())
            evidence = {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            output.records[ref] = record
            output.evidence[ref] = evidence
            previous = session.off_state_records.get(ref)
            if not (previous and previous.model() and not record.model()):
                session.off_state_records[ref] = record
                session.off_state_evidence[ref] = evidence
            session.on_log("tau_off %s: %s; %s; evidence %s" % (
                session.driver.display(ref), record.qualification_status,
                record.fit.reason if record.fit else "", path))
            session.on_progress(Progress((index + 1) * 1000,
                                         len(refs) * 1000, time.monotonic() - started,
                                         float("nan"), ref, "tau_off channel complete"))
            if record.acquisition_status in (off.ACQ_CANCELLED, off.ACQ_FAILED) and model is not None:
                output.state = "cancelled" if record.acquisition_status == off.ACQ_CANCELLED else "stopped"
                output.stopped_at = ref
                output.reason = record.acquisition_problem()
                break  # a link failure/cancel must not issue commands to later channels
    finally:
        session.park()
    if output.records:
        from . import offstate_compare
        csv_path = directory / ("tau_off_comparison_%s_%s.csv" % (
            time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), uuid.uuid4().hex[:6]))
        try:
            offstate_compare.export_csv(csv_path, output.records, group_map, output.evidence)
            output.comparison_file = str(csv_path)
            session.on_log("tau_off comparison CSV: %s" % csv_path)
        except OSError as exc:
            session.on_warning("tau_off evidence is saved; comparison CSV could not be written: %s" % exc)
    session.on_log(output.status_text())
    return output
