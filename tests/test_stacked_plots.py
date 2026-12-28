"""Two-array Time Series: stacked plots, single-plot toggle and the Display Array combo."""
import os
import threading
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pyqtgraph as pg
from PyQt6.QtWidgets import QApplication, QComboBox

from config.acquisition_runtime import AcquisitionRuntimeMixin
from data_processing.adc_plotting import ADCPlottingMixin
from data_processing.channel_selection import (
    ArrayScope, ChannelDescriptor, ChannelKind, ChannelSelectionModel, PlotLayout,
)
from gui.array_panel import ArrayPanelMixin
from gui.display_panels import DisplayPanelsMixin


def make_spec(array_id, sample_index):
    return {
        'key': ('A%d' % array_id, 'PZT1_%d' % sample_index), 'label': 'A%d_PZT1_%d' % (array_id, sample_index),
        'kind': 'sensor', 'array_id': array_id, 'array_number': array_id, 'group_id': 'PZT1',
        'placement': 'B', 'sample_indices': [sample_index], 'color_slot': sample_index,
    }


A1_SPECS = [make_spec(1, 0), make_spec(1, 1)]
A2_SPECS = [make_spec(2, 2), make_spec(2, 3)]
SWEEP_COUNT = 5


class Value:
    def __init__(self, value):
        self._value = value

    def value(self):
        return self._value

    def currentText(self):
        return self._value

    def isChecked(self):
        return self._value


class TwoArrayHarness(ADCPlottingMixin, AcquisitionRuntimeMixin, ArrayPanelMixin):
    """Real model and pyqtgraph plots; acquisition state faked just enough for update_plot."""
    MAX_SWEEPS_BUFFER = SWEEP_COUNT

    def __init__(self, arrays=(1, 2)):
        self.arrays = arrays
        self.channel_selection = ChannelSelectionModel()
        self.plot_widget = pg.PlotWidget()
        self.plot_widget_secondary = pg.PlotWidget()
        self.display_array_id = arrays[0]
        self.display_array_combo = QComboBox()
        self.display_array_combo.addItems(['Both', 'Array 1', 'Array 2'])
        self.display_array_combo.currentTextChanged.connect(self.on_display_array_changed)
        self.channel_selection.subscribe(self.on_channel_scope_changed)
        self._init_acquisition_state()
        self.channel_selection.set_channels(
            [ChannelDescriptor.from_spec(spec) for spec in self.get_all_array_channel_specs()])

    def _init_acquisition_state(self):
        self.config = {'channels': [0], 'repeat': 1}
        self.buffer_lock = threading.Lock()
        self.raw_data_buffer = np.arange(SWEEP_COUNT * 4, dtype=np.float32).reshape(SWEEP_COUNT, 4)
        self.sweep_timestamps_buffer = np.arange(SWEEP_COUNT, dtype=np.float64)
        self.sweep_count = self.buffer_write_index = SWEEP_COUNT
        self.samples_per_sweep = 4
        self.is_full_view = False
        self.is_updating_plot = False
        self.device_mode = 'adc'
        self.plot_baselines = {}
        self.window_size_spin = Value(SWEEP_COUNT)
        self.yaxis_units_combo = Value('Values')
        self.yaxis_range_combo = Value('Adaptive')
        self.show_all_repeats_radio = Value(True)
        self.show_average_radio = Value(False)
        self.subtract_baseline_check = Value(False)
        self.status_messages = []
        self._adc_curves = {}

    # -- acquisition seams -------------------------------------------------
    def get_array_descriptor(self):
        return {'sampled_arrays': list(self.arrays), 'sensor_configuration': {}}

    def get_acquisition_channel_specs(self, channels=None, repeat_count=None):
        specs = {1: A1_SPECS, 2: A2_SPECS}
        return [spec for array in self.arrays for spec in specs[array]]

    def get_display_channel_specs(self, channels=None, repeat_count=None):
        return [s for s in self.get_acquisition_channel_specs() if s['array_number'] == self.display_array_id]

    def get_active_data_buffer(self):
        return self.raw_data_buffer

    def get_vref_voltage(self):
        return 3.3

    def update_555_timing_readouts(self, _values):
        pass

    def trigger_plot_update(self):
        pass

    def log_status(self, message):
        self.status_messages.append(message)

    # -- helpers -------------------------------------------------------------
    @staticmethod
    def labels(plot):
        return sorted(item.name() for item in plot.listDataItems())

    def drawn_curve_count(self):
        return sum(len(plot.listDataItems()) for plot in self._time_series_plot_widgets())


class StackedPlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def drawn(self, harness):
        harness.update_plot()
        self.assertEqual(harness.status_messages, [])
        return harness

    def test_stacked_routes_each_array_to_its_own_plot(self):
        harness = self.drawn(TwoArrayHarness())

        self.assertEqual(harness.labels(harness.plot_widget), ['A1_PZT1_0', 'A1_PZT1_1'])
        self.assertEqual(harness.labels(harness.plot_widget_secondary), ['A2_PZT1_2', 'A2_PZT1_3'])

    def test_single_layout_draws_everything_on_the_primary_plot(self):
        harness = TwoArrayHarness()
        harness.channel_selection.set_layout(PlotLayout.SINGLE)

        self.drawn(harness)

        self.assertEqual(len(harness.labels(harness.plot_widget)), 4)
        self.assertEqual(harness.labels(harness.plot_widget_secondary), [])

    def test_switching_layout_moves_curves_without_duplicates(self):
        harness = self.drawn(TwoArrayHarness())

        for layout in (PlotLayout.SINGLE, PlotLayout.STACKED, PlotLayout.SINGLE):
            harness.channel_selection.set_layout(layout)
            self.drawn(harness)
            self.assertEqual(len(harness._adc_curves), 4)
            self.assertEqual(harness.drawn_curve_count(), 4)
        self.assertEqual(harness.labels(harness.plot_widget_secondary), [])

    def test_single_array_board_uses_the_primary_plot_only(self):
        harness = self.drawn(TwoArrayHarness(arrays=(1,)))

        self.assertFalse(harness.channel_selection.is_stacked)
        self.assertEqual(harness.labels(harness.plot_widget), ['A1_PZT1_0', 'A1_PZT1_1'])
        self.assertEqual(harness.labels(harness.plot_widget_secondary), [])

    def test_array_2_scope_draws_only_array_2_channels_on_the_primary_plot(self):
        harness = self.drawn(TwoArrayHarness())

        harness.channel_selection.set_scope(ArrayScope.ARRAY_2)
        self.drawn(harness)

        self.assertEqual(harness.display_array_id, 2)
        self.assertEqual(harness.labels(harness.plot_widget), ['A2_PZT1_2', 'A2_PZT1_3'])
        self.assertEqual(harness.labels(harness.plot_widget_secondary), [])
        self.assertEqual(harness.drawn_curve_count(), 2)

    def test_plot_specs_cover_all_arrays_only_in_both_scope(self):
        harness = TwoArrayHarness()
        self.assertEqual(len(harness.get_plot_channel_specs()), 4)

        harness.channel_selection.set_scope(ArrayScope.ARRAY_2)

        self.assertEqual(harness.get_plot_channel_specs(), A2_SPECS)
        self.assertEqual(len(harness.get_display_channel_specs()), 2)

    def test_deselected_channel_is_not_drawn(self):
        harness = TwoArrayHarness()
        harness.channel_selection.set_selected(A2_SPECS[0]['key'], False)

        self.drawn(harness)

        self.assertEqual(harness.labels(harness.plot_widget_secondary), ['A2_PZT1_3'])

    def test_clear_removes_curves_from_both_plots(self):
        harness = self.drawn(TwoArrayHarness())

        harness._clear_all_plot_curves()

        self.assertEqual(harness._adc_curves, {})
        self.assertEqual(harness.drawn_curve_count(), 0)


class DisplayArrayComboTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_both_entry_maps_to_both_scope_and_back(self):
        harness = TwoArrayHarness()
        combo, model = harness.display_array_combo, harness.channel_selection

        combo.setCurrentText('Array 2')
        self.assertIs(model.scope, ArrayScope.ARRAY_2)
        self.assertEqual(harness.display_array_id, 2)

        combo.setCurrentText('Both')
        self.assertIs(model.scope, ArrayScope.BOTH)
        self.assertEqual(harness.display_array_id, 2)  # keeps the last array as the primary one

    def test_combo_follows_model_scope_changes(self):
        harness = TwoArrayHarness()

        harness.channel_selection.set_scope(ArrayScope.ARRAY_1)
        self.assertEqual(harness.display_array_combo.currentText(), 'Array 1')

        harness.channel_selection.set_scope(ArrayScope.BOTH)
        self.assertEqual(harness.display_array_combo.currentText(), 'Both')

    def test_scope_changes_do_not_echo_back_as_intents(self):
        harness = TwoArrayHarness()
        refreshes = []
        harness._refresh_views_for_display_array = lambda: refreshes.append(True)

        harness.channel_selection.set_scope(ArrayScope.ARRAY_2)
        harness.channel_selection.set_scope(ArrayScope.ARRAY_2)

        self.assertEqual(refreshes, [True])


class PlotLayoutToggleHarness(DisplayPanelsMixin):
    def __init__(self):
        self.channel_selection = ChannelSelectionModel()
        self.plot_widget = pg.PlotWidget()
        self.plot_widget_secondary = pg.PlotWidget()

    def __getattr__(self, name):  # control callbacks the test does not exercise
        return lambda *args, **kwargs: None


def sensor(array_id, placement):
    return ChannelDescriptor(
        key=(array_id, placement), label=f'A{array_id}_{placement}', kind=ChannelKind.SENSOR,
        array_id=array_id, group_id='PZT1', placement=placement)


class PlotLayoutToggleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def build(self):
        harness = PlotLayoutToggleHarness()
        harness.controls = harness.create_visualization_controls()  # owns the chip panel
        return harness

    def test_toggle_is_hidden_and_secondary_plot_off_for_one_array(self):
        harness = self.build()
        harness.channel_selection.set_channels([sensor(1, 'B')])

        self.assertTrue(harness.plot_layout_toggle.isHidden())
        self.assertTrue(harness.plot_widget_secondary.isHidden())

    def test_two_arrays_show_secondary_plot_and_toggle_writes_the_model(self):
        harness = self.build()
        model = harness.channel_selection
        model.set_channels([sensor(1, 'B'), sensor(2, 'B')])

        self.assertFalse(harness.plot_layout_toggle.isHidden())
        self.assertFalse(harness.plot_widget_secondary.isHidden())
        self.assertEqual(harness.plot_widget.plotItem.titleLabel.text, 'Array 1')

        harness.plot_layout_buttons[PlotLayout.SINGLE].click()

        self.assertIs(model.layout, PlotLayout.SINGLE)
        self.assertTrue(harness.plot_widget_secondary.isHidden())
        self.assertEqual(harness.plot_widget.plotItem.titleLabel.text, 'Arrays 1 + 2')

    def test_toggle_follows_model_layout(self):
        harness = self.build()
        harness.channel_selection.set_channels([sensor(1, 'B'), sensor(2, 'B')])

        harness.channel_selection.set_layout(PlotLayout.SINGLE)

        self.assertTrue(harness.plot_layout_buttons[PlotLayout.SINGLE].isChecked())


if __name__ == '__main__':
    unittest.main()


class CurveReroutingTests(unittest.TestCase):
    """Re-routing a curve to the other plot must not raise inside Qt callbacks."""

    def test_rerouted_curve_is_recreated_without_qt_errors(self):
        import sys
        errors = []
        previous_hook = sys.excepthook
        sys.excepthook = lambda *exc: errors.append(exc[1])
        try:
            host = ADCPlottingMixin()
            host.plot_widget = pg.PlotWidget()
            secondary = pg.PlotWidget()
            host.plot_widget_secondary = secondary
            host._adc_curves = {}
            host._get_or_create_adc_curve('k', 'name', 'r', host.plot_widget)
            QApplication.processEvents()

            moved = host._get_or_create_adc_curve('k', 'name', 'r', secondary)
            QApplication.processEvents()
        finally:
            sys.excepthook = previous_hook

        self.assertEqual(errors, [])
        self.assertIn(moved, secondary.listDataItems())
        self.assertEqual(host.plot_widget.listDataItems(), [])
