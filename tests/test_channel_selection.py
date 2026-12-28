import unittest

from data_processing.channel_selection import (
    ArrayScope,
    ChannelDescriptor,
    ChannelKind,
    ChannelSelectionModel,
    FORCE_X_KEY,
    FORCE_Z_KEY,
    PlotLayout,
    TriState,
)


def sensor(key, array_id, group_id, placement):
    return ChannelDescriptor(
        key=key, label=key, kind=ChannelKind.SENSOR,
        array_id=array_id, group_id=group_id, placement=placement,
    )


def force(key):
    return ChannelDescriptor(key=key, label=str(key), kind=ChannelKind.FORCE)


def two_array_channels():
    return [
        sensor("A1_P1_B", 1, "P1", "B"),
        sensor("A1_P1_L", 1, "P1", "L"),
        sensor("A1_P2_B", 1, "P2", "B"),
        sensor("A2_P1_B", 2, "P1", "B"),
        sensor("A2_P1_L", 2, "P1", "L"),
        force(FORCE_X_KEY),
        force(FORCE_Z_KEY),
    ]


def one_array_channels():
    return [sensor("A2_P1_B", 2, "P1", "B"), sensor("A2_P1_L", 2, "P1", "L")]


def adc_channels():
    return [
        ChannelDescriptor(key=f"Ch{i}", label=f"Ch {i}", kind=ChannelKind.ADC_LANE)
        for i in range(1, 4)
    ]


def make_model(channels=None):
    model = ChannelSelectionModel()
    model.set_channels(two_array_channels() if channels is None else channels)
    return model


A1_KEYS = {"A1_P1_B", "A1_P1_L", "A1_P2_B"}
A2_KEYS = {"A2_P1_B", "A2_P1_L"}
FORCE_KEYS = {FORCE_X_KEY, FORCE_Z_KEY}


class FromSpecTests(unittest.TestCase):
    def test_all_kinds(self):
        for kind in ChannelKind:
            d = ChannelDescriptor.from_spec({"key": "k", "label": "L", "kind": kind.value})
            self.assertIs(d.kind, kind)

    def test_missing_optional_keys_use_defaults(self):
        d = ChannelDescriptor.from_spec({"key": "k", "label": "L", "kind": "adc_lane"})
        self.assertEqual(d.color_slot, 0)
        self.assertIsNone(d.array_id)
        self.assertIsNone(d.group_id)
        self.assertIsNone(d.placement)

    def test_all_fields(self):
        d = ChannelDescriptor.from_spec({
            "key": ("a", 1), "label": "L", "kind": "sensor", "color_slot": "3",
            "array_id": 2, "group_id": "PZT6", "placement": "B",
        })
        self.assertEqual(d.key, ("a", 1))
        self.assertEqual(d.color_slot, 3)
        self.assertEqual((d.array_id, d.group_id, d.placement), (2, "PZT6", "B"))

    def test_invalid_kind_raises_value_error(self):
        with self.assertRaises(ValueError):
            ChannelDescriptor.from_spec({"key": "k", "label": "L", "kind": "bogus"})

    def test_missing_key_or_label_raises_key_error(self):
        with self.assertRaises(KeyError):
            ChannelDescriptor.from_spec({"label": "L", "kind": "sensor"})
        with self.assertRaises(KeyError):
            ChannelDescriptor.from_spec({"key": "k", "kind": "sensor"})

    def test_missing_kind_raises_key_error(self):
        with self.assertRaises(KeyError):
            ChannelDescriptor.from_spec({"key": "k", "label": "L"})


