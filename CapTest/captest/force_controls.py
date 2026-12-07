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
    panel.equivalent_rate_label = QtWidgets.QLabel('Equivalent 1-channel loading rate: measured at Start')
    panel.equivalent_rate_label.setWordWrap(True)
    panel.equivalent_rate_label.setToolTip(RATE_TOOLTIP)
    form.addRow('Calculation method', panel.method_combo)
    form.addRow('Gate threshold', panel.gate_spin)
    form.addRow(panel.equivalent_rate_label)
    layout.addLayout(form)


def remember(panel, **extra):
    panel.window.settings.force_views[panel._force_view_name] = {
        **panel.window.settings.force_views.get(panel._force_view_name, {}),
        'method': panel.method_combo.currentText(), 'gate': panel.gate_spin.value(), **extra}


def eligibility(combo, source):
    for i in range(combo.count()):
        issues = source.quality_issues(combo.itemData(i)) if source else ['No electrical source selected']
        item = combo.model().item(i)
        item.setEnabled(not issues)
        item.setToolTip('; '.join(issues))


def rates(label, backend, samples, gain, gain_status):
    if not backend.baselines:
        return
    values = backend.equivalent_rates(samples, gain)
    if not values:
        return
    label.setText('Equivalent 1-channel loading rate: max %.3g mN/s (%s d33); %s' % (
        max(values.values()) * 1e3, gain_status,
        ', '.join('%s: %.3g' % (r,v*1e3) for r,v in values.items())))
