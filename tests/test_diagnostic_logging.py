"""Persistent diagnostics and failure behavior without real devices."""
import io
import logging
from pathlib import Path
import sys
import subprocess
import threading
from types import SimpleNamespace

import pytest

from diagnostics import runtime as d


@pytest.fixture(autouse=True)
def stop_logging():
    d.shutdown_logging()
    yield
    d.shutdown_logging()


def contents(session):
    d.shutdown_logging()
    return session.path.read_text(encoding='utf-8')


def test_session_is_idempotent_and_preserves_root(tmp_path):
    root_handlers = logging.getLogger().handlers[:]
    session = d.configure_logging(tmp_path)
    assert d.configure_logging(tmp_path) is session
    d.get_logger('test').info('ready Ω')
    text = contents(session)
    assert text.count('ready Ω') == 1
    assert f'session={session.session_id}' in text
    assert 'port=-' in text and 'attempt=-' in text and 'capture=-' in text
    assert 'Z INFO adc_streamer.test pid=' in text
    assert logging.getLogger().handlers == root_handlers
    assert not session._thread.is_alive()


def test_explicit_diagnostic_does_not_display_details(tmp_path, monkeypatch):
    from gui.status_logging import StatusLoggingMixin
    class Scroll:
        def maximum(self): return 0
        def setValue(self, _value): pass
    class Text:
        def __init__(self): self.lines = []
        def append(self, text): self.lines.append(text)
        def toPlainText(self): return '\n'.join(self.lines)
        def setPlainText(self, text): self.lines = text.split('\n')
        def verticalScrollBar(self): return Scroll()
    class Owner(StatusLoggingMixin):
        def __init__(self):
            self.status_text = Text()
            self._diagnostic_role = 'adc'
            self._diagnostic_port = 'COM9'
            self._diagnostic_attempt = 'try1'
            self._capture_generation = 7
    owner = Owner()
    session = d.configure_logging(tmp_path)
    owner.log_status('Connected')
    try:
        raise OSError('sensitive failure detail')
    except OSError:
        d.diagnostic(owner, 'error', 'Connection error', status='Connection failed. See log for details.')
    d.diagnostic(owner, 'warning', 'diagnostic warning only')
    gui = owner.status_text.toPlainText()
    assert 'Connected' in gui and 'Connection failed' in gui
    assert 'sensitive' not in gui and 'warning only' not in gui and 'Traceback' not in gui
    monkeypatch.setattr('gui.status_logging.MAX_LOG_LINES', 3)
    for index in range(5):
        owner.log_status(f'Basic status {index}')
    assert len(owner.status_text.lines) == 3
    assert all(line.startswith('[') for line in owner.status_text.lines)
    text = contents(session)
    assert 'OSError: sensitive failure detail' in text
    assert 'role=adc port=COM9 attempt=try1' in text and 'capture=7' in text


def test_level_validation_and_debug_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv('ADC_STREAMER_LOG_LEVEL', 'invalid')
    session = d.configure_logging(tmp_path)
    d.get_logger('test').debug('hidden debug')
    text = contents(session)
    assert 'Invalid ADC_STREAMER_LOG_LEVEL' in text and 'hidden debug' not in text
    monkeypatch.setenv('ADC_STREAMER_LOG_LEVEL', 'DEBUG')
    session = d.configure_logging(tmp_path)
    d.get_logger('test').debug('visible debug')
    assert 'visible debug' in contents(session)


def test_rotation_and_retention_preserve_active_sets(tmp_path):
    active = tmp_path / 'adc_gui_000_active.log'
    active.write_text('active')
    owner = d._Ownership(active.with_suffix('.lock'))
    try:
        for index in range(3):
            (tmp_path / f'adc_gui_001_old{index}.log').write_text('old')
        session = d.configure_logging(tmp_path, max_bytes=512, backups=2, keep=1)
        for index in range(20):
            d.get_logger('rotation').info('%s %s', index, 'x' * 180)
        d.shutdown_logging()
        assert active.read_text() == 'active'
        assert len(list(tmp_path.glob('adc_gui_001_old*.log'))) == 1
        assert len(list(tmp_path.glob(session.path.name + '.*'))) == 2
    finally:
        owner.close()


