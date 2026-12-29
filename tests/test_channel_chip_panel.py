import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QToolButton

from data_processing.channel_selection import (
    FORCE_X_KEY, FORCE_Z_KEY, ChannelDescriptor, ChannelKind, ChannelSelectionModel, TriState,
)
from gui.channel_chip_panel import MAX_COLLAPSED_ROWS, ChannelChipPanel

app = QApplication.instance() or QApplication([])

SIDES = ("B", "L", "C", "R", "T")
CH_PLACEMENTS = ("CH1", "CH2", "CH3", "CH4", "CH5")
WIDE = 1100
NARROW = 260
PNG_PATH = r"C:\Users\sense\.claude\jobs\5ac50fa5\tmp\chip_panel.png"


def sensors(sensor_ids, placements, array_id=None, prefix=""):
    return [
        ChannelDescriptor((prefix, sid, p), f"{prefix}PZT{sid}_{p}", ChannelKind.SENSOR,
                          color_slot=i * len(placements) + j, array_id=array_id,
                          group_id=f"PZT{sid}", placement=p)
        for i, sid in enumerate(sensor_ids) for j, p in enumerate(placements)
    ]


def force():
    return [ChannelDescriptor(FORCE_X_KEY, "X Force [N]", ChannelKind.FORCE),
            ChannelDescriptor(FORCE_Z_KEY, "Z Force [N]", ChannelKind.FORCE)]


def lanes(kind, count, array_id=None, prefix="Ch"):
    return [ChannelDescriptor((prefix, array_id, c), f"{prefix} {c}", kind, color_slot=c, array_id=array_id)
            for c in range(count)]


def v2():
    return sensors(range(1, 8), SIDES) + force()


def two_array_board():
    return sensors(range(1, 6), SIDES, 1, "A1_") + sensors(range(1, 6), SIDES, 2, "A2_")


def make(descriptors, width=WIDE):
    model = ChannelSelectionModel()
    model.set_channels(descriptors)
    panel = ChannelChipPanel(model)
    panel.show()
    panel.resize(width, 400)
    app.processEvents()
    return model, panel


def click(widget, modifier=Qt.KeyboardModifier.NoModifier):
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, modifier)


def action_button(panel, text):
    return next(b for b in panel.findChildren(QToolButton) if b.objectName() == 'headerAction' and b.text() == text)


def header(panel, text):
    return next(h for h in panel.headers if h.text() == text)


def test_array_v2_creates_chips_and_headers():
    _model, panel = make(v2())
    assert len(panel.chips) == 37
    assert [h.text() for h in panel.headers] == [f"PZT{i}" for i in range(1, 8)] + ["Force"]
    assert panel.chips[("", 1, "B")].text() == "B"
    assert panel.chips[FORCE_X_KEY].text() == "X Force [N]"
    assert panel.chips[("", 1, "B")].toolTip() == "PZT1_B"
    assert panel.count_label.text() == "37 / 37 shown"


def test_testboard_has_array_headers_and_group_headers():
    _model, panel = make(two_array_board())
    texts = [h.text() for h in panel.headers]
    assert "A1" in texts and "A2" in texts
    assert texts.count("PZT1") == 2
    assert len(panel.chips) == 50


def test_adc124_placements_and_side_buttons():
    _model, panel = make(sensors(range(1, 3), CH_PLACEMENTS, 1, "A1_"))
    assert list(panel.side_buttons) == list(CH_PLACEMENTS)
    assert panel.side_buttons["CH1"].toolTip() == "Toggle CH1 on every sensor"


def test_paired_mux_uses_m_labels_and_flat_chips():
    descriptors = lanes(ChannelKind.MUX_LANE, 16, 1, "M1_Ch") + lanes(ChannelKind.MUX_LANE, 16, 2, "M2_Ch")
    _model, panel = make(descriptors)
    assert [h.text() for h in panel.headers] == ["M1", "M2"]
    assert len(panel.chips) == 32
    assert not panel.side_buttons


def test_flat_adc_has_no_headers_or_side_buttons():
    _model, panel = make(lanes(ChannelKind.ADC_LANE, 8))
    assert not panel.headers and not panel.side_buttons
    assert len(panel.chips) == 8


def test_empty_model_shows_only_message():
    _model, panel = make([])
    assert panel.empty_label.isVisibleTo(panel)
    assert not panel.chips
    assert "No channels configured" in panel.empty_label.text()


def test_chip_click_changes_model_and_view_follows_external_change():
    model, panel = make(v2())
    key = ("", 1, "B")
    click(panel.chips[key])
    assert not model.is_selected(key) and not panel.chips[key].is_shown
    model.set_selected(key, True)
    assert panel.chips[key].is_shown
    model.select_none()
    assert not panel.chips[("", 2, "T")].is_shown
    assert panel.count_label.text() == "2 / 37 shown"


def test_keyboard_space_toggles_chip():
    model, panel = make(v2())
    key = ("", 1, "B")
    QTest.keyClick(panel.chips[key], Qt.Key.Key_Space)
    assert not model.is_selected(key)


def test_selection_change_does_not_rebuild_widgets():
    model, panel = make(v2())
    before = panel.chips[("", 1, "B")]
    model.set_selected(("", 1, "B"), False)
    assert panel.chips[("", 1, "B")] is before


