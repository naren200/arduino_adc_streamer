"""Frozen acquisition identity and display selection for lane-aware arrays."""
from copy import deepcopy
from config.boards.settings import parameter_values, context_for

from config.array_acquisition import descriptor_specs, descriptor_groups, normalize_channel_spec
from config.legacy_array_api import LegacyArrayAPI
from data_processing.channel_selection import ArrayScope

BOTH_ARRAYS_TEXT = "Both"
ARRAY_TEXT_PREFIX = "Array "
MIN_ARRAYS_FOR_BOTH = 2


class AcquisitionRuntimeMixin(LegacyArrayAPI):
    def is_multi_array_mode(self):
        return context_for(self).mode.definition['adapters']['acquisition'] == 'multi_array'

    def get_array_descriptor(self):
        captured = getattr(self, "array_capture_descriptor", None)
        if captured is not None and (getattr(self, "is_capturing", False) or getattr(self, "sweep_count", 0)):
            return captured
        if not self.is_multi_array_mode():
            return None
        layout = self.get_active_sensor_configuration() if hasattr(self, "get_active_sensor_configuration") else {}
        if not self.config.get("selected_array_sensors") or not layout.get("board_profile"):
            return None
        config = parameter_values(self.config)
        config["scan_order"] = self.get_array_scan_order()
        from data_processing.acquisition_adapters import acquisition_adapter
        context = context_for(self)
        return acquisition_adapter(context).descriptor(context, config, layout, getattr(self, 'arduino_status', None))

    def get_acquisition_channel_specs(self, channels=None, repeat_count=None):
        descriptor = self.get_array_descriptor()
        if descriptor is not None:
            if descriptor is getattr(self, 'array_capture_descriptor', None):
                cache = getattr(self, '_array_acquisition_specs', None)
                if cache is None:
                    cache = descriptor_specs(descriptor)
                    self._array_acquisition_specs = cache
                return deepcopy(cache)
            return descriptor_specs(descriptor)
        captured = getattr(self, 'board_capture_context', None)
        if captured and (getattr(self, 'is_capturing', False) or getattr(self, 'sweep_count', 0)) and captured.get('channel_specs'):
            specs = deepcopy(captured['channel_specs'])
            for spec in specs:
                spec['key'] = tuple(spec['key'])
                normalize_channel_spec(spec)
            return specs
        return self._get_all_display_channel_specs(channels, repeat_count)

    def get_display_channel_specs(self, channels=None, repeat_count=None):
        specs = self.get_acquisition_channel_specs(channels, repeat_count)
        descriptor = self.get_array_descriptor()
        if descriptor is None:
            return specs
        array = getattr(self, "display_array_id", descriptor["sampled_arrays"][0])
        if array not in descriptor["sampled_arrays"]:
            array = descriptor["sampled_arrays"][0]
        return [s for s in specs if s.get("array_number") == array]

    def get_all_array_channel_specs(self):
        """Specs of every sampled array (the channel selector's universe)."""
        descriptor = self.get_array_descriptor()
        if descriptor is not None and len(descriptor["sampled_arrays"]) >= MIN_ARRAYS_FOR_BOTH:
            return self.get_acquisition_channel_specs()
        return self.get_display_channel_specs()

    def get_plot_channel_specs(self):
        """Specs the Time Series plots draw: all arrays in BOTH scope, else the displayed array."""
        if self.channel_selection.scope is ArrayScope.BOTH:
            return self.get_all_array_channel_specs()
        return self.get_display_channel_specs()

    def get_array_package_groups(self, *, visible=False):
        descriptor = self.get_array_descriptor()
        if descriptor is None:
            return []
        return descriptor_groups(descriptor, getattr(self, "display_array_id", descriptor["sampled_arrays"][0]) if visible else None)

    def freeze_array_capture_descriptor(self):
        # Call before acquisition begins; never derive a new capture from old data.
        self.array_capture_descriptor = None
        self._array_acquisition_specs = None
        self._pzt_group_cache = None
        descriptor = self.get_array_descriptor()
        self.array_capture_descriptor = deepcopy(descriptor)
        self._force_display_specs_cache = None
        if descriptor:
            arrays = descriptor['sampled_arrays']
            if getattr(self, 'display_array_id', None) not in arrays:
                self.display_array_id = arrays[0]
            if hasattr(self, 'plot_widget'):
                self.plot_widget.setTitle(f'Array {self.display_array_id}')
            self.refresh_display_array_control()
            # Rebind selectors to this capture's identities. A previous capture
            # or a changed array selection can otherwise leave no matching keys.
            if hasattr(self, 'update_channel_list'):
                self.update_channel_list()

    def on_board_spi_clock_changed(self, mhz):
        from config.boards.settings import set_parameter
        scale = context_for(self).mode.parameters["spi_clock_hz"].definition.get("display_scale", 1)
        set_parameter(self, 'spi_clock_hz', int(round(mhz / scale)))
        self.config_is_valid = False
        self.update_start_button_state()

    def on_board_sequence_changed(self, sequence):
        from config.boards.settings import set_parameter
        set_parameter(self, 'sequence', self.board_sequence_combo.currentData() or sequence)
        self.refresh_array_sequence_controls()
        self.config_is_valid = False
        self.update_start_button_state()

    def on_display_array_changed(self, text):
        """Display Array combo intent: the model scope is the single source."""
        if text:
            self.channel_selection.set_scope(self._scope_from_combo_text(text))

    @staticmethod
    def _scope_from_combo_text(text):
        if text == BOTH_ARRAYS_TEXT:
            return ArrayScope.BOTH
        return ArrayScope(int(text.removeprefix(ARRAY_TEXT_PREFIX)))

    def on_channel_scope_changed(self):
        """Model observer: keep display_array_id and the combo following the scope."""
        scope = self.channel_selection.scope
        is_other_array = scope is not ArrayScope.BOTH and scope.value != getattr(self, "display_array_id", None)
        if is_other_array and self.get_array_descriptor() is not None:
            self.display_array_id = scope.value
            self._refresh_views_for_display_array()
        if hasattr(self, "select_display_array_combo_entry"):
            self.select_display_array_combo_entry()

    def _refresh_views_for_display_array(self):
        # View-only change: retain device configuration and all computation state.
        for curve in getattr(self, 'spectrum_curves', {}).values():
            curve.setVisible(False)
        if hasattr(self, 'spectrum_display_cache'):
            self.spectrum_display_cache = {'channels': [], 'freqs_show_hz': []}
        if hasattr(self, "_clear_all_plot_curves"):
            self._clear_all_plot_curves()
        for name in ("refresh_spectrum_package_options", "refresh_pzt_decay_signals", "refresh_force_calibration_sources"):
            if hasattr(self, name):
                getattr(self, name)()
        for name in ("_last_spectrum_signature", "_pressure_map_render_cache_key"):
            if hasattr(self, name):
                setattr(self, name, None)
        if hasattr(self, "trigger_plot_update"):
            self.trigger_plot_update()
        for name in ("update_spectrum", "update_signal_integration_plot", "update_heatmap_plot", "_render_pressure_force_display"):
            if hasattr(self, name):
                getattr(self, name)()
        if hasattr(self, 'refresh_live_decay_preview'):
            self.refresh_live_decay_preview()
