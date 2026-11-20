"""Background worker that runs PZT force-block integration off the GUI thread."""

from __future__ import annotations

from diagnostics import diagnostic
import queue
import copy
from dataclasses import dataclass, field
from enum import Enum
import numpy as np
from PyQt6.QtCore import QThread, pyqtSignal

from data_processing.pressure_force_display import PressureForceDisplayEngine


class WorkerState(Enum):
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"


_RESET_SENTINEL = object()
_ZERO_SENTINEL = object()
_STOP_SENTINEL = object()


@dataclass(frozen=True)
class ForceBlockBatch:
    sweeps: np.ndarray                # shape (N, samples_per_sweep)
    timestamps: np.ndarray            # shape (N,)
    first_sweep_id: int
    dt_s: float
    voltage_scale: float
    ghost_net_centered: bool
    repeat_slots: int
    complete_packages: dict           # deep-copied snapshot
    baselines: dict                   # copied snapshot
    polarity_multiplier: float
    mux_timing: object | None         # reference ok — immutable during capture
    jerk_shapes: list | None          # shallow copy of latest jerk package_displays
    dropped_sweeps_before: int        # counter only, not physics
    grid_positions: dict              # from _get_force_display_grid_positions()
    channel_calibration: dict         # sign-only polarity per package/position
    sample_intervals_s: np.ndarray | None = None  # individual frame footer intervals, when supplied
    generation: int = -1
    voltage_span_v: float | None = None
    adc_denominator: int = 4095


    def __post_init__(self):
        for name in ("sweeps","timestamps","sample_intervals_s"):
            value = getattr(self,name)
            if value is not None:
                array = np.array(value,copy=True)
                array.setflags(write=False)
                object.__setattr__(self,name,array)
        for name in ("complete_packages","baselines","grid_positions","channel_calibration"):
            object.__setattr__(self,name,copy.deepcopy(getattr(self,name)))


@dataclass
class ForceRenderResult:
    package_results: list
    array_result: object | None
    dropped_sweeps: int
    array_results: dict = field(default_factory=dict)
    generation: int = 0
    quality_reasons: tuple = ()


