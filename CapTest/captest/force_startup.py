"""One widget-independent start-up procedure for both charge backends.

Qualification bounds drift-correction error, not integrated measurement noise.
All confidence statements are per check, including during the adaptive search.
"""
from dataclasses import dataclass, asdict
import copy
import numpy as np

from pzt_force_engine.integration.baseline_stats import (clipped_mean, MAX_DROPPED_FRACTION,
    BASELINE_ESTIMATOR, CLIP_K, MAD_FLOOR_LSB)
from .force_method import fingerprint


MIN_DRIFT_FIT_S=10
MAX_DRIFT_FIT_S=600


@dataclass(frozen=True)
class StartupSettings:
    settle_s: float = 10.
    display_settle_s: float = 3.
    baseline_s: float = 2.
    fit_ladder_s: tuple = (10., 20., 40., 80.)
    check_ladder_s: tuple = (10., 20., 40.)
    minimum_s: float = 30.
    timeout_s: float = 120.
    check_interval_s: float = 1.
    seed_extension_s: float = 1.
    fit_duration_s: float = 30.
    block_s: float = .5
    bootstrap_block_s: float = 2.
    bootstrap_resamples: int = 200
    bootstrap_seed: int = 1741
    z_route: float = 2.58
    z_package: float = 1.96
    budget_n: float = .02
    systematic_n: float = .01
    statistical_n: float = .01
    reference_s: float = 60.
    resolution_n: float = .03
    route_budget_shares: int = 5


def drift_key(backend, gain, gain_source):
    return fingerprint({"basis": backend.basis_hash(), "gain": gain, "gain_source": gain_source})


class SessionDriftFits:
    """Explicit session lifetime; connection changes discard all attached fits."""
    def __init__(self):
        self.records = {}

    def clear(self):
        self.records.clear()

    def put(self, record):
        if record.get('status') not in ('fitted', 'qualified') or not record.get('correction_enabled', True):
            raise ValueError('drift fit is not usable')
        self.records[record['drift_key']] = copy.deepcopy(record)

    def get(self, backend, gain, gain_source):
        key = drift_key(backend, gain, gain_source)
        return copy.deepcopy(self.records.get(key))


def drift_increments(backend, ref, data, record):
    """Signed fitted charge rate, rebased per visit to this run's V_inf."""
    row = record['routes']['%d:%d' % ref]
    if not record.get('correction_enabled', True) or not row.get('correction_enabled', True):
        return np.zeros(len(data['t']))
    t = np.asarray(data['t'])
    dt = np.diff(t, prepend=t[0]) if len(t) else t
    correction = row['q_rate_c_per_s'] * dt
    _, valid = backend.residual(ref, data)
    if backend.method == 'V2' and len(t):
        previous = np.roll(np.asarray(data['volts']), 1)
        a = backend.retained_fraction(ref, previous, t_l=data['t_l'], t_m=data['t_m'])
        delta = backend.baselines[ref] - row['baseline_v']
        correction = correction - backend.polarity * backend.route_polarity.get(ref, 1) * backend.charge_factor(ref, data) * (1 - a) * delta
    return np.where(valid & backend.gate_mask(ref, data), correction, 0.)


def _bootstrap_sd(increments, settings, *, endpoint=False):
    n = len(increments)
    if n < 2:
        return float("inf")
    length = min(n, max(1, round(settings.bootstrap_block_s / settings.block_s)))
    rng = np.random.default_rng(settings.bootstrap_seed)
    starts = rng.integers(0, n - length + 1,
                          (settings.bootstrap_resamples, int(np.ceil(n / length))))
    selected = increments[(starts[..., None] + np.arange(length)).reshape(settings.bootstrap_resamples, -1)[:, :n]]
    q = np.column_stack([np.zeros(settings.bootstrap_resamples), np.cumsum(selected, axis=1)])
    t = np.arange(n + 1) * settings.block_s
    x = t - t.mean()
    slopes = (q[:, -1] / t[-1] if endpoint else (q @ x) / (x @ x))
    return float(slopes.std(ddof=1))


