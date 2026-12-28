import unittest

from config.config_handlers import ConfigurationMixin
from data_processing.channel_selection import (
    FORCE_X_KEY, FORCE_Z_KEY, ChannelKind, ChannelSelectionModel,
)


class FakePort:
    def __init__(self, is_open):
        self.is_open = is_open


class ForceChannelHarness(ConfigurationMixin):
    def __init__(self):
        self.channel_selection = ChannelSelectionModel()
        self.force_serial_port = None
        self.config = {'channels': [0]}

    def get_all_array_channel_specs(self):
        return [{'key': 0, 'label': 'Ch 0', 'kind': 'adc_lane'}]

    def update_rosette_channel_list(self):
        pass


def force_descriptors(harness):
    return [d for d in harness.channel_selection.descriptors if d.kind is ChannelKind.FORCE]


class ForceChannelTests(unittest.TestCase):
    def test_force_descriptors_only_when_force_port_is_open(self):
        harness = ForceChannelHarness()
        harness.update_channel_list()
        self.assertEqual(force_descriptors(harness), [])

        harness.force_serial_port = FakePort(False)
        harness.update_channel_list()
        self.assertEqual(force_descriptors(harness), [])

        harness.force_serial_port = FakePort(True)
        harness.update_channel_list()
        forces = force_descriptors(harness)
        self.assertEqual([d.key for d in forces], [FORCE_X_KEY, FORCE_Z_KEY])
        self.assertEqual([d.label for d in forces], ['X Force [N]', 'Z Force [N]'])

    def test_force_starts_selected(self):
        harness = ForceChannelHarness()
        harness.force_serial_port = FakePort(True)
        harness.update_channel_list()
        self.assertTrue(harness.channel_selection.is_selected(FORCE_X_KEY))
        self.assertTrue(harness.channel_selection.is_selected(FORCE_Z_KEY))

    def test_none_leaves_force_selected_and_all_selects_it(self):
        harness = ForceChannelHarness()
        harness.force_serial_port = FakePort(True)
        harness.update_channel_list()
        model = harness.channel_selection

        model.select_none()
        self.assertFalse(model.is_selected(0))
        self.assertTrue(model.is_selected(FORCE_X_KEY))
        self.assertTrue(model.is_selected(FORCE_Z_KEY))

        model.set_selected(FORCE_X_KEY, False)
        model.select_all()
        self.assertTrue(model.is_selected(FORCE_X_KEY))
        self.assertTrue(model.is_selected(0))


if __name__ == '__main__':
    unittest.main()
