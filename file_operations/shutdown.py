"""Finish background archive evidence before the application log is closed."""
import time
from diagnostics import diagnostic


def finish_pending_archives(owner, timeout=3):
    writers = [getattr(owner, '_archive_writer', None)]
    writers.extend(writer for writer, _summary in getattr(owner, '_pending_archive_completions', ()))
    seen = set()
    deadline = time.monotonic() + timeout
    for writer in writers:
        if writer is None or id(writer) in seen:
            continue
        seen.add(id(writer))
        try:
            snapshot = writer.stop(timeout=max(0, deadline - time.monotonic()))
            diagnostic(owner, 'warning' if snapshot.get('is_alive') or snapshot.get('state') == 'failed' else 'info',
                       f'Archive shutdown: state={snapshot.get("state")} written={snapshot.get("written_sweeps")} '
                       f'pending={snapshot.get("pending_sweeps")} error={snapshot.get("last_error")}')
        except Exception:
            diagnostic(owner, 'warning', 'Archive shutdown failed')
