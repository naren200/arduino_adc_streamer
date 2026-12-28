"""Time Series tab wiring: config -> ChannelSelectionModel -> plot selection."""
import unittest

from config.config_handlers import ConfigurationMixin
from data_processing.adc_plotting import ADCPlottingMixin
from data_processing.channel_selection import ArrayScope, ChannelSelectionModel

ARRAY_SPECS = {
    1: [
        {'key': ('A1', 'PZT1_B'), 'label': 'A1_PZT1_B', 'kind': 'sensor',
         'array_id': 1, 'group_id': 'PZT1', 'placement': 'B'},
        {'key': ('A1', 'PZT1_L'), 'label': 'A1_PZT1_L', 'kind': 'sensor',
         'array_id': 1, 'group_id': 'PZT1', 'placement': 'L'},
    ],
    2: [
        {'key': ('A2', 'PZT1_B'), 'label': 'A2_PZT1_B', 'kind': 'sensor',
         'array_id': 2, 'group_id': 'PZT1', 'placement': 'B'},
    ],
}
PLAIN_SPECS = [
    {'key': 0, 'label': 'Ch 0', 'kind': 'adc_lane'},
    {'key': 1, 'label': 'Ch 1', 'kind': 'adc_lane'},
]


class WiringHarness(ConfigurationMixin, ADCPlottingMixin):
    def __init__(self, specs_by_array=None, plain_specs=None):
        self.channel_selection = ChannelSelectionModel()
        self.config = {'channels': [0, 1]}
        self.specs_by_array = specs_by_array
        self.plain_specs = plain_specs or []
        self.display_array_id = 1
        self.plot_updates = 0
        self.channel_selection.subscribe(self.trigger_plot_update)
        self.channel_selection.subscribe(self.on_channel_scope_changed)

    def trigger_plot_update(self):
        self.plot_updates += 1

    def get_display_channel_specs(self, channels=None, repeat_count=None):
        if self.specs_by_array is not None:
            return list(self.specs_by_array[self.display_array_id])
        return list(self.plain_specs)

    def get_all_array_channel_specs(self):
        if self.specs_by_array is not None:
            return [spec for specs in self.specs_by_array.values() for spec in specs]
        return list(self.plain_specs)

    def get_array_descriptor(self):
        return {'sampled_arrays': sorted(self.specs_by_array)} if self.specs_by_array else None

    def update_rosette_channel_list(self):
        pass

    def _clear_all_plot_curves(self):
        pass


def descriptor_keys(harness):
    return [d.key for d in harness.channel_selection.descriptors]


class TimeSeriesWiringTests(unittest.TestCase):
    def test_plain_adc_fills_model_with_everything_selected(self):
        harness = WiringHarness(plain_specs=PLAIN_SPECS)

        harness.update_channel_list()

        self.assertEqual(descriptor_keys(harness), [0, 1])
        self.assertEqual(harness._get_selected_plot_channels(), {0, 1})

    def test_empty_config_clears_the_model(self):
        harness = WiringHarness(plain_specs=PLAIN_SPECS)
        harness.update_channel_list()
        harness.config = {'channels': []}

        harness.update_channel_list()

        self.assertEqual(descriptor_keys(harness), [])

    def test_multi_array_fills_model_with_both_arrays(self):
        harness = WiringHarness(specs_by_array=ARRAY_SPECS)

        harness.update_channel_list()

        self.assertEqual(descriptor_keys(harness), [('A1', 'PZT1_B'), ('A1', 'PZT1_L'), ('A2', 'PZT1_B')])
        self.assertEqual(harness.channel_selection.scope, ArrayScope.BOTH)

    def test_selection_survives_array_round_trip_without_snapshots(self):
        harness = WiringHarness(specs_by_array=ARRAY_SPECS)
        harness.update_channel_list()
        harness.channel_selection.set_selected(('A1', 'PZT1_L'), False)

        harness.on_display_array_changed('Array 2')
        self.assertEqual(harness.channel_selection.scope, ArrayScope.ARRAY_2)
        self.assertEqual(harness.display_array_id, 2)
        self.assertEqual(harness._get_selected_plot_channels(), {('A2', 'PZT1_B')})
        harness.on_display_array_changed('Both')

        self.assertEqual(harness._get_selected_plot_channels(), {('A1', 'PZT1_B'), ('A2', 'PZT1_B')})

    def test_model_changes_trigger_a_plot_update(self):
        harness = WiringHarness(plain_specs=PLAIN_SPECS)
        harness.update_channel_list()
        before = harness.plot_updates

        harness.channel_selection.set_selected(0, False)

        self.assertEqual(harness.plot_updates, before + 1)
        self.assertEqual(harness._get_selected_plot_channels(), {1})


if __name__ == '__main__':
    unittest.main()