def rate_statistics(t, q, start, end, settings):
    blocks = np.arange(start, end + 1e-8, settings.block_s)
    if len(blocks) < 5 or t[0] > start or t[-1] < end - .05:
        raise ValueError("insufficient samples in drift window")
    values = np.interp(blocks, t, q)
    slope, intercept = np.polyfit(blocks - start, values, 1)
    middle = (start + end) / 2
    early = (np.interp(middle, t, q) - np.interp(start, t, q)) / (middle - start)
    late = (np.interp(end, t, q) - np.interp(middle, t, q)) / (end - middle)
    half_sd = []
    for a, b in ((start, middle), (middle, end)):
        grid = np.arange(a, b + 1e-8, settings.block_s)
        half_sd.append(_bootstrap_sd(np.diff(np.interp(grid, t, q)), settings, endpoint=True))
    return {"rate": float(slope), "sd": _bootstrap_sd(np.diff(values), settings),
            "half_change": float(late - early), "half_sd": float(np.hypot(*half_sd)),
            "line_rms_c": float(np.std(values - (slope * (blocks - start) + intercept))),
            "walk_step_sd_c": float(np.std(np.diff(values), ddof=1))}


def qualify_rates(routes, package, gain, settings):
    gain = abs(gain)
    allowance = gain * settings.systematic_n / settings.route_budget_shares / settings.reference_s
    s1 = True
    for row in routes.values():
        fit, check = row['fit'], row['check']
        delta, uncertainty = check['rate'] - fit['rate'], np.hypot(fit['sd'], check['sd'])
        passed = abs(delta) <= allowance + settings.z_route * uncertainty
        for part in (fit, check):
            passed &= abs(part.get('half_change', 0.)) <= allowance + settings.z_route * part.get('half_sd', 0.)
        row.update(delta_c_per_s=float(delta), delta_sd_c_per_s=float(uncertainty),
                   allowance_c_per_s=allowance, change_not_detected=bool(passed))
        s1 &= passed
    fit, check = package['fit'], package['check']
    delta, uncertainty = check['rate'] - fit['rate'], float(np.hypot(fit['sd'], check['sd']))
    s2 = abs(delta) <= settings.route_budget_shares * allowance + settings.z_package * uncertainty
    resolution = settings.z_package * uncertainty * settings.reference_s / gain
    precision = settings.z_package * fit['sd'] * settings.reference_s / gain
    bound = (abs(delta) + settings.z_package * uncertainty) * settings.reference_s / gain
    checks = {'S1': bool(s1), 'S2': bool(s2), 'R': resolution <= settings.resolution_n,
              'P': precision <= settings.statistical_n}
    return {"qualified": all(checks.values()), "checks": checks, "R_n": resolution,
            "U_corr_n": precision, "D_pkg_n": bound, "delta_package_c_per_s": float(delta),
            "demonstrated_status": ('within_B_sys' if bound <= settings.systematic_n else
                                    'change_not_detected' if s2 else 'drift_changed'),
            "sigma_walk_package_n": check['walk_step_sd_c'] * np.sqrt(settings.reference_s / settings.block_s) / gain,
            "confidence": "per check; no overall adaptive confidence level"}


