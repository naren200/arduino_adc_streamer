"""
Status Logging Mixin
====================
GUI-owned status text logging helpers.
"""

from __future__ import annotations

from datetime import datetime

from constants.ui import MAX_LOG_LINES
from diagnostics import get_logger, object_context, current_session


class StatusLoggingMixin:
    """Own the status text widget update behavior."""

    def log_status(self, message: str):
        """Display basic state/outcomes only; diagnostics use module loggers."""
        get_logger('status').info(message, extra=object_context(self))
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.status_text.append(f"[{timestamp}] {message}")

        current_text = self.status_text.toPlainText()
        lines = current_text.split('\n')
        if len(lines) > MAX_LOG_LINES:
            self.status_text.setPlainText('\n'.join(lines[-MAX_LOG_LINES:]))

        self.status_text.verticalScrollBar().setValue(
            self.status_text.verticalScrollBar().maximum()
        )

    def open_logs_folder(self):
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        session = current_session()
        if session is None or session.path is None:
            self.log_status('File logging unavailable.')
            return
        try:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(session.path.parent))):
                raise OSError('Desktop service refused to open the logs folder')
        except Exception:
            get_logger(__name__).exception('Could not open logs folder %s', session.path.parent)
            self.log_status(f'Could not open logs folder: {session.path.parent}')

    def check_logging_health(self):
        session = current_session()
        notice = session.notice if session else None
        if notice and notice != getattr(self, '_logging_notice', None):
            self._logging_notice = notice
            self.log_status(notice)