class ForceBlockWorker(QThread):
    """Runs force-block integration in a dedicated thread.

    The GUI thread enqueues ``ForceBlockBatch`` objects; this worker drains
    them and emits ``result_ready`` with a ``ForceRenderResult`` after each
    batch. At most eight data batches wait for processing. Ordered lifecycle
    commands remain in the FIFO even when data capacity is exhausted.
    """

    result_ready = pyqtSignal(object)
    worker_error = pyqtSignal(str)

    def __init__(self, engine: PressureForceDisplayEngine) -> None:
        super().__init__()
        self._engine = engine
        self._queue: queue.Queue[object] = queue.Queue()
        self._state = WorkerState.RUNNING
        self.generation = 0
        self._pending_dropped_sweeps = 0

    # ------------------------------------------------------------------
    # Public interface (called from GUI thread)
    # ------------------------------------------------------------------

    def enqueue_batch(self, batch: ForceBlockBatch) -> int:
        """Report overflow and preserve queued observations and lifecycle commands."""
        if self._state is WorkerState.STOPPING:
            return int(batch.sweeps.shape[0])
        if self._queue.qsize() >= 8:
            dropped = int(batch.sweeps.shape[0])
            self._pending_dropped_sweeps += dropped
            return dropped
        object.__setattr__(batch, "generation", self.generation)
        object.__setattr__(batch, "dropped_sweeps_before",
                           batch.dropped_sweeps_before + self._pending_dropped_sweeps)
        self._pending_dropped_sweeps = 0
        self._queue.put_nowait(batch)
        return 0

    def send_zero(self):
        if self._state is WorkerState.STOPPING:
            return
        self.generation += 1
        # Preserve pending physical observations; the marker is ordered after them.
        self._queue.put_nowait(_ZERO_SENTINEL)

    def send_reset(self) -> None:
        """Drain queue and enqueue a RESET sentinel."""
        if self._state is WorkerState.STOPPING:
            return
        self.generation += 1
        self._drain_queue()
        try:
            self._queue.put_nowait(_RESET_SENTINEL)
        except queue.Full:
            pass

    def swap_engine(self, new_engine: PressureForceDisplayEngine) -> None:
        """Replace the engine atomically: drain, then enqueue an engine object."""
        if self._state is WorkerState.STOPPING:
            return
        self.generation += 1
        self._drain_queue()
        try:
            self._queue.put_nowait(new_engine)
        except queue.Full:
            pass

    def set_state(self, state: WorkerState) -> None:
        """Change operational state.  PAUSED drains the queue; RUNNING → reset."""
        if state is WorkerState.STOPPING:
            self.stop()
            return
        was_paused = self._state is WorkerState.PAUSED
        self._state = state
        if state is WorkerState.PAUSED:
            self._drain_queue()
        elif state is WorkerState.RUNNING and was_paused:
            self.send_reset()

    def stop(self) -> None:
        """Request shutdown and wake the worker if it is waiting for work."""
        self._state = WorkerState.STOPPING
        self._drain_queue()
        try:
            self._queue.put_nowait(_STOP_SENTINEL)
        except queue.Full:
            pass

    def drain_synchronous(self) -> None:
        """Test-only: process everything in the queue on the calling thread."""
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            self._handle_item(item)

    # ------------------------------------------------------------------
    # QThread run loop
    # ------------------------------------------------------------------

    def run(self) -> None:
        try:
            if hasattr(self._engine,"prepare"):
                self._engine.prepare()
        except Exception as exc:
            diagnostic(self, 'error', 'force_block_worker.run: caught exception')
            self._state = WorkerState.STOPPING
            self.worker_error.emit(f"Force kernel preparation failed: {exc}")
            return
        while True:
            if self._state is WorkerState.STOPPING:
                return
            try:
                item = self._queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is _STOP_SENTINEL or self._state is WorkerState.STOPPING:
                return
            if self._state is WorkerState.PAUSED:
                continue
            self._handle_item(item)

    def _handle_item(self, item: object) -> None:
        if item is _ZERO_SENTINEL:
            self._engine.zero()
            self.result_ready.emit(self.build_render_result())
            return
        if item is _RESET_SENTINEL:
            self._safe_reset()
            return
        if isinstance(item, PressureForceDisplayEngine):
            self._engine = item
            self._engine.prepare()
            return
        if isinstance(item, ForceBlockBatch):
            self._process_batch(item)

    def _safe_reset(self) -> bool:
        """Reset the engine, halting the worker instead of dying silently on failure.

        ``reset()`` rebuilds every package from the engine's *own* settings, so
        it can only fail if those settings are themselves invalid (a bug
        upstream let a bad engine through). Never let that escape the run
        loop unannounced.
        """
        try:
            self._engine.reset()
            return True
        except Exception as exc:  # noqa: BLE001 - must never kill the thread silently
            diagnostic(self, 'warning', 'force_block_worker._safe_reset: caught exception')
            self._state = WorkerState.STOPPING
            self.worker_error.emit(f"Force display halted: engine reset failed - {exc}")
            return False

    # ------------------------------------------------------------------
    # Batch processing (runs on worker thread)
    # ------------------------------------------------------------------

    def _process_batch(self, batch: ForceBlockBatch) -> None:
        try:
            generation = batch.generation if batch.generation >= 0 else self.generation
            self._integrate_sweeps(batch)
            if batch.jerk_shapes:
                self._engine.apply_jerk_shapes(batch.jerk_shapes)
            result = self.build_render_result(batch.dropped_sweeps_before)
            result.generation = generation
            self.result_ready.emit(result)
        except ValueError as exc:
            # Discontinuity (restart/buffer gap) — reset engine state and
            # continue from the next batch.  Never call back into GUI thread.
            self._safe_reset()
            self.worker_error.emit(f"Force segment interrupted: {exc}")
        except Exception as exc:
            diagnostic(self, 'warning', 'force_block_worker._process_batch: caught exception')
            self._state = WorkerState.STOPPING
            self.worker_error.emit(f"Force worker halted: {exc}")

    def build_render_result(self, dropped_sweeps=0):
        """Compose each physical array separately; their grid positions overlap."""
        packages = self._engine.package_results()
        arrays = {array: self._engine.array_result(f'A{array}_') for array in (1, 2)
                  if any(p.sensor_id.startswith(f'A{array}_') for p in packages)}
        primary = self._engine.array_result() if not arrays else None
        reasons = self._engine.quality_reasons()
        return ForceRenderResult(packages, primary, dropped_sweeps, arrays,self.generation,reasons)

    def _integrate_sweeps(self, batch: ForceBlockBatch) -> None:
        """Integrate every sweep in batch through the force engine."""
        from constants.shear import SHEAR_SENSOR_POSITIONS
        self._engine.configure_layout(batch.grid_positions)
        n = len(batch.sweeps)
        for package_id,positions in batch.complete_packages.items():
            values,times,leaks,pres = [],[],[],[]
            for position in SHEAR_SENSOR_POSITIONS:
                spec = positions[position]
                indices = np.asarray(spec["sample_indices"][:batch.repeat_slots],dtype=int)
                from pzt_force_engine.boards.base import counts_to_voltage
                raw_counts = batch.sweeps[:,indices]
                voltage = (raw_counts * batch.voltage_scale if batch.voltage_span_v is None
                           else counts_to_voltage(raw_counts,batch.voltage_span_v,batch.adc_denominator))
                if not self._engine.absolute_voltage:
                    voltage = (voltage * batch.polarity_multiplier
                               * batch.channel_calibration.get(package_id,{}).get(position,1.))
                values.append(voltage.reshape(-1))
                intervals = np.full(n,batch.dt_s) if batch.sample_intervals_s is None else batch.sample_intervals_s
                route_times = batch.timestamps[:,None]+indices[None,:]*intervals[:,None]
                leak,pre = None,None
                key = spec.get("key")
                adc_input = key[4] if isinstance(key,tuple) and len(key) >= 5 else None
                if batch.mux_timing is not None and adc_input in (1,2):
                    from pzt_force_engine.boards.pcb17.v1.timing_context import PztDecayTimingContext
                    context = PztDecayTimingContext.from_adc_mux_timing(batch.mux_timing,adc_input)
                    offsets = np.array([context.observation_offset_s(r)-context.observation_offset_s(0) for r in range(batch.repeat_slots)])
                    route_times = batch.timestamps[:,None]+indices[0]*intervals[:,None]+offsets
                    leak = np.tile([context.connected_exposure_between(batch.repeat_slots-1 if r==0 else r-1,r)
                                    for r in range(batch.repeat_slots)],n)
                    pre = np.tile([batch.mux_timing.decay_before_effective_sample_s(adc_input=adc_input,repeat_index=r)
                                   for r in range(batch.repeat_slots)],n)
                times.append(route_times.reshape(-1))
                leaks.append(leak)
                pres.append(pre)
            self._engine.process_package_batch(package_id,np.column_stack(values),np.column_stack(times),
                leak_dt_s=None if any(x is None for x in leaks) else np.column_stack(leaks),
                pre_sample_decay_dt_s=None if any(x is None for x in pres) else np.column_stack(pres),
                centered=False,sequence_start=batch.first_sweep_id*batch.repeat_slots)

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
