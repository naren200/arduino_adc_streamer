import json
import unittest
from pathlib import Path

from config.config_handlers import ConfigurationMixin
from config.sensor_selection import (
    CHANNELS_OVERRIDE_MESSAGE,
    SensorFillBlocked,
    all_sensor_text,
    parse_sensor_numbers,
)

LIBRARY_PATH = Path(__file__).resolve().parents[1] / "sensors_library" / "sensor_configurations.json"
PZT = "PZT"
PZR = "PZR"


def _library_layouts() -> dict:
    data = json.loads(LIBRARY_PATH.read_text(encoding="utf-8"))
    return {entry["name"]: entry for entry in data["configurations"] if "mux_mapping" in entry}


class ParseSensorNumbersTests(unittest.TestCase):
    def test_parses_with_whitespace_and_keeps_order(self):
        self.assertEqual(parse_sensor_numbers(" 5, 1 ,3 ", PZT), ["PZT5", "PZT1", "PZT3"])

    def test_drops_duplicates_and_empty_tokens(self):
        self.assertEqual(parse_sensor_numbers("1,,1, 2,1", PZR), ["PZR1", "PZR2"])

    def test_empty_text_returns_empty_list(self):
        self.assertEqual(parse_sensor_numbers("   ", PZT), [])
        self.assertEqual(parse_sensor_numbers(None, PZT), [])

    def test_invalid_token_raises(self):
        with self.assertRaisesRegex(ValueError, "Invalid PZT sensor list value 'x'"):
            parse_sensor_numbers("1,x", PZT)

    def test_non_positive_number_raises(self):
        for text in ("0", "-2"):
            with self.assertRaisesRegex(ValueError, "PZT sensor numbers must be > 0"):
                parse_sensor_numbers(text, PZT)


class AllSensorTextTests(unittest.TestCase):
    def test_real_layouts(self):
        layouts = _library_layouts()
        expected = {
            "Array_V2": ("1,3,5,7", "2,4,6"),
            "Array_V2.6": ("1,3,5,6,7", "2,4"),
            "Array_PCB1.7": ("1,3,5,6,7", ""),
            "TestBoard_7953": ("1,3,5,6,7", None),
            "TestBoard_ADC124": ("1,3,5,6,7", None),
        }
        for name, (pzt_text, pzr_text) in expected.items():
            with self.subTest(layout=name):
                self.assertEqual(all_sensor_text(layouts[name], PZT), pzt_text)
                if pzr_text is not None:
                    self.assertEqual(all_sensor_text(layouts[name], PZR), pzr_text)

    def test_missing_or_empty_mapping_returns_empty(self):
        self.assertEqual(all_sensor_text({}, PZT), "")
        self.assertEqual(all_sensor_text({"mux_mapping": {}}, PZT), "")

    def test_sorts_numerically_and_ignores_foreign_keys(self):
        layout = {"mux_mapping": {"PZT10": {}, "PZT9": {}, "XPZT1": {}, "PZT2": {}, "PZR3": {}}}
        self.assertEqual(all_sensor_text(layout, PZT), "2,9,10")


class _FillHarness(ConfigurationMixin):
    def __init__(self, layout, channels_text=""):
        self._layout = layout
        self.channels_input = _LineEdit(channels_text)

    def is_multi_array_mode(self):
        return False

    def get_active_sensor_configuration(self):
        return self._layout


class _LineEdit:
    def __init__(self, text):
        self._text = text

    def text(self):
        return self._text


class PztFillSourceTests(unittest.TestCase):
    def test_returns_all_pzt_text(self):
        harness = _FillHarness({"mux_mapping": {"PZT3": {}, "PZT1": {}, "PZR2": {}}})
        self.assertEqual(harness.pzt_fill_source(), "1,3")

    def test_empty_layout_raises_with_layout_name(self):
        harness = _FillHarness({"name": "Bare", "mux_mapping": {"PZR2": {}}})
        with self.assertRaisesRegex(SensorFillBlocked, "Bare"):
            harness.pzt_fill_source()

    def test_channels_text_overrides_on_non_multi_array_board(self):
        harness = _FillHarness({"mux_mapping": {"PZT1": {}}}, channels_text="0,1")
        with self.assertRaises(SensorFillBlocked) as caught:
            harness.pzt_fill_source()
        self.assertEqual(str(caught.exception), CHANNELS_OVERRIDE_MESSAGE)


if __name__ == "__main__":
    unittest.main()
