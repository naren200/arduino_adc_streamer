"""Discover valid matching drift fits without rewriting their recording evidence."""
import copy
import math
from pathlib import Path

from . import force_evidence as evidence
from .force_startup import drift_key


def read_fit(path, *, kind='saved'):
    from .force_display import FORMAT, DisplayParameters
    from .array_labels import check_format
    path = Path(path)
    body = evidence.read_json(path)
    check_format(body, FORMAT, path.name)
    if not body.get('capture_valid') or not body.get('force_valid') or body.get('error'):
        raise ValueError('capture or force recording failed')
    record = body.get('display_start') or {}
    if (record.get('mode') != 'drift_fit' or record.get('state') != 'completed'
            or record.get('status') not in ('fitted', 'qualified') or not record.get('correction_enabled', True)):
        raise ValueError('no usable completed drift fit')
    params = DisplayParameters.from_json(body['parameters'])
    backend = params.backend()
    if record.get('basis_hash') != backend.basis_hash() or record.get('drift_key') != drift_key(backend, params.d33, params.gain_source):
        raise ValueError('drift fit identity does not match its recorded parameters')
    corrected = 0
    for ref in params.models:
        row = record['routes']['%d:%d' % ref]
        if row.get('correction_enabled', True):
            values = [row['q_rate_c_per_s']]
            if params.method == 'V2':values.append(row['baseline_v'])
            if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
                raise ValueError('invalid fitted correction value')
            corrected += 1
    if not corrected:raise ValueError('no corrected routes')
    completed = record.get('completed_wall_time_s')
    if not isinstance(completed, (int, float)) or not math.isfinite(completed):
        raise ValueError('fit completion time is missing or invalid')
    result = copy.deepcopy(record)
    result['source'] = dict(kind=kind, file=str(path.resolve()), recording_id=evidence.digest(body),
                            created=body.get('created'))
    return result


class SavedDriftFits:
    def __init__(self, directory):
        self.directory = Path(directory)
        self._signature = None
        self.records = {}
        self.errors = []

    def get(self, backend, gain, gain_source):
        paths = sorted(self.directory.glob('*.force.json'))
        signature = []
        for path in paths:
            try:
                stat = path.stat();signature.append((str(path), stat.st_mtime_ns, stat.st_size))
            except OSError:
                signature.append((str(path), None, None))
        signature = tuple(signature)
        if signature != self._signature:
            records, errors = {}, []
            for path in paths:
                try:
                    # Ordinary display runs are not failed drift candidates.
                    body = evidence.read_json(path)
                    if (body.get('display_start') or {}).get('mode') != 'drift_fit':continue
                    record = read_fit(path)
                    key = record['drift_key']
                    if key not in records or record['completed_wall_time_s'] > records[key]['completed_wall_time_s']:
                        records[key] = record
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    errors.append('%s: %s' % (path.name, exc))
            self.records, self.errors, self._signature = records, errors, signature
        return copy.deepcopy(self.records.get(drift_key(backend, gain, gain_source)))
