"""Bounded, asynchronous diagnostics for one GUI process.

Only the listener owns the rotating file. No root handlers are replaced. The
emergency path deliberately bypasses logging, including when stderr is absent.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
import copy
import logging
from importlib.metadata import version, PackageNotFoundError
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import sys
import tempfile
import threading
import time
import traceback
import uuid
import warnings

MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 3
KEEP_SESSIONS = 10
QUEUE_SIZE = 2048
MESSAGE_LIMIT = 8192
TRACEBACK_LIMIT = 32768
_state = None
_setup_lock = threading.RLock()
_namespace = logging.getLogger('adc_streamer')
_namespace.addHandler(logging.NullHandler())


def get_logger(name):
    return logging.getLogger(f'adc_streamer.{name}')


def _emergency(message):
    try:
        if sys.stderr is not None:
            sys.stderr.write(f'ADC diagnostics: {message[:TRACEBACK_LIMIT]}\n')
            sys.stderr.flush()
    except Exception:
        pass


class _Ownership:
    """OS-held lock survives stale markers and is released even after a crash."""
    def __init__(self, path):
        self.handle = open(path, 'a+b')
        try:
            if self.handle.seek(0, 2) == 0:
                self.handle.write(b'0')
                self.handle.flush()
            self.handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            self.handle.close()
            raise

    def close(self):
        self.handle.close()


def _prune(directory, keep):
    completed = 0
    for path in sorted(directory.glob('adc_gui_*.log'), reverse=True):
        marker = path.with_suffix('.lock')
        try:
            owner = _Ownership(marker)
        except OSError:
            continue  # Active process, including this instance.
        try:
            completed += 1
            if completed > keep:
                for candidate in (path, *directory.glob(path.name + '.*')):
                    candidate.unlink(missing_ok=True)
        finally:
            owner.close()
        if completed > keep:
            marker.unlink(missing_ok=True)


class _StrictRotatingHandler(RotatingFileHandler):
    def handleError(self, record):
        # StreamHandler normally swallows disk errors. Let the listener select
        # its independent fallback and publish a health notice instead.
        raise


class _UTCFormatter(logging.Formatter):
    converter = time.gmtime


def _file_handler(path, max_bytes, backups):
    handler = _StrictRotatingHandler(path, maxBytes=max_bytes, backupCount=backups,
                                     encoding='utf-8')
    handler.setFormatter(_UTCFormatter(
        '%(asctime)s.%(msecs)03dZ %(levelname)s %(name)s '
        'pid=%(process)d thread=%(threadName)s session=%(session_id)s '
        'role=%(device_role)s port=%(port)s attempt=%(attempt_id)s '
        'board=%(board)s capture=%(capture_generation)s | %(message)s',
        datefmt='%Y-%m-%dT%H:%M:%S'))
    return handler


class _QueueHandler(logging.Handler):
    def __init__(self, session, capacity):
        super().__init__()
        self.session = session
        self.capacity = max(1, capacity)
        self.pending = deque()
        self.condition = threading.Condition()
        self.accepting = True
        self.repeated = OrderedDict()
        self.dropped = 0
        self.loss_reported = False

    def emit(self, record):
        try:
            record = copy.copy(record)
            record.msg = record.getMessage()[:MESSAGE_LIMIT]
            record.args = ()
            if record.exc_info:
                record.exc_text = ''.join(traceback.format_exception(*record.exc_info))[-TRACEBACK_LIMIT:]
                record.exc_info = None  # Do not retain worker stacks/arrays in the queue.
            record.session_id = self.session.session_id
            for field in ('device_role', 'port', 'attempt_id', 'board', 'capture_generation'):
                if not hasattr(record, field):
                    setattr(record, field, '-')
            with self.condition:
                if not self.accepting:
                    return
                # Limit identical diagnostics, never routine state transitions.
                if record.levelno != logging.INFO:
                    key = (record.name, record.lineno, record.levelno, record.msg,
                           record.port, record.attempt_id, record.capture_generation)
                    now = time.monotonic()
                    previous = self.repeated.pop(key, None)
                    if previous and now - previous[0] < 5:
                        self.repeated[key] = (previous[0], previous[1] + 1, record)
                        return
                    if previous and previous[1]:
                        record.msg += f' [suppressed {previous[1]} identical records]'
                    self.repeated[key] = (now, 0, record)
                    if len(self.repeated) > 512:
                        _, (_, count, old) = self.repeated.popitem(last=False)
                        if count:
                            summary = copy.copy(old)
                            summary.msg = f'Suppressed {count} repeats: {old.msg}'
                            summary.exc_text = None
                            self._append(summary)
                self._append(record)
                self.condition.notify()
        except Exception:
            _emergency('Unable to enqueue diagnostic record')

    def _append(self, record):
        if len(self.pending) >= self.capacity:
            # O(capacity) only on saturation; memory and work remain bounded.
            victim = next((i for i, item in enumerate(self.pending)
                           if item.levelno < logging.WARNING), None)
            if victim is not None and record.levelno >= self.pending[victim].levelno:
                del self.pending[victim]
            else:
                self.dropped += 1
                if record.levelno >= logging.WARNING and not self.loss_reported:
                    self.loss_reported = True
                    _emergency('Log queue full; diagnostic loss. ' + record.msg + '\n' + (record.exc_text or ''))
                return
            self.dropped += 1
        self.pending.append(record)

    def stop(self):
        with self.condition:
            for _, count, record in self.repeated.values():
                if count:
                    summary = copy.copy(record)
                    summary.msg = f'Suppressed {count} repeats: {record.msg}'
                    summary.exc_text = None
                    self._append(summary)
            self.repeated.clear()
            self.accepting = False
            self.condition.notify_all()


@dataclass
class LoggingSession:
    session_id: str
    path: Path | None
    notice: str | None = None

    def __post_init__(self):
        self._restore = []
        self._owners = []
        self._handler = None
        self._thread = None
        self._queue = None
        self._failed = False

    def _write(self, record):
        if self._handler is None:
            if record.levelno >= logging.WARNING:
                _emergency(record.getMessage() + '\n' + (record.exc_text or ''))
            return
        try:
            self._handler.handle(record)
        except Exception:
            if not self._failed:
                self._failed = True
                self.notice = 'File logging unavailable. See stderr for diagnostics.'
                _emergency(self.notice)
            if record.levelno >= logging.WARNING:
                _emergency(record.getMessage() + '\n' + (record.exc_text or ''))

    def _listen(self):
        try:
            while True:
                with self._queue.condition:
                    while not self._queue.pending and self._queue.accepting:
                        self._queue.condition.wait(.5)
                    if not self._queue.pending and not self._queue.accepting:
                        break
                    if not self._queue.pending:
                        continue
                    record = self._queue.pending.popleft()
                self._write(record)
            if self._queue.dropped:
                record = logging.LogRecord('adc_streamer.diagnostics', logging.WARNING,
                                           __file__, 0, f'Log queue discarded {self._queue.dropped} records', (), None)
                record.session_id = self.session_id
                for field in ('device_role', 'port', 'attempt_id', 'board', 'capture_generation'):
                    setattr(record, field, '-')
                self._write(record)
        finally:
            try:
                if self._handler:
                    self._handler.close()
            except Exception:
                _emergency('Failed to close diagnostic log')
            for owner in self._owners:
                owner.close()


def current_session():
    return _state


def configure_logging(directory=None, *, level=None, max_bytes=MAX_BYTES,
                      backups=BACKUPS, keep=KEEP_SESSIONS, capacity=QUEUE_SIZE):
    """Start one session, returning the same session on repeated setup calls."""
    global _state
    with _setup_lock:
        if _state is not None:
            return _state
        requested = str(level or os.environ.get('ADC_STREAMER_LOG_LEVEL', 'INFO')).upper()
        valid = requested in ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')
        session = LoggingSession(uuid.uuid4().hex[:12], None)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
        filename = f'adc_gui_{stamp}_{os.getpid()}.log'
        primary = Path(directory) if directory is not None else Path.home() / '.adc_streamer' / 'logs'
        folders = [primary]
        try:
            folders.append(Path(tempfile.gettempdir()) / 'adc_streamer' / 'logs')
        except OSError:
            _emergency('System temporary directory unavailable')
        for index, folder in enumerate(folders):
            owner = None
            try:
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / filename
                owner = _Ownership(path.with_suffix('.lock'))
                session._handler = _file_handler(path, max_bytes, backups)
                session._owners.append(owner)
                session.path = path
                if index:
                    session.notice = f'Logging to fallback location: {path}'
                try:
                    _prune(folder, keep)
                except OSError:
                    _emergency('Unable to prune old diagnostic logs')
                break
            except OSError:
                if owner:
                    owner.close()
        if session.path is None:
            session.notice = 'File logging unavailable. See stderr for diagnostics.'
            _emergency(session.notice)
        session._old_level, session._old_propagate = _namespace.level, _namespace.propagate
        _namespace.setLevel(getattr(logging, requested) if valid else logging.INFO)
        _namespace.propagate = False
        session._queue = _QueueHandler(session, capacity)
        _namespace.addHandler(session._queue)
        session._thread = threading.Thread(target=session._listen, name='DiagnosticLogWriter', daemon=True)
        session._thread.start()
        _state = session
        logger = get_logger('startup')
        try:
            application_version = version('arduino-adc-streamer')
        except PackageNotFoundError:
            application_version = 'source checkout'
        logger.info('Application startup Python=%s OS=%s app=%s', sys.version.split()[0], platform.platform(), application_version)
        for package in ('PyQt6', 'pyserial', 'numpy', 'scipy', 'pyqtgraph', 'pzt-force-engine'):
            try:
                logger.info('Library %s=%s', package, version(package))
            except PackageNotFoundError:
                logger.debug('Library version unavailable: %s', package)
        if not valid:
            logger.warning('Invalid ADC_STREAMER_LOG_LEVEL=%r; using INFO', requested)
        return session


def shutdown_logging(timeout=3):
    global _state
    with _setup_lock:
        session = _state
        if session is None:
            return
        get_logger('shutdown').info('Application shutdown')
        for restore in reversed(session._restore):
            try:
                restore()
            except Exception:
                _emergency('Could not restore a diagnostic exception/message hook')
        _namespace.removeHandler(session._queue)
        session._queue.stop()
        session._thread.join(timeout)
        if session._thread.is_alive():
            _emergency('Diagnostic drain timed out; writer will finish in background')
        _namespace.setLevel(session._old_level)
        _namespace.propagate = session._old_propagate
        _state = None


def object_context(owner, *, device_role=None):
    """Snapshot scalar identities only; never retain a widget or capture buffer."""
    values = getattr(owner, '__dict__', {})
    role = device_role or values.get('_diagnostic_role')
    port = (values.get('force_serial_port') or values.get('serial_port')) if role == 'force' else (values.get('serial_port') or values.get('force_serial_port'))
    port_values = getattr(port, '__dict__', {})
    session = values.get('force_session') if role == 'force' else (values.get('adc_session') or values.get('force_session'))
    session_values = getattr(session, '__dict__', {})
    return {
        'device_role': role or session_values.get('_diagnostic_role', '-'),
        'port': values.get('_diagnostic_port', session_values.get('_diagnostic_port', port_values.get('_port', '-'))),
        'attempt_id': values.get('_diagnostic_attempt', session_values.get('_diagnostic_attempt', '-')),
        'board': values.get('current_mcu') or session_values.get('_diagnostic_board', values.get('_diagnostic_board', '-')),
        'capture_generation': values.get('_capture_generation', values.get('generation', '-')),
    }


def diagnostic(owner, severity, message, *, status=None, device_role=None):
    """Report at an explicit severity, preserving any current exception locally."""
    name = sys._getframe(1).f_globals.get('__name__', 'application')
    get_logger(name).log(getattr(logging, severity.upper()), str(message),
                         extra=object_context(owner, device_role=device_role), exc_info=sys.exc_info()[0] is not None,
                         stacklevel=2)
    if status is not None:
        owner.log_status(status)


def device_text(owner, line):
    """Observe defined firmware diagnostic prefixes before waiter consumption."""
    if line.startswith(('# ERROR:', '#ERROR', '#ERR ')):
        diagnostic(owner, 'error', f'Device: {line[:2048]}')
    elif line.startswith(('# WARNING:', '#WARN', '#NOT_OK')):
        diagnostic(owner, 'warning', f'Device: {line[:2048]}')
    else:
        diagnostic(owner, 'debug', f'RX {line[:2048]}')


def install_exception_hooks():
    session = current_session()
    if session is None or getattr(session, '_python_hooks', False):
        return
    session._python_hooks = True
    old_sys, old_thread = sys.excepthook, threading.excepthook
    old_warning = warnings.showwarning
    def uncaught(kind, value, tb):
        get_logger('uncaught').critical('Unhandled Python exception', exc_info=(kind, value, tb))
        old_sys(kind, value, tb)
    def thread_uncaught(args):
        get_logger('uncaught').critical('Unhandled thread exception in %s', args.thread.name,
                                        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        old_thread(args)
    def warning(message, category, filename, lineno, file=None, line=None):
        get_logger('warnings').warning('%s:%s %s: %s', filename, lineno, category.__name__, message)
        old_warning(message, category, filename, lineno, file, line)
    sys.excepthook, threading.excepthook = uncaught, thread_uncaught
    warnings.showwarning = warning
    def restore():
        if sys.excepthook is uncaught:
            sys.excepthook = old_sys
        if threading.excepthook is thread_uncaught:
            threading.excepthook = old_thread
        if warnings.showwarning is warning:
            warnings.showwarning = old_warning
    session._restore.append(restore)


def install_qt_handler():
    from PyQt6.QtCore import QtMsgType, qInstallMessageHandler
    session = current_session()
    if session is None or getattr(session, '_qt_hook', False):
        return
    session._qt_hook = True
    guard = threading.local()
    levels = {QtMsgType.QtDebugMsg: logging.DEBUG, QtMsgType.QtInfoMsg: logging.INFO,
              QtMsgType.QtWarningMsg: logging.WARNING, QtMsgType.QtCriticalMsg: logging.ERROR,
              QtMsgType.QtFatalMsg: logging.CRITICAL}
    def handle(kind, context, message):
        if getattr(guard, 'active', False):
            return
        guard.active = True
        try:
            get_logger('qt').log(levels.get(kind, logging.WARNING), '%s: %s', context.category, message)
            if previous:
                previous(kind, context, message)
        finally:
            guard.active = False
    previous = qInstallMessageHandler(handle)
    session._restore.append(lambda: qInstallMessageHandler(previous))