def test_startup_fallback_and_unavailable_sink(tmp_path, monkeypatch):
    blocked = tmp_path / 'file'
    blocked.write_text('not a directory')
    monkeypatch.setattr(d.tempfile, 'gettempdir', lambda: str(tmp_path / 'temp'))
    session = d.configure_logging(blocked)
    assert session.path.is_relative_to(tmp_path / 'temp')
    assert 'fallback' in session.notice
    d.shutdown_logging()
    monkeypatch.setattr(d, '_file_handler', lambda *args: (_ for _ in ()).throw(OSError('no disk')))
    stderr = io.StringIO()
    monkeypatch.setattr(sys, 'stderr', stderr)
    session = d.configure_logging(tmp_path / 'other')
    d.get_logger('test').error('failure with no disk')
    d.shutdown_logging()
    assert session.path is None and 'unavailable' in session.notice
    assert 'failure with no disk' in stderr.getvalue()


@pytest.mark.parametrize('failure', ['write', 'rotation'])
def test_runtime_disk_failure_is_contained(tmp_path, monkeypatch, failure):
    session = d.configure_logging(tmp_path)
    if failure == 'write':
        monkeypatch.setattr(session._handler, 'emit', lambda record: (_ for _ in ()).throw(OSError('disk full')))
    else:
        session._handler.maxBytes = 1
        monkeypatch.setattr(session._handler, 'doRollover', lambda: (_ for _ in ()).throw(OSError('rotation blocked')))
    stderr = io.StringIO()
    monkeypatch.setattr(sys, 'stderr', stderr)
    d.get_logger('test').error('lost connection')
    d.shutdown_logging()
    assert 'unavailable' in session.notice
    assert 'lost connection' in stderr.getvalue()


def test_bounded_queue_prefers_failures_and_reports_loss():
    session = d.LoggingSession('session', None)
    handler = d._QueueHandler(session, 2)
    def emit(level, msg):
        record = logging.LogRecord('test', level, __file__, 1, msg, (), None)
        handler.handle(record)
    emit(logging.DEBUG, 'debug')
    emit(logging.INFO, 'info')
    emit(logging.ERROR, 'failure')
    assert len(handler.pending) == 2
    assert [r.msg for r in handler.pending] == ['info', 'failure']
    emit(logging.ERROR, 'second failure')
    emit(logging.ERROR, 'third failure')
    assert handler.dropped == 3
    assert handler.loss_reported
    handler.stop()


def test_repeat_summaries_and_traceback_lifetime(tmp_path):
    session = d.configure_logging(tmp_path)
    try:
        raise ValueError('original traceback')
    except ValueError:
        for _ in range(6):
            d.diagnostic(None, 'warning', 'repeated warning')
    text = contents(session)
    assert 'Suppressed 5 repeats' in text
    assert 'ValueError: original traceback' in text
    assert not session._queue.pending


def test_python_hooks_capture_and_restore(tmp_path, monkeypatch):
    calls = []
    old = lambda *args: calls.append(args)
    monkeypatch.setattr(sys, 'excepthook', old)
    old_thread = lambda args: calls.append(args)
    monkeypatch.setattr(threading, 'excepthook', old_thread)
    session = d.configure_logging(tmp_path)
    d.install_exception_hooks()
    d.install_exception_hooks()
    try:
        raise RuntimeError('uncaught sentinel')
    except RuntimeError:
        sys.excepthook(*sys.exc_info())
    thread = threading.Thread(target=lambda: (_ for _ in ()).throw(ValueError('thread sentinel')))
    thread.start()
    thread.join()
    text = contents(session)
    assert 'uncaught sentinel' in text and 'thread sentinel' in text
    assert calls and sys.excepthook is old and threading.excepthook is old_thread