def test_set_channels_rebuilds():
    model, panel = make(v2())
    model.set_channels(lanes(ChannelKind.ADC_LANE, 3))
    assert len(panel.chips) == 3


def test_sensor_header_tri_state_all_some_none():
    model, panel = make(v2())
    pzt1 = header(panel, "PZT1")
    assert pzt1.state is TriState.ALL
    model.set_selected(("", 1, "B"), False)
    assert pzt1.state is TriState.SOME
    for side in SIDES:
        model.set_selected(("", 1, side), False)
    assert pzt1.state is TriState.NONE
    click(pzt1)
    assert pzt1.state is TriState.ALL


def test_array_header_toggles_whole_array():
    model, panel = make(two_array_board())
    click(header(panel, "A2"))
    assert model.tri_state([d.key for d in model.descriptors if d.array_id == 2]) is TriState.NONE
    assert header(panel, "A1").state is TriState.ALL
    assert header(panel, "A2").state is TriState.NONE


def test_side_button_toggles_placement_across_sensors():
    model, panel = make(v2())
    side_keys = [d.key for d in model.descriptors if d.placement == "T"]
    panel.side_buttons["T"].click()
    assert not any(model.is_selected(k) for k in side_keys)
    assert model.is_selected(("", 1, "B"))
    panel.side_buttons["T"].click()
    assert all(model.is_selected(k) for k in side_keys)


def test_ctrl_click_solo_and_restore():
    model, panel = make(v2())
    key = ("", 3, "C")
    click(panel.chips[key], Qt.KeyboardModifier.ControlModifier)
    assert model.selected_keys() == {key, FORCE_X_KEY, FORCE_Z_KEY}
    assert "solo (Ctrl-click to restore)" in panel.count_label.text()
    click(panel.chips[key], Qt.KeyboardModifier.ControlModifier)
    assert len(model.selected_keys()) == 37
    assert "solo" not in panel.count_label.text()


def test_ctrl_click_group_header_solos_group():
    model, panel = make(v2())
    click(header(panel, "PZT2"), Qt.KeyboardModifier.ControlModifier)
    assert model.selected_keys() == {("", 2, s) for s in SIDES} | {FORCE_X_KEY, FORCE_Z_KEY}


def test_none_leaves_force_selected_and_all_button_restores():
    model, panel = make(v2())
    action_button(panel, "None").click()
    assert model.selected_keys() == {FORCE_X_KEY, FORCE_Z_KEY}
    action_button(panel, "All").click()
    assert len(model.selected_keys()) == 37


def test_filter_hidden_for_few_channels_and_shown_above_forty():
    _model, small = make(v2())
    assert not small.filter_edit.isVisibleTo(small)
    _model, big = make(lanes(ChannelKind.ADC_LANE, 41))
    assert big.filter_edit.isVisibleTo(big)


def test_filter_hides_chips_but_not_selection():
    model, panel = make(lanes(ChannelKind.ADC_LANE, 41))
    before = model.selected_keys()
    panel.filter_edit.setText("Ch 3")
    hidden = [c for c in panel.chips.values() if c.isHidden()]
    assert len(hidden) == 30 and not panel.chips[("Ch", None, 3)].isHidden()
    assert model.selected_keys() == before
    panel.filter_edit.setText("")
    assert not any(c.isHidden() for c in panel.chips.values())


def test_show_more_appears_when_content_exceeds_three_rows():
    _model, wide = make(v2(), WIDE)
    assert not wide.show_more_button.isVisibleTo(wide)
    _model, narrow = make(v2(), NARROW)
    assert narrow.show_more_button.isVisibleTo(narrow) and narrow.is_collapsed
    assert narrow.show_more_button.text() == "Show more"
    collapsed_height = narrow._body.height()
    narrow.show_more_button.click()
    app.processEvents()
    assert not narrow.is_collapsed and narrow.show_more_button.text() == "Show less"
    assert narrow._body.height() > collapsed_height
    assert MAX_COLLAPSED_ROWS == 3


def test_array_v2_fits_in_few_rows_at_1100_and_renders_png():
    _model, panel = make(v2(), WIDE)
    panel.resize(WIDE, panel.layout().heightForWidth(WIDE))
    app.processEvents()
    assert panel._body_flow.row_count(WIDE - 12) <= MAX_COLLAPSED_ROWS
    os.makedirs(os.path.dirname(PNG_PATH), exist_ok=True)
    assert panel.grab().save(PNG_PATH)


def test_focused_header_keeps_its_mark_and_text():
    _model, panel = make(two_array_board())
    target = header(panel, "A1")
    plain = target.grab().toImage()

    target.setFocus()
    app.processEvents()
    focused = target.grab().toImage()

    assert target.hasFocus()
    mark_point = target._mark_rect().center()
    assert focused.pixelColor(mark_point) == plain.pixelColor(mark_point)
    text_x = target._mark_rect().right() + 8
    has_dark_text = any(focused.pixelColor(text_x + dx, y).lightness() < 128
                        for dx in range(12) for y in range(target.height()))
    assert has_dark_text
