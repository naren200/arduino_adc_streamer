"""Small reusable timing form, persisted with the owning acquisition tab."""
from PyQt6 import QtWidgets

from . import acquisition_timing as timing, protocol


class AcquisitionTimingPanel(QtWidgets.QGroupBox):
    def __init__(self, window, name, *, park=False, changed=None):
        super().__init__('Acquisition timing')
        self.window, self.name, self.changed = window, name, changed
        self.widgets = {}
        form = QtWidgets.QFormLayout(self)
        form.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        self.spi_spin = QtWidgets.QDoubleSpinBox();self.spi_spin.setDecimals(6)
        lo, hi, _ = window.driver.spi_range
        self.spi_spin.setRange(lo / 1e6, hi / 1e6);self.spi_spin.setSuffix(' MHz')
        self.actual_label = QtWidgets.QLabel()
        row = QtWidgets.QHBoxLayout();row.addWidget(self.spi_spin);row.addWidget(self.actual_label)
        form.addRow('SPI clock', row);self.widgets['spi_clock_hz'] = self.spi_spin
        for key, label, maximum, suffix in [('gap_ns','Gap',100_000,' ns'),
                ('first_clock_delay_ns','First-clock delay',1000,' ns'),
                ('park_us','Park on Vmid before burst',10_000,' us')]:
            if key == 'park_us' and not park:continue
            widget = QtWidgets.QSpinBox();widget.setRange(0, maximum);widget.setSuffix(suffix)
            self.widgets[key] = widget;form.addRow(label, widget)
        self.apply_settings(window.settings)
        for widget in self.widgets.values():widget.valueChanged.connect(self._remember)

    def values(self):
        return {k: round(w.value() * 1e6) if k == 'spi_clock_hz' else w.value() for k, w in self.widgets.items()}

    def apply_settings(self, settings):
        values = timing.values(settings, self.name, park='park_us' in self.widgets)
        for key, widget in self.widgets.items():
            widget.blockSignals(True);widget.setValue(values[key] / 1e6 if key == 'spi_clock_hz' else values[key]);widget.blockSignals(False)
        self._actual()

    def _actual(self):
        actual = protocol.actual_spi_hz(self.spi_spin.value() * 1e6)
        self.actual_label.setText('runs at %.6g MHz' % (actual / 1e6))

    def _remember(self, *_):
        self.window.settings.acquisition_timing[self.name] = self.values()
        self._actual()
        if self.changed:self.changed()
