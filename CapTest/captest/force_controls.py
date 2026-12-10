"""Shared force selection widgets and persisted, independent tab preferences."""
from PyQt6 import QtWidgets, QtCore

RATE_TOOLTIP = ('Assumes one channel produces the package\'s full calibrated response. '
                'Actual package loading sensitivity depends on how the response is distributed across channels.')


def install(panel, layout, name):
    panel._force_view_name = name
    saved = panel.window.settings.force_views.get(name, {})
    form = QtWidgets.QFormLayout()
    panel.method_combo = QtWidgets.QComboBox()
    panel.method_combo.addItems(['V1', 'V2'])
    panel.method_combo.setCurrentText(saved.get('method', 'V1'))
    panel.gate_spin = QtWidgets.QSpinBox()
    panel.gate_spin.setRange(0, 5)
    panel.gate_spin.setSuffix(' LSB')
    panel.gate_spin.setValue(saved.get('gate', 0))
    panel.gate_spin.setToolTip('Gate for the outer sensors (every position except C)')
    panel.center_gate_spin = QtWidgets.QSpinBox()
    panel.center_gate_spin.setRange(0, 5)
    panel.center_gate_spin.setSuffix(' LSB')
    panel.center_gate_spin.setValue(saved.get('center_gate', saved.get('gate', 0)))
    panel.center_gate_spin.setToolTip('Gate for the center sensor (position C), which may need a higher gate for noise')
    panel.equivalent_rate_label = QtWidgets.QLabel('Equivalent 1-channel loading rate: measured at Start')
    panel.equivalent_rate_label.setWordWrap(True)
    panel.equivalent_rate_label.setToolTip(RATE_TOOLTIP)
    form.addRow('Calculation method', panel.method_combo)
    form.addRow('Gate threshold, outer', panel.gate_spin)
    form.addRow('Gate threshold, center', panel.center_gate_spin)
    form.addRow(panel.equivalent_rate_label)
    layout.addLayout(form)


def remember(panel, **extra):
    panel.window.settings.force_views[panel._force_view_name] = {
        **panel.window.settings.force_views.get(panel._force_view_name, {}),
        'method': panel.method_combo.currentText(), 'gate': panel.gate_spin.value(),
        'center_gate': panel.center_gate_spin.value(), **extra}


def eligibility(combo, source, *, partial=False):
    for i in range(combo.count()):
        issues = source.quality_issues(combo.itemData(i)) if source else ['No electrical source selected']
        if partial and source:
            from .display_package import models_and_reasons
            try:
                models,reasons=models_and_reasons(source,combo.itemData(i));issues=[]
                detail='; '.join('%s: %s'%item for item in reasons.items())
            except ValueError as exc:issues=[str(exc)];detail='; '.join(issues)
        else:detail='; '.join(issues)
        item = combo.model().item(i)
        item.setEnabled(not issues)
        item.setToolTip(detail)


def rates(label, backend, samples, gain, gain_status):
    if not backend.baselines:
        return
    values = backend.equivalent_rates(samples, gain)
    if not values:
        return
    label.setText('Equivalent 1-channel loading rate: max %.3g mN/s (%s d33); %s' % (
        max(values.values()) * 1e3, gain_status,
        ', '.join('%s: %.3g' % (r,v*1e3) for r,v in values.items())))


def drift_report(record, positions, group_id):
    """The Fit drift results (plan 3.7 item 4). A report only: nothing here blocks the fit.

    ``positions`` maps a route ref to its position letter. Rates are force rates
    with the gain used for the fit; the route streams already carry their signs,
    so the package rate is their sum.
    """
    state = record.get('status') or record.get('state', 'unknown')
    head = 'Drift fit: %s | %s %s' % (state, group_id, record.get('method', ''))
    if record.get('state') != 'completed':
        return '\n'.join(filter(None, [head, record.get('reason', ''), *record.get('warnings', [])]))
    settings, gain = record['settings'], record['gain_c_per_n']
    reference = settings['reference_s']
    lines = [head + ' | %g s fit, d33 %+.0f pC/N (%s)' % (record['fit_duration_s'], gain * 1e12,
                                                         record['gain_source']),
             'Per route: rate ± 1 SD; second half minus first half:']
    total = 0.
    for ref, position in positions.items():
        row = record['routes'].get('%d:%d' % ref)
        if row is None:
            lines.append('%s %d:%d: not measured' % (position, *ref))
            continue
        rate, sd = row['q_rate_c_per_s'] / gain, row['rate_sd_c_per_s']
        total += rate
        result = ('capture problem' if row.get('capture_problem') else
                  'no significant change detected' if row['change_not_detected'] else 'drift changed')
        lines.append('%s %d:%d: %+.3f ± %s mN/s; %+.3f mN/s, %s%s' % (
            position, *ref, rate * 1e3, 'n/a' if sd is None else '%.3f' % (sd / abs(gain) * 1e3),
            row['delta_c_per_s'] / gain * 1e3, result, correction_text(row, gain)))
    resolution = record['R_n'] * 1e3
    if record['R_n'] > settings['resolution_n']:
        resolution = '%.1f mN, too noisy to judge drift change' % resolution
    else:
        resolution = '%.1f mN' % resolution
    lines += ['Package: %+.3f mN/s' % (total * 1e3),
              'U_corr %.1f mN and R %s, over %g s' % (record['U_corr_n'] * 1e3, resolution, reference),
              'Halves bound D_pkg %.1f mN: %s' % (record['D_pkg_n'] * 1e3,
                                                  record['demonstrated_status'].replace('_', ' ')),
              'Noise walk %.1f mN (1 SD) over %g s' % (record['sigma_walk_package_n'] * 1e3, reference)]
    gates = settings.get('route_gates') or {}
    if any(gates.values()) or settings.get('gate_threshold'):
        values = sorted(set(gates.values())) if gates else [settings['gate_threshold']]
        text = ('%d LSB' % values[0] if len(values) == 1 else
                ', '.join('%s %d' % (positions.get(tuple(map(int, k.split(':'))), k), g)
                          for k, g in gates.items()) + ' LSB')
        lines.append('Rates are gated fits at %s; the halves, R and D_pkg are ungated.' % text)
    if not record.get('correction_enabled', True):
        lines.append('Correction not usable: no route qualified.')
    return '\n'.join(lines + list(record.get('warnings', [])))


def correction_text(row, gain):
    """'; corrected ...' / '; not corrected (...)' for a gated per-route drift row, else ''."""
    if 'gated_outcome' not in row:
        return ''
    if row['gated_outcome'] == 'gate_closed':
        return '; not corrected (gate rarely open)'
    leftover = row.get('gated_holdout_q_rate_c_per_s')
    removed = row.get('gated_holdout_removed_fraction')
    detail = ''
    if leftover is not None:
        detail = ', %+.3f mN/s left in check half' % (leftover / gain * 1e3)
        if removed is not None:
            detail += ' (%.0f%% removed)' % (100 * removed)
    if row.get('correction_enabled', True):
        return '; corrected' + detail
    return '; not corrected (fit failed%s)' % detail


def corrected_positions(record, positions):
    """Position letters whose drift the record corrects, in package order."""
    if not record or not record.get('correction_enabled', True):
        return []
    routes = record['routes']
    return [position for ref, position in positions.items()
            if (row := routes.get('%d:%d' % ref)) is not None and row.get('correction_enabled', True)]