class SetChannelsTests(unittest.TestCase):
    def test_new_keys_default_selected(self):
        model = make_model()
        self.assertTrue(all(model.is_selected(d.key) for d in model.descriptors))

    def test_known_keys_keep_state_across_rebuild(self):
        model = make_model()
        model.set_selected("A1_P1_B", False)
        model.set_channels(two_array_channels() + [sensor("A1_P3_B", 1, "P3", "B")])
        self.assertFalse(model.is_selected("A1_P1_B"))
        self.assertTrue(model.is_selected("A1_P3_B"))

    def test_deselected_key_stays_deselected_after_absent_rebuild(self):
        model = make_model()
        model.set_selected("A1_P1_B", False)
        model.set_channels(one_array_channels())
        model.set_channels(two_array_channels())
        self.assertFalse(model.is_selected("A1_P1_B"))

    def test_state_persists_across_scope_switch(self):
        model = make_model()
        model.set_selected("A1_P1_B", False)
        model.set_scope(ArrayScope.ARRAY_2)
        model.set_selected("A2_P1_B", False)
        model.set_scope(ArrayScope.ARRAY_1)
        self.assertFalse(model.is_selected("A1_P1_B"))
        self.assertFalse(model.is_selected("A2_P1_B"))
        model.set_scope(ArrayScope.BOTH)
        self.assertNotIn("A1_P1_B", model.selected_keys())
        self.assertNotIn("A2_P1_B", model.selected_keys())

    def test_scope_one_array_selects_that_array(self):
        model = make_model(one_array_channels())
        self.assertIs(model.scope, ArrayScope.ARRAY_2)

    def test_scope_two_arrays_is_both(self):
        self.assertIs(make_model().scope, ArrayScope.BOTH)

    def test_scope_no_arrays_is_both(self):
        self.assertIs(make_model(adc_channels()).scope, ArrayScope.BOTH)

    def test_MODEL_BUG_auto_forced_single_array_scope_sticks_when_second_array_appears(self):
        model = make_model(one_array_channels())
        model.set_channels(two_array_channels())
        self.assertIs(model.scope, ArrayScope.BOTH)

    def test_scope_resets_to_both_when_going_to_none(self):
        model = make_model(one_array_channels())
        model.set_channels(adc_channels())
        self.assertIs(model.scope, ArrayScope.BOTH)

    def test_array_2_scope_survives_two_array_rebuild(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_2)
        model.set_channels(two_array_channels())
        self.assertIs(model.scope, ArrayScope.ARRAY_2)

    def test_array_1_scope_survives_two_array_rebuild(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_1)
        model.set_channels(two_array_channels())
        self.assertIs(model.scope, ArrayScope.ARRAY_1)

    def test_rebuild_clears_solo(self):
        model = make_model()
        model.solo(["A1_P1_B"])
        self.assertTrue(model.is_solo)
        model.set_channels(two_array_channels())
        self.assertFalse(model.is_solo)

    def test_rebuild_notifies_once(self):
        model = ChannelSelectionModel()
        calls = []
        model.subscribe(lambda: calls.append(1))
        model.set_channels(two_array_channels())
        self.assertEqual(len(calls), 1)


class VisibilityTests(unittest.TestCase):
    def test_both_shows_everything(self):
        model = make_model()
        self.assertEqual(len(model.visible_descriptors()), 7)
        self.assertEqual(model.selected_keys(), A1_KEYS | A2_KEYS | FORCE_KEYS)

    def test_array_1_scope(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_1)
        self.assertEqual({d.key for d in model.visible_descriptors()}, A1_KEYS | FORCE_KEYS)
        self.assertEqual(model.selected_keys(), A1_KEYS | FORCE_KEYS)

    def test_array_2_scope(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_2)
        self.assertEqual({d.key for d in model.visible_descriptors()}, A2_KEYS | FORCE_KEYS)

    def test_arrayless_channels_always_visible(self):
        model = make_model(adc_channels() + [sensor("A1_x", 1, "g", "B"), sensor("A2_x", 2, "g", "B")])
        for scope in ArrayScope:
            model.set_scope(scope)
            keys = {d.key for d in model.visible_descriptors()}
            self.assertTrue({"Ch1", "Ch2", "Ch3"} <= keys)

    def test_selected_keys_excludes_deselected_and_hidden(self):
        model = make_model()
        model.set_selected("A1_P1_B", False)
        model.set_scope(ArrayScope.ARRAY_1)
        self.assertNotIn("A1_P1_B", model.selected_keys())
        self.assertNotIn("A2_P1_B", model.selected_keys())

    def test_array_ids_and_is_multi_array(self):
        self.assertEqual(make_model().array_ids, (1, 2))
        self.assertTrue(make_model().is_multi_array)
        self.assertFalse(make_model(one_array_channels()).is_multi_array)
        self.assertEqual(make_model(adc_channels()).array_ids, ())


