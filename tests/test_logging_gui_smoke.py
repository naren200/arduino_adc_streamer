"""Exercise real GUI composition and asynchronous failure with no hardware."""
import json
import os
from pathlib import Path
import subprocess
import sys


def test_real_gui_logging_and_connection_failure(tmp_path):
    repo = str(Path(__file__).resolve().parents[1])
    script = '''
import json, pathlib, sys, time
sys.path.insert(0, sys.argv[1])
home = pathlib.Path(sys.argv[2])
pathlib.Path.home = classmethod(lambda cls: home)
import serial, serial.tools.list_ports
serial.tools.list_ports.comports = lambda: []
import adc_gui
adc_gui.load_device_config = lambda: {'auto_connect': False}
from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtGui import QFontDatabase, QFont
QMessageBox.critical = lambda *args: None
from diagnostics import configure_logging, shutdown_logging, install_qt_handler
session = configure_logging()
install_qt_handler()
app = QApplication([])
font_dir = pathlib.Path('C:/Windows/Fonts')
for name in ('segoeui.ttf', 'cour.ttf'):
    if (font_dir / name).exists():
        QFontDatabase.addApplicationFont(str(font_dir / name))
app.setFont(QFont('Segoe UI', 9))
window = adc_gui.ADCStreamerGUI()
window.show()
def busy(*args, **kwargs):
    raise OSError('smoke port busy detail')
serial.Serial = busy
window._start_adc_connect('COM_LOG_TEST', on_connected=lambda outcome: None,
                         on_failed=window._on_manual_adc_connect_failed)
deadline = time.monotonic() + 5
while 'Connection failed' not in window.status_text.toPlainText() and time.monotonic() < deadline:
    app.processEvents()
    time.sleep(.01)
status = window.status_text.toPlainText()
assert 'Connection failed' in status, status
assert 'smoke port busy detail' not in status
assert 'Traceback' not in status
assert window.open_logs_btn.text() == 'Open Logs Folder'
window.status_text.parentWidget().grab().save(str(home / 'logging_gui.png'))
from constants.ui import MAX_LOG_LINES
for index in range(MAX_LOG_LINES + 3):
    window.log_status(f'Basic status {index}')
assert len(window.status_text.toPlainText().splitlines()) == MAX_LOG_LINES
window.close()
app.processEvents()
shutdown_logging()
text = session.path.read_text(encoding='utf-8')
assert 'OSError: smoke port busy detail' in text
assert 'COM_LOG_TEST' in text and 'Application shutdown' in text
assert text.index('Connection worker stopping') < text.index('Application shutdown')
print(json.dumps({'path': str(session.path), 'screenshot': str(home / 'logging_gui.png')}))
'''
    result = subprocess.run([sys.executable, '-c', script, repo, str(tmp_path)],
                            cwd=tmp_path, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr + result.stdout
    details = json.loads(result.stdout.strip().splitlines()[-1])
    assert Path(details['path']).exists()
    assert Path(details['screenshot']).exists()


def test_failed_startup_is_flushed(tmp_path, monkeypatch):
    import pytest
    import adc_gui
    import diagnostics
    from diagnostics import runtime
    monkeypatch.setattr(diagnostics, 'configure_logging', lambda: runtime.configure_logging(tmp_path))
    class FailedApplication:
        def __init__(self, _args):
            raise RuntimeError('startup sentinel')
    monkeypatch.setattr(adc_gui, 'QApplication', FailedApplication)
    with pytest.raises(RuntimeError, match='startup sentinel'):
        adc_gui.main()
    assert runtime.current_session() is None
    text = next(tmp_path.glob('*.log')).read_text(encoding='utf-8')
    assert 'RuntimeError: startup sentinel' in text
    assert 'Application shutdown' in text