class ForceStartup:
    MODES = ('unloaded_only', 'continuous_to_weight', 'display_start', 'drift_fit', 'polarity')

    def __init__(self, backend, mode, *, gain, gain_source='initial', settings=None, raw_reference=None):
        if mode not in self.MODES or not np.isfinite(gain) or gain == 0:
            raise ValueError("start-up requires a known mode and a finite nonzero gain")
        self.backend, self.mode, self.gain, self.gain_source = backend, mode, gain, gain_source
        self.settings = settings or StartupSettings()
        if mode == 'drift_fit' and not MIN_DRIFT_FIT_S <= self.settings.fit_duration_s <= MAX_DRIFT_FIT_S:
            raise ValueError("drift fit duration must be 10–600 s")
        self.samples = {}
        self.baselines = {}
        self.fit_step = self.check_step = 0
        self.requested_fit_step = self.requested_check_step = 0
        self.next_check = self.settings.minimum_s
        self.record = {'format': 'captest-startup-drift-1', 'method': backend.method, 'mode': mode,
                       'state': 'running', 'status': 'settling', 'settings': asdict(self.settings),
                       'gain_c_per_n': gain, 'gain_source': gain_source, 'basis_hash': backend.basis_hash(),
                       'drift_key': drift_key(backend, gain, gain_source), 'checks': [], 'warnings': [],
                       'raw_reference': raw_reference, 'correction_kind': 'charge_rate', 'routes': {}}
        self.record['settings'].update(baseline_estimator=BASELINE_ESTIMATOR, clip_k=CLIP_K,
            mad_floor_lsb=MAD_FLOOR_LSB, maximum_dropped_fraction=MAX_DROPPED_FRACTION,
            gate_threshold=backend.gate_threshold,
            route_gates={'%d:%d' % r: g for r, g in backend.route_gates().items()})
        self.record['array_labels'] = (backend.inputs.data['array_labels'] if backend.inputs is not None else
                                      getattr(backend, 'metadata', {}).get('array_labels', {'1': None, '2': None}))
        self.record['scan_signature'] = backend.scan_signature

    def feed(self, samples, *, defer_drift_fit=False):
        self._charge = None
        for ref, data in samples.items():
            if ref not in self.samples:
                self.samples[ref] = {k: np.asarray(v).copy() for k, v in data.items()}
            else:
                for key, value in data.items():
                    self.samples[ref][key] = np.concatenate([self.samples[ref][key], value])
        return self._evaluate(defer_drift_fit=defer_drift_fit)

    def update(self, samples, charge=None):
        """``charge``: optional ungated V1 charge of exactly ``samples`` (``live_charge``),
        to avoid recalculating the whole capture; V2 checks use their own baselines."""
        self.samples = samples
        self._charge = charge
        return self._evaluate()

    def _ends(self):
        if any(r not in self.samples for r in self.backend.routes):
            return np.zeros(0)
        n = min(len(self.samples[r]['t']) for r in self.backend.routes)
        return np.max([np.asarray(self.samples[r].get('sweep_end_s', self.samples[r]['t']))[:n]
                       for r in self.backend.routes], axis=0) if n else np.zeros(0)

    def _prefix(self, end):
        return {r: {k: np.asarray(v)[np.asarray(data['t']) <= end] for k, v in data.items()}
                for r, data in self.samples.items()}

    def _baseline(self, start, end):
        rows, baselines = {}, {}
        lsb = self.backend.span_volts / 4096
        for ref, data in self.samples.items():
            t, v = np.asarray(data['t']), np.asarray(data['volts'])
            select = (t >= start) & (t <= end) & np.asarray(data.get('valid', np.ones(len(t))), bool)
            estimate = clipped_mean(v[select], lsb=lsb)
            rows['%d:%d' % ref] = {**estimate.as_dict(), 'code': estimate.value / lsb, 'units': 'V'}
            baselines[ref] = estimate.value
        return rows, baselines

    def _seeds(self, sweep_index):
        seeds = {}
        for ref, data in self.samples.items():
            valid = np.asarray(data.get('valid', np.ones(len(data['t']))), bool)
            if not valid[sweep_index] or not np.isfinite(data['volts'][sweep_index]):
                return None
            seeds['%d:%d' % ref] = {'sample_index': int(sweep_index), 'timestamp_s': float(data['t'][sweep_index])}
        return seeds

    def _freeze(self, end, index, baselines, rows):
        seeds = self._seeds(index)
        if seeds is None:
            return False
        self.baselines = baselines
        self.backend.baselines = dict(baselines)
        self.record.update(t0=float(end), seeds=seeds, baselines=rows)
        return True

    def _evaluate(self, *, defer_drift_fit=False):
        if self.record['state'] != 'running':
            return self.record
        ends = self._ends()
        if not len(ends):
            return self.record
        latest = float(ends[-1])
        self.record['duration_s'] = latest
        quick = self.mode in ('display_start', 'polarity', 'drift_fit')
        if quick:
            settle = self.settings.display_settle_s
            if latest < settle:
                return self.record
            if 't0' not in self.record:
                for index in range(int(np.searchsorted(ends, settle)), len(ends)):
                    end = float(ends[index])
                    if end > settle + self.settings.seed_extension_s:
                        break
                    rows, baselines = self._baseline(max(0., end - min(settle, self.settings.baseline_s)), end)
                    if self._freeze(end, index, baselines, rows):
                        self.record['baseline_window_s'] = (max(0., end - min(settle, self.settings.baseline_s)), end)
                        for ref, row in rows.items():
                            if row['dropped_fraction'] > MAX_DROPPED_FRACTION:
                                self.record['warnings'].append('spiky baseline on ' + ref)
                        break
                if 't0' not in self.record:
                    if latest >= settle + self.settings.seed_extension_s:
                        self.record.update(state='timed_out', status='capture_error', reason='capture error: no final-sweep seeds')
                    return self.record
            if self.mode != 'drift_fit':
                self.record.update(state='completed', status='completed', duration_s=self.record['t0'])
                return self.record
            target = self.record['t0'] + self.settings.fit_duration_s
            if latest < target:
                self.record['status'] = 'fitting drift'
                return self.record
            if defer_drift_fit:
                self.record['status'] = 'ready_to_fit'
                return self.record
            end = float(ends[np.searchsorted(ends, target)])
            start = self.record['t0']
            check = self._statistics(start, (start + end) / 2, end, self.baselines, self.record['baselines'])
            self.record.update(check, state='completed', status='fitted', duration_s=end,
                               fit_duration_s=self.settings.fit_duration_s, report_only=True)
            # The deployed rate uses the entire requested duration, not its first half.
            charge = self.backend.accumulate_ungated(self._prefix(end))
            for ref, (t, q) in charge.per_route_q.items():
                stats = rate_statistics(t, q, start, end, self.settings)
                self.record['routes']['%d:%d' % ref].update(q_rate_c_per_s=stats['rate'], rate_sd_c_per_s=stats['sd'])
            full = rate_statistics(charge.t, charge.q_proxy, start, end, self.settings)
            self.record['U_corr_n'] = self.settings.z_package * full['sd'] * self.settings.reference_s / abs(self.gain)
            self._deploy_drift(start, (start+end)/2, end, full_window=True)
            return self.record
        cached = None
        if self.backend.method == 'V1':
            cached = getattr(self, '_charge', None)
            if cached is None:
                cached = self.backend.accumulate_ungated(self.samples)
        while self.next_check <= min(latest, self.settings.timeout_s) + 1e-9:
            index = int(np.searchsorted(ends, self.next_check))
            end = float(ends[index])
            available = end - self.settings.settle_s
            fit_ladder, check_ladder = self.settings.fit_ladder_s, self.settings.check_ladder_s
            # Pending growth is applied only when supported by the captured data.
            # Repeating the old window never skips an unused ladder step.
            lf, lc = fit_ladder[self.fit_step], check_ladder[self.check_step]
            requested_fit = fit_ladder[self.requested_fit_step]
            requested_check = check_ladder[self.requested_check_step]
            if requested_fit + lc <= available + 1e-8:
                self.fit_step = self.requested_fit_step
                lf = requested_fit
            if lf + requested_check <= available + 1e-8:
                self.check_step = self.requested_check_step
                lc = requested_check
            self.next_check += self.settings.check_interval_s
            if lf + lc > available + 1e-8:
                continue
            fit_start, fit_end = end - lc - lf, end - lc
            try:
                rows, baselines = self._baseline(fit_start - self.settings.baseline_s, fit_start)
                check = self._statistics(fit_start, fit_end, end, baselines, rows, cached)
                check.update(fit_window_s=(fit_start, fit_end), check_window_s=(fit_end, end),
                             baseline_window_s=(fit_start - self.settings.baseline_s, fit_start))
                self.record['checks'].append(copy.deepcopy(check))
                self.record.update({k: v for k, v in check.items() if k != 'checks'})
                if check['qualified'] and self._freeze(end, index, baselines, rows):
                    self.record.update(state='completed', status='qualified', duration_s=end)
                    self._deploy_drift(fit_start, fit_end, end)
                    return self.record
                if not check['checks_passed']['P']:
                    self.requested_fit_step = max(self.requested_fit_step, min(self.fit_step + 1, len(fit_ladder) - 1))
                if not check['checks_passed']['R']:
                    self.requested_check_step = max(self.requested_check_step, min(self.check_step + 1, len(check_ladder) - 1))
            except (ValueError, ArithmeticError) as exc:
                self.record['last_error'] = str(exc)
        if latest >= self.settings.timeout_s:
            checks = self.record.get('checks_passed', {})
            unresolved = checks and not checks.get('R', False) and all(checks.get(k, False) for k in ('S1', 'S2', 'P'))
            self.record.update(state='insufficient_evidence' if unresolved else 'timed_out',
                               status='rejected', reason='Start-up did not qualify within %g s' % self.settings.timeout_s)
        return self.record

    def _statistics(self, start, middle, end, baselines, baseline_rows, charge=None):
        self.backend.baselines = dict(baselines)
        charge = charge or self.backend.accumulate_ungated(self._prefix(end))
        rows = {}
        for ref, (t, q) in charge.per_route_q.items():
            fit = rate_statistics(t, q, start, middle, self.settings)
            check = rate_statistics(t, q, middle, end, self.settings)
            rows['%d:%d' % ref] = {'fit': fit, 'check': check, 'q_rate_c_per_s': fit['rate'],
                                 'rate_sd_c_per_s': fit['sd'], 'bias_v': 0., 'baseline_v': baselines[ref],
                                 'check_q_rate_c_per_s': check['rate'],
                                 'remaining_q_rate_c_per_s': check['rate'] - fit['rate']}
        package = {'fit': rate_statistics(charge.t, charge.q_proxy, start, middle, self.settings),
                   'check': rate_statistics(charge.t, charge.q_proxy, middle, end, self.settings)}
        qualification = qualify_rates(rows, package, self.gain, self.settings)
        checks = qualification.pop('checks')
        for ref, data in self.samples.items():
            select = (np.asarray(data['t']) >= start) & (np.asarray(data['t']) <= end)
            valid = np.asarray(data.get('valid', np.ones(len(data['t']))), bool)
            report = self.backend.headroom(ref, np.asarray(data['volts'])[select])
            broken = not np.all(valid[select]) or report['saturated'] or report['invalid_input']
            if 'generation' in data:
                broken |= len(np.unique(np.asarray(data['generation'])[select])) > 1
            if broken:
                checks['S1'] = False
                rows['%d:%d' % ref]['capture_problem'] = True
        if any(row['dropped_fraction'] > MAX_DROPPED_FRACTION for row in baseline_rows.values()):
            checks['S1'] = False
        qualification['qualified'] = all(checks.values())
        return {**qualification, 'checks_passed': checks, 'routes': rows, 'package': package,
                'baseline_estimates': baseline_rows,
                'check_raw_q_rate_c_per_s': package['check']['rate'],
                'check_corrected_q_rate_c_per_s': package['check']['rate'] - package['fit']['rate'],
                'rate_error_budget_c_per_s': abs(self.gain) * self.settings.systematic_n / self.settings.reference_s}

    def _deploy_drift(self, start, middle, end, *, full_window=False):
        from . import force_zero
        if full_window and not self.backend.any_gate:
            self.record.update(gated_fit={'status': 'not_applicable', 'gate_threshold': 0}, correction_enabled=True)
            return
        fitted = force_zero.analyse_deployed(self.backend.models, self._prefix(end),
            fit_start=start, fit_end=middle, check_end=end, model_basis=self.backend.basis_hash(),
            signature=self.backend.scan_signature, backend=self.backend,
            polarity=self.backend.polarity, route_polarity=self.backend.route_polarity,
            leakage=self.backend.leakage, span_volts=self.backend.span_volts,
            max_rate_error_c_per_s=abs(self.gain)*self.settings.systematic_n/self.settings.reference_s,
            fit_full_window=full_window)
        self.record['gated_fit'] = fitted
        if not self.backend.any_gate:
            # Rates already use this exact interpolation/polyfit. Statistical
            # qualification replaces the old deterministic rejection criterion.
            self.record['correction_enabled'] = True
            return
        # Per route: a route that fails is left uncorrected; the others keep theirs.
        self.record['correction_enabled'] = bool(fitted['correction_enabled'])
        off = []
        for key, row in self.record['routes'].items():
            gated = fitted['routes'][key]
            row['ungated_q_rate_c_per_s'] = row['q_rate_c_per_s']
            row['q_rate_c_per_s'] = gated['q_rate_c_per_s']
            row['rate_sd_c_per_s'] = gated['rate_sd_c_per_s']
            row['correction_enabled'] = gated['correction_enabled']
            row['gated_outcome'] = gated['outcome']
            row['gated_holdout_removed_fraction'] = gated.get('check_removed_fraction')
            row['gated_holdout_q_rate_c_per_s'] = gated.get('check_corrected_q_rate_c_per_s')
            if not gated['correction_enabled']:
                off.append('%s %s' % (key, 'gate rarely open' if gated['outcome'] == 'gate_closed'
                                      else 'failed'))
        if not self.record['correction_enabled']:
            self.record['warnings'].append('Gated drift: no route qualified; correction off')
        elif off:
            self.record['warnings'].append('Gated drift: no correction for ' + ', '.join(off))

    def cancel(self):
        if self.record['state'] == 'running':
            self.record.update(state='cancelled', status='cancelled')
        return self.record