class TriStateTests(unittest.TestCase):
    def test_states(self):
        model = make_model()
        keys = ["A1_P1_B", "A1_P1_L"]
        self.assertIs(model.tri_state(keys), TriState.ALL)
        model.set_selected("A1_P1_B", False)
        self.assertIs(model.tri_state(keys), TriState.SOME)
        model.set_selected("A1_P1_L", False)
        self.assertIs(model.tri_state(keys), TriState.NONE)

    def test_empty_keys_is_none(self):
        self.assertIs(make_model().tri_state([]), TriState.NONE)

    def test_accepts_generator(self):
        model = make_model()
        self.assertIs(model.tri_state(k for k in ["A1_P1_B"]), TriState.ALL)


class ToggleTests(unittest.TestCase):
    def test_all_goes_off(self):
        model = make_model()
        model.toggle_keys(["A1_P1_B", "A1_P1_L"])
        self.assertFalse(model.is_selected("A1_P1_B"))
        self.assertFalse(model.is_selected("A1_P1_L"))

    def test_some_goes_on(self):
        model = make_model()
        model.set_selected("A1_P1_B", False)
        model.toggle_keys(["A1_P1_B", "A1_P1_L"])
        self.assertTrue(model.is_selected("A1_P1_B"))
        self.assertTrue(model.is_selected("A1_P1_L"))

    def test_none_goes_on(self):
        model = make_model()
        model.toggle_keys(["A1_P1_B", "A1_P1_L"])
        model.toggle_keys(["A1_P1_B", "A1_P1_L"])
        self.assertTrue(model.is_selected("A1_P1_B"))
        self.assertTrue(model.is_selected("A1_P1_L"))

    def test_toggle_group(self):
        model = make_model()
        model.toggle_group("P1")
        for key in ("A1_P1_B", "A1_P1_L", "A2_P1_B", "A2_P1_L"):
            self.assertFalse(model.is_selected(key))
        self.assertTrue(model.is_selected("A1_P2_B"))

    def test_toggle_group_with_array(self):
        model = make_model()
        model.toggle_group("P1", array_id=1)
        self.assertFalse(model.is_selected("A1_P1_B"))
        self.assertTrue(model.is_selected("A2_P1_B"))

    def test_toggle_group_restricted_to_visible(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_1)
        model.toggle_group("P1")
        self.assertFalse(model.is_selected("A1_P1_B"))
        self.assertTrue(model.is_selected("A2_P1_B"))

    def test_toggle_array(self):
        model = make_model()
        model.toggle_array(2)
        for key in A2_KEYS:
            self.assertFalse(model.is_selected(key))
        for key in A1_KEYS | FORCE_KEYS:
            self.assertTrue(model.is_selected(key))

    def test_toggle_array_restricted_to_visible(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_1)
        model.toggle_array(2)  # nothing visible for array 2: empty keys -> "on", no-op
        for key in A2_KEYS:
            self.assertTrue(model.is_selected(key))

    def test_toggle_side(self):
        model = make_model()
        model.toggle_side("B")
        for key in ("A1_P1_B", "A1_P2_B", "A2_P1_B"):
            self.assertFalse(model.is_selected(key))
        for key in ("A1_P1_L", "A2_P1_L"):
            self.assertTrue(model.is_selected(key))

    def test_toggle_side_restricted_to_visible(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_2)
        model.toggle_side("B")
        self.assertFalse(model.is_selected("A2_P1_B"))
        self.assertTrue(model.is_selected("A1_P1_B"))
        self.assertTrue(model.is_selected("A1_P2_B"))