def test_qt_warning_handler_and_rules_are_preserved(tmp_path, monkeypatch):
    from PyQt6.QtCore import qWarning, qInstallMessageHandler
    calls = []
    previous = qInstallMessageHandler(lambda *args: calls.append(args))
    monkeypatch.setenv('QT_LOGGING_RULES', 'custom.category.debug=false')
    try:
        session = d.configure_logging(tmp_path)
        d.install_qt_handler()
        qWarning('Qt diagnostic sentinel')
        assert 'Qt diagnostic sentinel' in contents(session)
        assert calls
        import os
        assert os.environ['QT_LOGGING_RULES'] == 'custom.category.debug=false'
    finally:
        qInstallMessageHandler(previous)


def test_status_bound_and_folder_action(tmp_path, monkeypatch):
    from gui.status_logging import StatusLoggingMixin
    from PyQt6.QtGui import QDesktopServices
    owner = SimpleNamespace(log_status=lambda text: statuses.append(text))
    statuses, urls = [], []
    session = d.configure_logging(tmp_path)
    monkeypatch.setattr(QDesktopServices, 'openUrl', lambda url: urls.append(url.toLocalFile()) or False)
    StatusLoggingMixin.open_logs_folder(owner)
    assert Path(urls[0]) == session.path.parent
    assert str(session.path.parent) in statuses[0]
    assert 'Could not open logs folder' in contents(session)


@pytest.mark.parametrize('role', ['adc', 'force'])
def test_connect_worker_keeps_original_exception_once(tmp_path, role):
    from serial_communication.serial_connect_worker import SerialConnectWorker
    from serial_communication.adc_connection_workflow import ADCConnectionWorkflow
    from serial_communication.force_connection_workflow import ForceConnectionWorkflow
    class BrokenSession:
        def connect(self, port):
            raise OSError('port busy sentinel')
    session = d.configure_logging(tmp_path)
    worker = SerialConnectWorker(ADCConnectionWorkflow() if role == 'adc' else ForceConnectionWorkflow())
    worker.submit(BrokenSession(), 'COM404', **({'mcu_detection_timeout': .1} if role == 'adc' else {}))
    worker._queue.put(None)
    worker.run()
    text = contents(session)
    assert text.count('OSError: port busy sentinel') == 1
    assert f'role={role} port=COM404 attempt=' in text
    assert 'Connection failed after' in text


def test_child_traceback_reaches_parent_file(tmp_path):
    from serial_communication.isolated_reader import IsolatedRawReader
    session = d.configure_logging(tmp_path)
    with pytest.raises(OSError):
        IsolatedRawReader(replay={'invalid_replay_option': True})
    text = contents(session)
    assert 'Reader child pid=' in text and 'TypeError:' in text
    assert 'invalid_replay_option' in text and 'Traceback' in text


