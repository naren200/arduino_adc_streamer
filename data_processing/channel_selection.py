"""Single source of truth for which channels the Time Series tab shows.

Pure Python: no Qt, no pyqtgraph. Views (chip panel, plots, Display Array
combo) read this model and send intents back; none of them own selection state.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable, Hashable, Iterable, Optional


class ChannelKind(Enum):
    SENSOR = "sensor"      # array sensor channel, e.g. A1_PZT6_B
    ADC_LANE = "adc_lane"  # plain ADC input, e.g. Ch 3
    MUX_LANE = "mux_lane"  # paired-mux input, e.g. M1_Ch2
    FORCE = "force"        # force overlay (X / Z)


class ArrayScope(Enum):
    ARRAY_1 = 1
    ARRAY_2 = 2
    BOTH = 0


class PlotLayout(Enum):
    STACKED = "stacked"
    SINGLE = "single"


class TriState(Enum):
    NONE = "none"
    SOME = "some"
    ALL = "all"


_SCOPED_ARRAY_IDS = frozenset(scope.value for scope in ArrayScope if scope is not ArrayScope.BOTH)

SECONDARY_ARRAY_ID = 2  # drawn on the second stacked plot; every other array uses the primary

FORCE_X_KEY = ("force", "x")
FORCE_Z_KEY = ("force", "z")


@dataclass(frozen=True)
class ChannelDescriptor:
    key: Hashable
    label: str
    kind: ChannelKind
    color_slot: int = 0
    array_id: Optional[int] = None   # 1 / 2 for multi-array boards and mux lanes
    group_id: Optional[str] = None   # sensor id such as "PZT6"; None for flat lists
    placement: Optional[str] = None  # B / L / C / R / T or CH1..CH5

    @classmethod
    def from_spec(cls, spec: dict) -> "ChannelDescriptor":
        """Build from a channel spec dict. Missing grouping fields are an error
        for non-flat kinds: producers must set them, the UI never parses labels."""
        return cls(
            key=spec["key"],
            label=spec["label"],
            kind=ChannelKind(spec["kind"]),
            color_slot=int(spec.get("color_slot", 0)),
            array_id=spec.get("array_id"),
            group_id=spec.get("group_id"),
            placement=spec.get("placement"),
        )


class ChannelSelectionModel:
    """Selection, array scope and plot layout. Observers get a no-arg call
    after every change."""

    def __init__(self) -> None:
        self._descriptors: tuple[ChannelDescriptor, ...] = ()
        self._selected: set = set()
        self._known: set = set()
        self._scope = ArrayScope.BOTH
        self._is_scope_user_chosen = False
        self._layout = PlotLayout.STACKED
        self._solo_backup: Optional[frozenset] = None
        self._observers: list[Callable[[], None]] = []

    # -- observation ------------------------------------------------------
    def subscribe(self, callback: Callable[[], None]) -> None:
        self._observers.append(callback)

    def _notify(self) -> None:
        for callback in list(self._observers):
            callback()

    # -- read -------------------------------------------------------------
    @property
    def descriptors(self) -> tuple[ChannelDescriptor, ...]:
        return self._descriptors

    @property
    def scope(self) -> ArrayScope:
        return self._scope

    @property
    def layout(self) -> PlotLayout:
        return self._layout

    @property
    def is_solo(self) -> bool:
        return self._solo_backup is not None

    @property
    def array_ids(self) -> tuple[int, ...]:
        return tuple(sorted({d.array_id for d in self._descriptors if d.array_id is not None}))

    @property
    def is_multi_array(self) -> bool:
        return len(self.array_ids) > 1

    @property
    def is_stacked(self) -> bool:
        """True when each array gets its own plot: two arrays on screen, stacked layout."""
        return self._layout is PlotLayout.STACKED and self.is_multi_array and self._scope is ArrayScope.BOTH

    def visible_descriptors(self) -> tuple[ChannelDescriptor, ...]:
        """Descriptors in the current scope. FORCE and array-less channels always show."""
        if self._scope is ArrayScope.BOTH:
            return self._descriptors
        wanted = self._scope.value
        return tuple(d for d in self._descriptors if d.array_id in (None, wanted))

    def selected_keys(self) -> frozenset:
        """Selected keys among the visible descriptors (what the plot should draw)."""
        return frozenset(d.key for d in self.visible_descriptors() if d.key in self._selected)

    def is_selected(self, key: Hashable) -> bool:
        return key in self._selected

    def tri_state(self, keys: Iterable[Hashable]) -> TriState:
        keys = list(keys)
        count = sum(1 for key in keys if key in self._selected)
        if count == 0:
            return TriState.NONE
        return TriState.ALL if count == len(keys) else TriState.SOME

    # -- channel set ------------------------------------------------------
    def set_channels(self, descriptors: Iterable[ChannelDescriptor]) -> None:
        """Replace the channel set. Known keys keep their state (selection survives
        rebuilds); unseen keys start selected. Scope resets to BOTH when the set has
        two arrays, otherwise to the single array present."""
        self._descriptors = tuple(descriptors)
        keys = {d.key for d in self._descriptors}
        self._selected |= keys - self._known  # keys that left the set keep their state for a later return
        self._known |= keys
        self._solo_backup = None
        arrays = self.array_ids
        if len(arrays) > 1:
            keeps_user_choice = self._is_scope_user_chosen and self._scope.value in (0, *arrays)
            if not keeps_user_choice:
                self._scope = ArrayScope.BOTH
                self._is_scope_user_chosen = False
        else:
            self._scope = ArrayScope(arrays[0]) if arrays and arrays[0] in _SCOPED_ARRAY_IDS else ArrayScope.BOTH
            self._is_scope_user_chosen = False
        self._notify()

    # -- intents ----------------------------------------------------------
    def _apply(self, keys: Iterable[Hashable], on: bool) -> None:
        self._solo_backup = None
        keys = set(keys)
        self._selected = (self._selected | keys) if on else (self._selected - keys)
        self._notify()

    def set_selected(self, key: Hashable, on: bool) -> None:
        self._apply([key], on)

    def _keys_where(self, predicate) -> list:
        return [d.key for d in self.visible_descriptors() if predicate(d)]

    def toggle_keys(self, keys: Iterable[Hashable]) -> None:
        """ALL -> off; NONE or SOME -> on."""
        keys = list(keys)
        self._apply(keys, self.tri_state(keys) is not TriState.ALL)

    def toggle_group(self, group_id: str, array_id: Optional[int] = None) -> None:
        self.toggle_keys(self._keys_where(
            lambda d: d.group_id == group_id and (array_id is None or d.array_id == array_id)))

    def toggle_array(self, array_id: int) -> None:
        self.toggle_keys(self._keys_where(lambda d: d.array_id == array_id))

    def toggle_side(self, placement: str) -> None:
        self.toggle_keys(self._keys_where(lambda d: d.placement == placement))

    def select_all(self) -> None:
        self._apply([d.key for d in self.visible_descriptors()], True)

    def select_none(self) -> None:
        """Clears everything except FORCE overlays (existing app behavior)."""
        self._apply([d.key for d in self.visible_descriptors() if d.kind is not ChannelKind.FORCE], False)

    def invert(self) -> None:
        self._solo_backup = None
        for d in self.visible_descriptors():
            if d.kind is ChannelKind.FORCE:
                continue
            self._selected ^= {d.key}
        self._notify()

    def solo(self, keys: Iterable[Hashable]) -> None:
        """Show only `keys`; calling again restores the previous selection."""
        if self._solo_backup is not None:
            self._selected = set(self._solo_backup)
            self._solo_backup = None
        else:
            self._solo_backup = frozenset(self._selected)
            keep = set(keys) | {d.key for d in self._descriptors if d.kind is ChannelKind.FORCE and d.key in self._selected}
            self._selected = {k for k in self._selected if k in keep}
        self._notify()

    def set_scope(self, scope: ArrayScope) -> None:
        self._is_scope_user_chosen = True
        if scope is not self._scope:
            self._scope = scope
            self._notify()

    def set_layout(self, layout: PlotLayout) -> None:
        if layout is not self._layout:
            self._layout = layout
            self._notify()
