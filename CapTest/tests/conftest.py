import sys
import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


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