def test_import_has_no_logging_side_effects(tmp_path):
    repo = str(Path(__file__).resolve().parents[1])
    code = '''
import pathlib, sys
sys.path.insert(0, sys.argv[1])
pathlib.Path.home = classmethod(lambda cls: pathlib.Path(sys.argv[2]))
import adc_gui
from diagnostics import current_session
assert current_session() is None
assert not (pathlib.Path.home() / '.adc_streamer' / 'logs').exists()
'''
    result = subprocess.run([sys.executable, '-c', code, repo, str(tmp_path)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_retention_excludes_another_process(tmp_path):
    code = '''
import sys
from diagnostics import configure_logging, shutdown_logging
session = configure_logging(sys.argv[1])
print(session.path, flush=True)
sys.stdin.readline()
shutdown_logging()
'''
    child = subprocess.Popen([sys.executable, '-c', code, str(tmp_path)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
    try:
        child_path = Path(child.stdout.readline().strip())
        assert child_path.is_file()
        session = d.configure_logging(tmp_path, keep=0)
        assert child_path.exists() and session.path != child_path
        d.shutdown_logging()
        _out, errors = child.communicate('\n', timeout=10)
        assert child.returncode == 0, errors
        d.configure_logging(tmp_path, keep=0)
        assert not child_path.exists()
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=5)


def test_shutdown_is_bounded_and_closes_after_slow_writer_finishes(tmp_path, monkeypatch):
    session = d.configure_logging(tmp_path)
    entered, release = threading.Event(), threading.Event()
    emit = session._handler.emit
    def slow(record):
        entered.set()
        release.wait(5)
        emit(record)
    monkeypatch.setattr(session._handler, 'emit', slow)
    d.get_logger('test').info('pending sentinel')
    assert entered.wait(3)
    try:
        d.shutdown_logging(timeout=.01)
        assert session._thread.is_alive()
        assert not session._owners[0].handle.closed
    finally:
        release.set()
        session._thread.join(3)
    assert session._owners[0].handle.closed
    assert 'pending sentinel' in session.path.read_text(encoding='utf-8')


def test_missing_system_temp_directory_is_contained(tmp_path, monkeypatch):
    blocked = tmp_path / 'file'
    blocked.write_text('blocked')
    monkeypatch.setattr(d.tempfile, 'gettempdir', lambda: (_ for _ in ()).throw(OSError('no temporary directory')))
    session = d.configure_logging(blocked)
    assert session.path is None and 'unavailable' in session.notice


def test_firmware_failure_is_logged_before_waiter_consumes_it(tmp_path):
    from serial_communication.adc_session import ADCSessionController
    session = d.configure_logging(tmp_path)
    transport = ADCSessionController(None, None, None)
    transport._adc_line_waiters.append({'matcher': lambda line: True, 'consume': True})
    assert transport.handle_text_line('# ERROR: firmware failure sentinel')
    text = contents(session)
    assert 'ERROR adc_streamer.diagnostics.runtime' in text
    assert 'firmware failure sentinel' in text


def test_python_warning_is_logged_and_previous_handler_restored(tmp_path, monkeypatch):
    import warnings
    calls = []
    old_warning = lambda *args: calls.append(args)
    monkeypatch.setattr(warnings, 'showwarning', old_warning)
    session = d.configure_logging(tmp_path)
    d.install_exception_hooks()
    with warnings.catch_warnings():
        warnings.simplefilter('always')
        warnings.warn('Python warning sentinel', RuntimeWarning)
    text = contents(session)
    assert 'RuntimeWarning: Python warning sentinel' in text
    assert calls and warnings.showwarning is old_warning


def test_shutdown_drains_each_archive_once_and_records_failure(tmp_path):
    from file_operations.shutdown import finish_pending_archives
    calls = []
    class Writer:
        def stop(self, timeout):
            calls.append(timeout)
            return {'state': 'failed', 'last_error': 'archive failure sentinel'}
    writer = Writer()
    owner = SimpleNamespace(_archive_writer=writer, _pending_archive_completions=[(writer, {})])
    session = d.configure_logging(tmp_path)
    finish_pending_archives(owner)
    assert len(calls) == 1 and 0 <= calls[0] <= 3
    assert 'archive failure sentinel' in contents(session)


def test_force_context_uses_force_session_when_both_devices_exist(tmp_path):
    adc = SimpleNamespace(_diagnostic_role='adc', _diagnostic_port='COM1', _diagnostic_attempt='adc1')
    force = SimpleNamespace(_diagnostic_role='force', _diagnostic_port='COM2', _diagnostic_attempt='force1')
    owner = SimpleNamespace(adc_session=adc, force_session=force)
    session = d.configure_logging(tmp_path)
    d.diagnostic(owner, 'warning', 'force context sentinel', device_role='force')
    assert 'role=force port=COM2 attempt=force1' in contents(session)
