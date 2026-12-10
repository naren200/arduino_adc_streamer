"""
Serial Connect Worker
======================
Generic background worker that runs a connection workflow's connect() call
off the GUI thread, so opening a serial port (Arduino reset delay, MCU
handshake, sensor startup delay, ...) never freezes the UI. Shared by the
ADC and Force serial mixins instead of each owning its own worker thread.
"""

from __future__ import annotations

import queue
import time
import uuid
from diagnostics import diagnostic

from PyQt6.QtCore import QThread, pyqtSignal


class SerialConnectWorker(QThread):
    """Persistent worker thread that runs `workflow.connect(session, port_name, **kwargs)` jobs.

    One job is in flight at a time in practice (each mixin refuses to start
    a new connect while one is already CONNECTING), but the worker stays
    alive across attempts rather than being recreated per-connect, so there
    is never a live QThread torn down mid-run.
    """

    connected = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, workflow):
        super().__init__()
        self._workflow = workflow
        self._queue: queue.Queue[object] = queue.Queue()
        self._running = True

    def submit(self, session, port_name: str, **workflow_kwargs) -> None:
        self._queue.put((session, port_name, workflow_kwargs))

    def run(self) -> None:
        while self._running:
            try:
                job = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue

            if job is None:
                break

            session, port_name, workflow_kwargs = job
            self._diagnostic_role = type(self._workflow).__name__.removesuffix('ConnectionWorkflow').lower()
            self._diagnostic_port = port_name
            self._diagnostic_attempt = uuid.uuid4().hex[:8]
            self._diagnostic_board = '-'
            for key in ('_diagnostic_role', '_diagnostic_port', '_diagnostic_attempt'):
                try:
                    setattr(session, key, getattr(self, key))
                except AttributeError:
                    pass  # Lightweight/slotted sessions used by callers and tests.
            started = time.monotonic()
            diagnostic(self, 'info', 'Connection attempt started')
            try:
                outcome = self._workflow.connect(session, port_name, **workflow_kwargs)
                self._diagnostic_board = getattr(outcome, 'mcu_name', None) or '-'
                diagnostic(self, 'info', f'Connection succeeded in {time.monotonic() - started:.3f}s')
                self.connected.emit(outcome)
            except Exception as exc:
                diagnostic(self, 'error', f'Connection failed after {time.monotonic() - started:.3f}s: {exc}')
                self.failed.emit(str(exc))

    def stop(self) -> None:
        diagnostic(self, 'info', 'Connection worker stopping')
        self._running = False
        self._queue.put(None)