class BulkIntentTests(unittest.TestCase):
    def test_select_all(self):
        model = make_model()
        model.select_none()
        model.select_all()
        self.assertEqual(model.selected_keys(), A1_KEYS | A2_KEYS | FORCE_KEYS)

    def test_select_all_only_visible(self):
        model = make_model()
        model.select_none()
        model.set_scope(ArrayScope.ARRAY_1)
        model.select_all()
        self.assertTrue(A1_KEYS <= set(model.selected_keys()))
        self.assertFalse(any(model.is_selected(k) for k in A2_KEYS))

    def test_select_none_leaves_force(self):
        model = make_model()
        model.select_none()
        self.assertEqual(model.selected_keys(), FORCE_KEYS)

    def test_select_none_only_visible(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_1)
        model.select_none()
        self.assertTrue(all(model.is_selected(k) for k in A2_KEYS))
        self.assertFalse(any(model.is_selected(k) for k in A1_KEYS))

    def test_invert_skips_force(self):
        model = make_model()
        model.set_selected("A1_P1_B", False)
        model.invert()
        self.assertTrue(model.is_selected("A1_P1_B"))
        self.assertFalse(model.is_selected("A1_P1_L"))
        self.assertFalse(model.is_selected("A2_P1_B"))
        self.assertTrue(model.is_selected(FORCE_X_KEY))
        self.assertTrue(model.is_selected(FORCE_Z_KEY))

    def test_invert_force_stays_deselected_if_deselected(self):
        model = make_model()
        model.set_selected(FORCE_X_KEY, False)
        model.invert()
        self.assertFalse(model.is_selected(FORCE_X_KEY))

    def test_invert_only_visible(self):
        model = make_model()
        model.set_scope(ArrayScope.ARRAY_1)
        model.invert()
        self.assertFalse(any(model.is_selected(k) for k in A1_KEYS))
        self.assertTrue(all(model.is_selected(k) for k in A2_KEYS))

    def test_double_invert_restores(self):
        model = make_model()
        model.set_selected("A1_P1_B", False)
        before = model.selected_keys()
        model.invert()
        model.invert()
        self.assertEqual(model.selected_keys(), before)


