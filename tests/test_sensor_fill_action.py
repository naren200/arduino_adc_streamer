import pytest
from PyQt6.QtWidgets import QApplication, QLineEdit, QToolButton

from config.sensor_selection import SensorFillBlocked
from gui.sensor_fill_action import (
    FILL_TOOLTIP,
    REVERT_TOOLTIP,
    FillRevertState,
    SensorFillAction,
    emoji_icon,
)

_app = QApplication.instance() or QApplication([])

FILLED = "1,2,3"


def test_state_fill_stashes_and_returns_filled():
    state = FillRevertState()
    assert state.fill("7", FILLED) == FILLED
    assert state.can_revert


def test_state_revert_returns_and_clears():
    state = FillRevertState()
    state.fill("7", FILLED)
    assert state.revert() == "7"
    assert not state.can_revert


def test_state_revert_without_stash_raises():
    with pytest.raises(RuntimeError):
        FillRevertState().revert()


def test_state_reset_drops_stash():
    state = FillRevertState()
    state.fill("7", FILLED)
    state.reset()
    assert not state.can_revert


def test_state_empty_text_is_stashed_as_empty_string():
    state = FillRevertState()
    state.fill("", FILLED)
    assert state.can_revert
    assert state.revert() == ""


def test_emoji_icon_returns_icon():
    assert not emoji_icon("x").isNull()


def make(source=None, notify=None):
    field = QLineEdit()
    messages = []
    action = SensorFillAction(
        field,
        source=source or (lambda: FILLED),
        notify=notify or messages.append,
    )
    return field, action, messages


def test_fill_writes_source_and_revert_restores_previous():
    field, action, _ = make()
    field.setText("4,5")
    action.action.trigger()
    assert field.text() == FILLED
    assert action.action.toolTip() == REVERT_TOOLTIP
    action.action.trigger()
    assert field.text() == "4,5"
    assert action.action.toolTip() == FILL_TOOLTIP


def test_revert_restores_empty_text():
    field, action, _ = make()
    action.action.trigger()
    action.action.trigger()
    assert field.text() == ""


def test_manual_typing_leaves_fill_button():
    field, action, _ = make()
    field.setText("9")
    assert action.action.toolTip() == FILL_TOOLTIP


def test_typing_after_fill_keeps_revert_and_restores_original():
    field, action, _ = make()
    field.setText("4")
    action.action.trigger()
    field.setText("1,2,3,8")
    assert action.action.toolTip() == REVERT_TOOLTIP
    action.action.trigger()
    assert field.text() == "4"


def test_blocked_source_notifies_and_changes_nothing():
    def blocked():
        raise SensorFillBlocked("no layout")

    field, action, messages = make(source=blocked)
    field.setText("4")
    action.action.trigger()
    assert messages == ["no layout"]
    assert field.text() == "4"
    assert action.action.toolTip() == FILL_TOOLTIP
    assert not action._state.can_revert


def test_reset_returns_to_fill_and_drops_stash():
    field, action, _ = make()
    field.setText("4")
    action.action.trigger()
    action.reset()
    assert action.action.toolTip() == FILL_TOOLTIP
    assert not action._state.can_revert
    assert field.text() == FILLED


def test_text_changed_emitted_on_fill_and_revert():
    field, action, _ = make()
    seen = []
    field.textChanged.connect(seen.append)
    action.action.trigger()
    action.action.trigger()
    assert seen == [FILLED, ""]


def test_exactly_one_action_and_no_clear_button():
    field, action, _ = make()
    assert field.actions() == [action.action]
    assert not field.isClearButtonEnabled()


def test_tooltips_differ_between_states():
    assert FILL_TOOLTIP != REVERT_TOOLTIP


def _internal_button(field):
    buttons = field.findChildren(QToolButton)
    assert buttons
    return buttons[0]


def test_real_button_click_fills():
    field, action, _ = make()
    field.show()
    _internal_button(field).click()
    assert field.text() == FILLED


def test_disabled_field_button_click_changes_nothing():
    field, action, _ = make()
    field.show()
    field.setText("4")
    field.setEnabled(False)
    _internal_button(field).click()
    assert field.text() == "4"
