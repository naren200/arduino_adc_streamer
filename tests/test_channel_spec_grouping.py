"""Every Time Series spec producer carries kind/array_id/group_id/placement."""
import json

from config.array_acquisition import build_descriptor, descriptor_specs, validate_descriptor
from config.testboard_7953_board import default_layout
from data_processing.channel_selection import ChannelDescriptor, ChannelKind
from tests.test_array_dual_mode_pzt import DualModePZTHarness, DummyCombo

GROUPING = ('kind', 'array_id', 'group_id', 'placement')


def _grouping(spec):
    return tuple(spec[k] for k in GROUPING)


def test_multi_array_display_specs_prefix_free_group_id():
    harness = DualModePZTHarness()
    harness.current_mcu = "PCB_TestBoard_7953"
    harness.config.update(selected_array_sensors=["PZT1"], channel_selection_source="array")
    specs = harness._get_all_display_channel_specs()
    assert specs and all(s['kind'] == 'sensor' for s in specs)
    assert {s['group_id'] for s in specs} == {'PZT1'}
    assert all(s['array_id'] == s['array_number'] for s in specs)
    assert all(ChannelDescriptor.from_spec(s).kind is ChannelKind.SENSOR for s in specs)


def test_array_pzt1_array_source_sets_array_id_to_mux():
    specs = DualModePZTHarness()._get_all_display_channel_specs()
    by_group = {s['group_id']: s['array_id'] for s in specs}
    assert by_group == {'PZT1': 1, 'PZT2': 1, 'PZT3': 2}
    assert all(s['kind'] == 'sensor' for s in specs)


def test_pzt_rs_array_source_sensors_follow_mux_like_pzt1():
    harness = DualModePZTHarness()
    harness.current_mcu = "Array_PZT_PZR1.7"
    harness.array_mode_combo = DummyCombo("PZT_RS")
    specs = harness._get_all_display_channel_specs()
    assert {s['group_id'] for s in specs} == {'PZT1', 'PZT2', 'PZT3'}
    assert {s['group_id']: s['array_id'] for s in specs} == {'PZT1': 1, 'PZT2': 1, 'PZT3': 2}
    assert all(s['kind'] == 'sensor' for s in specs)


def test_pzt_rs_manual_is_adc_lane():
    harness = DualModePZTHarness()
    harness.current_mcu = "Array_PZT_PZR1.7"
    harness.array_mode_combo = DummyCombo("PZT_RS")
    harness.config.update(channel_selection_source="manual", channels=[0, 1, 2])
    assert [_grouping(s) for s in harness._get_all_display_channel_specs()] == [('adc_lane', None, None, None)] * 3


def test_paired_mux_manual_is_mux_lane():
    harness = DualModePZTHarness()
    harness.config.update(channel_selection_source="manual", channels=[0, 1])
    specs = harness._get_all_display_channel_specs()
    assert [_grouping(s) for s in specs] == [
        ('mux_lane', 1, None, None), ('mux_lane', 1, None, None),
        ('mux_lane', 2, None, None), ('mux_lane', 2, None, None)]


def test_plain_adc_manual_placement_only_when_label_has_one():
    harness = DualModePZTHarness()
    harness.current_mcu = "Arduino Due"
    harness.config.update(channel_selection_source="manual", channels=[0, 1, 2, 3, 4, 5])
    grouped = harness._get_all_display_channel_specs()
    assert grouped[0]['label'] == 'Ch0' and grouped[0]['placement'] is None
    assert [s['placement'] for s in grouped[1:]] == ["T", "R", "C", "L", "B"]
    assert all(s['kind'] == 'adc_lane' and s['array_id'] is None and s['group_id'] is None for s in grouped)
    harness.config["channels"] = [3, 7]
    flat = harness._get_all_display_channel_specs()
    assert [_grouping(s) for s in flat] == [('adc_lane', None, None, None)] * 2


def test_multi_array_identity_and_old_capture_normalization():
    descriptor = build_descriptor('TestBoard_7953', {'selected_array_sensors': ['PZT6']}, default_layout())
    specs = descriptor['channel_specs']
    assert all(s['kind'] == 'sensor' and s['group_id'] == 'PZT6' and s['array_id'] == s['array_number']
               and s['placement'] == s['key'][2] for s in specs)

    legacy = json.loads(json.dumps(descriptor))
    for spec in legacy['channel_specs']:
        for field in ('kind', 'array_id', 'group_id'):
            del spec[field]
    normalized = descriptor_specs(legacy)
    assert [_grouping(s) for s in normalized] == [_grouping(s) for s in specs]
    validate_descriptor(legacy)
    assert 'kind' not in legacy['channel_specs'][0]