class SoloTests(unittest.TestCase):
    def test_solo_shows_only_keys_plus_force(self):
        model = make_model()
        model.solo(["A1_P1_B"])
        self.assertTrue(model.is_solo)
        self.assertEqual(model.selected_keys(), {"A1_P1_B"} | FORCE_KEYS)

    def test_solo_twice_restores_exact_selection(self):
        model = make_model()
        model.set_selected("A1_P2_B", False)
        model.set_selected(FORCE_Z_KEY, False)
        before = set(model._selected)
        model.solo(["A1_P1_B"])
        model.solo(["A1_P1_B"])
        self.assertFalse(model.is_solo)
        self.assertEqual(set(model._selected), before)

    def test_solo_different_keys_second_time_still_restores(self):
        model = make_model()
        before = set(model._selected)
        model.solo(["A1_P1_B"])
        model.solo(["A2_P1_L"])
        self.assertEqual(set(model._selected), before)

    def test_solo_keeps_only_selected_force(self):
        model = make_model()
        model.set_selected(FORCE_Z_KEY, False)
        model.solo(["A1_P1_B"])
        self.assertTrue(model.is_selected(FORCE_X_KEY))
        self.assertFalse(model.is_selected(FORCE_Z_KEY))

    def test_solo_does_not_select_deselected_key(self):
        model = make_model()
        model.set_selected("A1_P1_B", False)
        model.solo(["A1_P1_B"])
        self.assertFalse(model.is_selected("A1_P1_B"))

    def test_other_intents_clear_backup(self):
        intents = [
            lambda m: m.set_selected("A1_P1_B", True),
            lambda m: m.toggle_keys(["A1_P1_B"]),
            lambda m: m.toggle_group("P1"),
            lambda m: m.toggle_array(1),
            lambda m: m.toggle_side("B"),
            lambda m: m.select_all(),
            lambda m: m.select_none(),
            lambda m: m.invert(),
        ]
        for index, intent in enumerate(intents):
            with self.subTest(intent=index):
                model = make_model()
                model.solo(["A1_P1_B"])
                intent(model)
                self.assertFalse(model.is_solo)

    def test_solo_after_other_intent_starts_fresh(self):
        model = make_model()
        model.solo(["A1_P1_B"])
        model.set_selected("A1_P1_L", True)
        edited = set(model._selected)
        model.solo(["A2_P1_B"])
        self.assertTrue(model.is_solo)
        model.solo(["A2_P1_B"])
        self.assertEqual(set(model._selected), edited)


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.model = make_model()
        self.calls = []
        self.model.subscribe(lambda: self.calls.append(1))

    def test_each_intent_notifies_exactly_once(self):
        m = self.model
        intents = [
            lambda: m.set_selected("A1_P1_B", False),
            lambda: m.toggle_keys(["A1_P1_B"]),
            lambda: m.toggle_group("P1"),
            lambda: m.toggle_array(1),
            lambda: m.toggle_side("B"),
            lambda: m.select_all(),
            lambda: m.select_none(),
            lambda: m.invert(),
            lambda: m.solo(["A1_P1_B"]),
            lambda: m.solo(["A1_P1_B"]),
        ]
        for index, intent in enumerate(intents):
            with self.subTest(intent=index):
                before = len(self.calls)
                intent()
                self.assertEqual(len(self.calls) - before, 1)

    def test_scope_change_notifies_once(self):
        self.model.set_scope(ArrayScope.ARRAY_1)
        self.assertEqual(len(self.calls), 1)

    def test_scope_noop_does_not_notify(self):
        self.model.set_scope(ArrayScope.BOTH)
        self.assertEqual(self.calls, [])

    def test_layout_change_notifies_once(self):
        self.model.set_layout(PlotLayout.SINGLE)
        self.assertIs(self.model.layout, PlotLayout.SINGLE)
        self.assertEqual(len(self.calls), 1)

    def test_layout_noop_does_not_notify(self):
        self.model.set_layout(PlotLayout.STACKED)
        self.assertEqual(self.calls, [])

    def test_multiple_subscribers_all_called(self):
        other = []
        self.model.subscribe(lambda: other.append(1))
        self.model.select_all()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(other), 1)


class DegenerateListTests(unittest.TestCase):
    def test_plain_adc_only(self):
        model = make_model(adc_channels())
        self.assertIs(model.scope, ArrayScope.BOTH)
        self.assertFalse(model.is_multi_array)
        self.assertEqual(model.selected_keys(), {"Ch1", "Ch2", "Ch3"})
        model.toggle_keys(["Ch1"])
        self.assertEqual(model.selected_keys(), {"Ch2", "Ch3"})
        model.invert()
        self.assertEqual(model.selected_keys(), {"Ch1"})
        model.select_none()
        self.assertEqual(model.selected_keys(), frozenset())

    def test_empty_list(self):
        model = make_model([])
        self.assertEqual(model.descriptors, ())
        self.assertEqual(model.visible_descriptors(), ())
        self.assertEqual(model.selected_keys(), frozenset())
        self.assertIs(model.scope, ArrayScope.BOTH)
        model.select_all()
        model.select_none()
        model.invert()
        model.solo([])
        self.assertEqual(model.selected_keys(), frozenset())


if __name__ == "__main__":
    unittest.main()
