"""Force Display rate planning; predictions are not hardware measurements."""
import math

import numpy as np

from . import capture, protocol
from pzt_force_engine.boards.testboard_7953.v2 import switch_delay
from pzt_force_engine.boards.testboard_7953.v2.force import MAX_LEAK_RATIO

MIN_RATE_HZ = 500.
MAX_RATE_HZ = 20_000.  # Streaming throughput at this ceiling is unverified on hardware.
DEFAULT_RATE_HZ = 600.
FRAME_EXTRA_S = .58e-6  # Same measured-overhead model as Force Calibration's rate label.


def frame_period_s(spi_clock_hz, gap_ns):
    return 16 / protocol.actual_spi_hz(spi_clock_hz) + gap_ns * 1e-9 + FRAME_EXTRA_S


def base_sweep_s(scan):
    # Deliberately retain the calibration label's model, including its eight frames.
    return (2 * len(scan.routes) + 8) * frame_period_s(scan.spi_clock_hz, scan.gap_ns)


def package_timing(inputs, method, *, spi_clock_hz=20_000_000, gap_ns=200,
                   first_clock_delay_ns=25):
    """V1 owns its fitted schedule; global Settings and calibration lag do not apply."""
    if method == 'V1':
        parts = dict(p.split('=', 1) for p in inputs.data['acquisition']['signature'].split(';') if '=' in p)
        try:
            return {k: int(parts[k]) for k in ('spi_clock_hz', 'gap_ns', 'first_clock_delay_ns')}
        except (KeyError, ValueError) as exc:
            raise capture.CaptureError('Obsolete V1 acquisition signature; repeat the capacitance fit') from exc
    return dict(spi_clock_hz=int(spi_clock_hz), gap_ns=int(gap_ns),
                first_clock_delay_ns=int(first_clock_delay_ns))


def scan_for_rate(routes, rate_hz=DEFAULT_RATE_HZ, **timing):
    scan = capture.ScanConfig.for_routes(routes, **timing)
    base = base_sweep_s(scan)
    upper = min(MAX_RATE_HZ, 1 / base)
    if not math.isfinite(rate_hz) or not MIN_RATE_HZ <= rate_hz <= upper:
        raise capture.CaptureError('Sampling rate must be %.3g–%.6g kHz: 500 Hz leak-policy floor; '
            '20 kHz ceiling (throughput unverified on hardware); zero-lag sweep limit %.6g kHz at this SPI'
            % (MIN_RATE_HZ / 1e3, upper / 1e3, 1 / base / 1e3))
    lag = min(1_000_000, max(0, round((1 / rate_hz - base) * 1e6)))
    return capture.ScanConfig.for_routes(routes, lag_us=lag, **timing)


def prediction(scan, method, requested_hz, per_adc=None):
    frame = frame_period_s(scan.spi_clock_hz, scan.gap_ns)
    period = base_sweep_s(scan) + scan.lag_us * 1e-6
    routes = {}
    for ref in scan.routes:
        if method == 'V2':
            delta = (per_adc[str(ref[0])]['delta_v2_s'] if per_adc else
                     switch_delay.estimate(switch_delay.LpspiClock.from_divider_formula(scan.spi_clock_hz)).delta_mux_s)
        else:
            delta = protocol.mux_select_delay_s(scan.first_clock_delay_ns, scan.spi_clock_hz)
        tm = frame - delta
        if tm <= 0:
            raise capture.CaptureError('Predicted connected time must be positive')
        routes['%d:%d' % ref] = dict(t_m_s=tm, t_l_s=period - tm)
    return dict(sampling_rate_requested_hz=float(requested_hz), sampling_rate_achieved_hz=1 / period,
                base_sweep_s=base_sweep_s(scan), sweep_period_s=period, lag_us=scan.lag_us,
                predicted=routes, measured_median={},
                prediction_source='calibration frame model; unverified on hardware',
                v2_delta_source='capv2timing' if per_adc else 'divider formula and assumed software launch',
                throughput_verified_on_hardware=False)


def validate_v2(scan, models, positions, sampling):
    """Use the same leak/range guard as runtime, before capstart can be sent."""
    from .force_timing import V2CaptureTiming
    check = V2CaptureTiming(scan, {})
    warnings = []
    for ref, model in models.items():
        row = sampling['predicted']['%d:%d' % ref]
        try:
            warnings.extend(check.validate({ref: model}, {ref: {
                't_l': np.array([row['t_l_s']]), 't_m': np.array([row['t_m_s']])}}))
        except capture.CaptureError as exc:
            minimum = 1 / (MAX_LEAK_RATIO * model.params.r_l_ohm * model.params.c_pz_f + row['t_m_s'])
            raise capture.CaptureError('%s (%d:%d): lowest valid rate %.6g kHz for R_l %.6g Gohm; %s'
                % (positions[ref], *ref, minimum / 1e3, model.params.r_l_ohm / 1e9, exc)) from exc
    return warnings


def spi_warnings(inputs, refs, spi_clock_hz, positions):
    actual = protocol.actual_spi_hz(spi_clock_hz)
    warnings = []
    for ref in refs:
        bounds = inputs._entries['%d:%d' % ref].get('spi_hz_range')
        if bounds and not bounds[0] <= actual <= bounds[1]:
            warnings.append('%s (%d:%d) SPI extrapolation: actual %.6g MHz outside fitted %.6g–%.6g MHz'
                % (positions[ref], *ref, actual / 1e6, bounds[0] / 1e6, bounds[1] / 1e6))
    return warnings


def measured_medians(samples, method):
    result = {}
    for ref, data in samples.items():
        row = {}
        for field, key in (('t_l_s', 't_l' if method == 'V2' else 'toff'),
                           ('t_m_s', 't_m' if method == 'V2' else 'tc')):
            values = np.asarray(data.get(key, []))
            values = values[np.isfinite(values) & (values > 0)]
            row[field] = float(np.median(values)) if len(values) else None
        result['%d:%d' % ref] = row
    return result
