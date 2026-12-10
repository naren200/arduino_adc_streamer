import sys
import os
import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def qt_application_lifetime():
    """Keep one QApplication alive while module fixtures release their local references.

    Windows Qt workers/timers may still have deferred deletions between modules;
    destroying and recreating the application there corrupts native object state.
    """
    try:
        from PyQt6.QtWidgets import QApplication
    except ImportError:
        yield None
        return
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture(autouse=True)
def confirm_simulated_arrays(request, monkeypatch):
    """Existing GUI scenarios accept the connection dialog with explicit simulator labels."""
    from captest.array_labels_panel import ConnectedArrays

    def confirm(controller):
        controller.apply({"1": "TEST-1", "2": "TEST-2"})
        for panel in (controller.window.force_panel, controller.window.force_display):
            if panel is not None:
                panel.pzt_combo.setCurrentIndex(0)
        return True

    monkeypatch.setattr(ConnectedArrays, "confirm", confirm)
