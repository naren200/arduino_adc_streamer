"""Graph refreshes should not recompute frozen indicators or queue unchanged status."""
from types import SimpleNamespace

from captest import force_display as fd, force_controls, force_display_panel
from test_gui_force_display import app, window
from test_force_display_v2 import fixture


def test_frozen_loading_rate_indicator_is_computed_once_per_run(window, monkeypatch):
    panel = window.force_display
    params, samples = fixture()
    frame = fd.calculate_frame(params, samples)
    panel.parameters = params
    session = dict(parameters=params, backend=params.backend(), startup=SimpleNamespace(samples=samples),
        saved_path=None, mode='display_start')
    panel.run_session = SimpleNamespace(**session)
    calls = []
    monkeypatch.setattr(force_controls, 'rates', lambda *args: calls.append(True))
    panel._draw(frame);panel._draw(frame);panel._draw(frame)
    assert len(calls) == 1
    panel.run_session = SimpleNamespace(**session)
    panel._draw(frame)
    assert len(calls) == 2
    panel.run_session = None


def test_unchanged_worker_status_is_not_enqueued_on_every_poll(window):
    class Session:
        simulated = False
        status = 'Force is live'
        frame = None
        error = ''
        capture = SimpleNamespace(config=SimpleNamespace(routes=(), wire_routes=()))
        def start(self):self.count = 0
        def tick(self):
            self.count += 1
            return self.count < 1000
        def finish(self):pass

    worker = force_display_panel.DisplayWorker(Session(), window.force_display)
    messages = []
    worker.status.connect(messages.append)
    worker.run()
    assert messages.count('Force is live') == 1
