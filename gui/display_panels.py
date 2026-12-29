"""
Display Panels Mixin
====================
GUI components for plot display, visualization controls, and timing information.
Includes the active tabbed interface for time-series, spectrum, and sensor views.
"""

from PyQt6.QtWidgets import (
    QGroupBox, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, 
    QPushButton, QComboBox, QCheckBox, QSpinBox, QDoubleSpinBox, QWidget, QScrollArea, QTabWidget,
    QSizePolicy, QButtonGroup, QFrame,
)
from PyQt6.QtCore import Qt
import pyqtgraph as pg
import types

from constants.ui import (
    CHANNEL_SCROLL_HEIGHT,
    ANALYSIS_TAB_NAME,
    DEFAULT_WINDOW_SIZE,
    HEATMAP_TAB_NAME,
    PRESSURE_MAP_TAB_NAME,
    PZT_RS_PZT_TAB_NAME,
    ROSETTE_TAB_NAME,
    SENSOR_TAB_NAME,
    SPECTRUM_TAB_NAME,
    TIME_SERIES_TAB_NAME,
    WINDOW_SIZE_MAX,
    WINDOW_SIZE_MIN,
)
from constants.plotting import (
    ROSETTE_FIXED_Y_DECIMALS,
    ROSETTE_FIXED_Y_MAX_DEFAULT_OHMS,
    ROSETTE_FIXED_Y_MAX_LIMIT_OHMS,
    ROSETTE_FIXED_Y_MIN_DEFAULT_OHMS,
    ROSETTE_FIXED_Y_MIN_LIMIT_OHMS,
    ROSETTE_FIXED_Y_STEP_OHMS,
    ROSETTE_MOVING_AVERAGE_DEFAULT_SAMPLES,
    ROSETTE_MOVING_AVERAGE_MAX_SAMPLES,
    ROSETTE_MOVING_AVERAGE_MIN_SAMPLES,
)
from constants.pzt_ghost import (
    PZT_GHOST_ATTENUATION_DECIMALS,
    PZT_GHOST_ATTENUATION_MAX,
    PZT_GHOST_ATTENUATION_MIN,
    PZT_GHOST_ATTENUATION_STEP,
    PZT_GHOST_DEFAULT_ATTENUATION,
)
from data_processing.channel_selection import ArrayScope, PlotLayout, SECONDARY_ARRAY_ID
from gui.channel_chip_panel import ChannelChipPanel, FlowLayout
from gui.custom_widgets import NonScrollableDoubleSpinBox as QDoubleSpinBox

CONTROLS_MARGINS = (6, 4, 6, 4)
TIMING_MARGINS = (6, 0, 6, 0)
CONTROLS_SPACING = 4
TIME_SERIES_PLOT_STRETCH = 1
TIME_SERIES_FIXED_STRETCH = 0
PLOT_LEGEND_OFFSET = (10, 10)
LEGEND_TEXT_COLOR = '#1f2933'
CONTROLS_DIVIDER_COLOR = '#c4cad1'
CONTROLS_DIVIDER_HEIGHT = 20
PLOT_TOGGLE_STYLE = (
    "QPushButton { padding: 3px 12px; border: 1px solid #aab2bb; border-radius: 3px; background: #f6f7f9; color: #1f2933; }"
    "QPushButton:hover { border-color: #6b7a8a; }"
    "QPushButton:checked { background: #dfe6ee; border-color: #6b7a8a; font-weight: bold; }"
    "QPushButton:disabled { color: #98a1ab; }"
)


class DisplayPanelsMixin:
    """Mixin class for display and visualization GUI components."""
    
    def create_plot_section(self) -> QWidget:
        """Create tabbed visualization section with active application views.
        
        Returns:
            QWidget: Widget containing Time Series, Spectrum, and Sensor tabs.
        """
        # Create tab widget
        self.visualization_tabs = QTabWidget()
        
        # Create time-series tab
        timeseries_tab = self.create_timeseries_tab()
        self.timeseries_tab_index = self.visualization_tabs.addTab(timeseries_tab, TIME_SERIES_TAB_NAME)

        rosette_tab = self.create_rosette_timeseries_tab()
        self.rosette_tab_index = self.visualization_tabs.addTab(rosette_tab, ROSETTE_TAB_NAME)
        self.visualization_tabs.setTabVisible(self.rosette_tab_index, False)

            # Create pressure map tab (from PressureMapPanelMixin)
        signal_integration_tab = self.create_signal_integration_tab()
        self.signal_integration_tab_index = self.visualization_tabs.addTab(signal_integration_tab, PRESSURE_MAP_TAB_NAME)

        heatmap_tab = self.create_heatmap_tab()
        self.heatmap_tab_index = self.visualization_tabs.addTab(heatmap_tab, HEATMAP_TAB_NAME)

        # Create spectrum tab (from SpectrumPanelMixin)
        spectrum_tab = self.create_spectrum_tab()
        self.spectrum_tab_index = self.visualization_tabs.addTab(spectrum_tab, SPECTRUM_TAB_NAME)

        analysis_tab = self.create_analysis_tab()
        self.analysis_tab_index = self.visualization_tabs.addTab(analysis_tab, ANALYSIS_TAB_NAME)

        # Create sensor tab last (from SensorPanelMixin)
        sensor_tab = self.create_sensor_tab()
        self.sensor_tab_index = self.visualization_tabs.addTab(sensor_tab, SENSOR_TAB_NAME)
        
        return self.visualization_tabs
    
    def create_timeseries_tab(self) -> QWidget:
        """Create the traditional time-series plotting tab with controls.
        
        Returns:
            QWidget: Widget containing plot, controls, and timing
        """
        tab_widget = QWidget()
        layout = QVBoxLayout()

        # Plot section
        plot_group = QGroupBox("Real-time Data Visualization")
        plot_layout = QVBoxLayout()

        # Create main plot widget with dual Y-axes (ADC on left, Force on right)
        self.plot_widget = pg.PlotWidget()
        self.plot_widget.setBackground('w')
        self.plot_widget.setLabel('left', 'ADC Value', units='counts')
        self.plot_widget.setLabel('bottom', 'Sample Index')
        self.plot_widget.showGrid(x=True, y=True, alpha=0.3)
        
        # Create a second ViewBox for force data (right Y-axis)
        self.force_viewbox = pg.ViewBox()
        self.plot_widget.scene().addItem(self.force_viewbox)
        self.plot_widget.getAxis('right').linkToView(self.force_viewbox)
        self.plot_widget.setLabel('right', 'Force', units='N')
        self.plot_widget.showAxis('right')

        self._guard_wheel_during_capture(self.plot_widget)
        
        # Add legends
        self.adc_legend = self.plot_widget.addLegend(offset=PLOT_LEGEND_OFFSET, labelTextColor=LEGEND_TEXT_COLOR)
        self.force_legend = pg.LegendItem(offset=(10, 100))
        self.force_legend.setParentItem(self.plot_widget.graphicsItem())
        
        # Connect view resize to update force viewbox geometry
        self.plot_widget.getViewBox().sigResized.connect(self.update_force_viewbox)
        self.update_force_viewbox()

        plot_layout.addWidget(self.plot_widget)
        self.plot_widget_secondary = self._create_secondary_plot()
        plot_layout.addWidget(self.plot_widget_secondary)

        # Combined info label
        self.plot_info_label = QLabel("ADC - Sweeps: 0 | Samples: 0  |  Force: 0 samples  |  Clock: 0.000s")
        plot_layout.addWidget(self.plot_info_label)

        self.charge_time_label = QLabel("")
        self.charge_time_label.setStyleSheet("font-family: monospace;")
        self.charge_time_label.setVisible(False)
        plot_layout.addWidget(self.charge_time_label)

        self.discharge_time_label = QLabel("")
        self.discharge_time_label.setStyleSheet("font-family: monospace;")
        self.discharge_time_label.setVisible(False)
        plot_layout.addWidget(self.discharge_time_label)

        plot_group.setLayout(plot_layout)
        layout.addWidget(plot_group, TIME_SERIES_PLOT_STRETCH)
        layout.addWidget(self.create_timing_section(), TIME_SERIES_FIXED_STRETCH)
        layout.addWidget(self.create_visualization_controls(), TIME_SERIES_FIXED_STRETCH)

        tab_widget.setLayout(layout)
        return tab_widget

    def _guard_wheel_during_capture(self, plot):
        """Ignore wheel zoom while capturing to avoid heavy redraws freezing the UI."""
        view_box = plot.getViewBox()
        view_box._orig_wheel_event = view_box.wheelEvent
        plot._orig_wheel_event = plot.wheelEvent

        def wheel_guard(original):
            def guarded(_self, event, **kwargs):
                if getattr(self, 'is_capturing', False):
                    event.ignore()
                    return
                original(event, **kwargs)
            return guarded

        view_box.wheelEvent = types.MethodType(wheel_guard(view_box._orig_wheel_event), view_box)
        plot.wheelEvent = types.MethodType(wheel_guard(plot._orig_wheel_event), plot)

    def _create_secondary_plot(self) -> pg.PlotWidget:
        """Second stacked plot for array 2: same styling, no force axis, X linked to the primary."""
        plot = pg.PlotWidget()
        plot.setBackground('w')
        plot.setLabel('left', 'ADC Value', units='counts')
        plot.setLabel('bottom', 'Time', units='s')
        plot.showGrid(x=True, y=True, alpha=0.3)
        plot.addLegend(offset=PLOT_LEGEND_OFFSET, labelTextColor=LEGEND_TEXT_COLOR)
        plot.setXLink(self.plot_widget)
        self._guard_wheel_during_capture(plot)
        plot.setVisible(False)
        return plot

    def create_rosette_timeseries_tab(self) -> QWidget:
        """Create the Rosette time-series plotting tab used by PZT_RS mode."""
        tab_widget = QWidget()
        layout = QVBoxLayout()

        plot_group = QGroupBox("Rosette Time Series")
        plot_layout = QVBoxLayout()

        self.rosette_plot_widget = pg.PlotWidget()
        self.rosette_plot_widget.setBackground('w')
        self.rosette_plot_widget.setLabel('left', 'Resistance', units='')
        self.rosette_plot_widget.setLabel('bottom', 'Time', units='s')
        self.rosette_plot_widget.showGrid(x=True, y=True, alpha=0.3)
        self.rosette_plot_widget.setMouseEnabled(x=False, y=False)
        self.rosette_plot_widget.setMenuEnabled(False)

        self.rosette_force_viewbox = pg.ViewBox()
        self.rosette_plot_widget.scene().addItem(self.rosette_force_viewbox)
        self.rosette_plot_widget.getAxis('right').linkToView(self.rosette_force_viewbox)
        # Do NOT use setXLink here — bidirectional X linking causes the force viewbox's
        # autorange (with no data) to propagate back to the main plot and disable its
        # X autorange, making RS curves invisible. Instead, sync one-directionally via
        # sigXRangeChanged in _sync_rosette_force_x_range.
        self.rosette_plot_widget.setLabel('right', 'Force', units='N')
        self.rosette_plot_widget.showAxis('right')

        self.rosette_plot_widget.addLegend(offset=(10, 10))
        self.rosette_force_legend = pg.LegendItem(offset=(10, 100))
        self.rosette_force_legend.setParentItem(self.rosette_plot_widget.graphicsItem())
        self.rosette_plot_widget.getViewBox().sigResized.connect(self.update_rosette_force_viewbox)
        self.rosette_plot_widget.getViewBox().sigXRangeChanged.connect(self._sync_rosette_force_x_range)
        self.update_rosette_force_viewbox()
        plot_layout.addWidget(self.rosette_plot_widget)

        self.rosette_plot_info_label = QLabel("Rosette - Sweeps: 0 | Samples: 0")
        plot_layout.addWidget(self.rosette_plot_info_label)

        plot_group.setLayout(plot_layout)
        layout.addWidget(plot_group)
        layout.addWidget(self.create_rosette_visualization_controls())
        layout.addStretch()

        tab_widget.setLayout(layout)
        return tab_widget

    def create_rosette_visualization_controls(self) -> QGroupBox:
        """Create Rosette-specific visibility and display controls."""
        group = QGroupBox("Rosette Visualization Controls")
        main_layout = QVBoxLayout()

        channel_group = QGroupBox("Display Rosettes")
        channel_main_layout = QVBoxLayout()

        self.rosette_channel_checkboxes_container = QWidget()
        self.rosette_channel_checkboxes_layout = QGridLayout()
        self.rosette_channel_checkboxes_layout.setSpacing(5)
        self.rosette_channel_checkboxes_container.setLayout(self.rosette_channel_checkboxes_layout)

        scroll = QScrollArea()
        scroll.setWidget(self.rosette_channel_checkboxes_container)
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(CHANNEL_SCROLL_HEIGHT)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        channel_main_layout.addWidget(scroll)

        btn_layout = QHBoxLayout()
        self.rosette_select_all_btn = QPushButton("All")
        self.rosette_select_all_btn.clicked.connect(self.select_all_rosette_channels)
        self.rosette_select_all_btn.setMaximumWidth(60)
        btn_layout.addWidget(self.rosette_select_all_btn)

        self.rosette_deselect_all_btn = QPushButton("None")
        self.rosette_deselect_all_btn.clicked.connect(self.deselect_all_rosette_channels)
        self.rosette_deselect_all_btn.setMaximumWidth(60)
        btn_layout.addWidget(self.rosette_deselect_all_btn)
        btn_layout.addStretch()
        channel_main_layout.addLayout(btn_layout)

        channel_group.setLayout(channel_main_layout)
        main_layout.addWidget(channel_group)

        display_group = QGroupBox("Display Mode")
        display_layout = QGridLayout()

        self.rosette_subtract_baseline_check = QCheckBox("Subtract Baseline")
        self.rosette_subtract_baseline_check.setChecked(False)
        self.rosette_subtract_baseline_check.setToolTip("Subtract the Rosette baseline captured by Zero Signals")
        self.rosette_subtract_baseline_check.stateChanged.connect(self.trigger_plot_update)
        display_layout.addWidget(self.rosette_subtract_baseline_check, 0, 0)

        self.rosette_zero_signals_btn = QPushButton("Zero Signals")
        self.rosette_zero_signals_btn.setToolTip("Capture each Rosette baseline from the latest samples")
        self.rosette_zero_signals_btn.setMaximumWidth(90)
        self.rosette_zero_signals_btn.clicked.connect(self.zero_rosette_plot_baselines)
        display_layout.addWidget(self.rosette_zero_signals_btn, 0, 1)

        self.rosette_moving_average_check = QCheckBox("Moving Avg")
        self.rosette_moving_average_check.setChecked(False)
        self.rosette_moving_average_check.setToolTip("Show a trailing moving average for each Rosette")
        self.rosette_moving_average_check.stateChanged.connect(self.trigger_plot_update)
        display_layout.addWidget(self.rosette_moving_average_check, 0, 2)

        display_layout.addWidget(QLabel("Samples:"), 0, 3)
        self.rosette_moving_average_spin = QSpinBox()
        self.rosette_moving_average_spin.setRange(
            ROSETTE_MOVING_AVERAGE_MIN_SAMPLES,
            ROSETTE_MOVING_AVERAGE_MAX_SAMPLES,
        )
        self.rosette_moving_average_spin.setValue(ROSETTE_MOVING_AVERAGE_DEFAULT_SAMPLES)
        self.rosette_moving_average_spin.setToolTip("Trailing sample count used by Rosette moving average")
        self.rosette_moving_average_spin.valueChanged.connect(self.trigger_plot_update)
        display_layout.addWidget(self.rosette_moving_average_spin, 0, 4)

        display_layout.addWidget(QLabel("Y Range:"), 1, 0)
        self.rosette_yaxis_range_combo = QComboBox()
        self.rosette_yaxis_range_combo.addItems(["Adaptive", "Fixed"])
        self.rosette_yaxis_range_combo.setCurrentText("Adaptive")
        self.rosette_yaxis_range_combo.setToolTip("Adaptive: auto-scale to visible Rosette data | Fixed: use Min and Max")
        self.rosette_yaxis_range_combo.currentIndexChanged.connect(self.on_rosette_yaxis_range_changed)
        display_layout.addWidget(self.rosette_yaxis_range_combo, 1, 1)

        self.rosette_yaxis_min_label = QLabel("Min:")
        display_layout.addWidget(self.rosette_yaxis_min_label, 1, 2)
        self.rosette_yaxis_min_spin = QDoubleSpinBox()
        self.rosette_yaxis_min_spin.setRange(
            ROSETTE_FIXED_Y_MIN_LIMIT_OHMS,
            ROSETTE_FIXED_Y_MAX_LIMIT_OHMS,
        )
        self.rosette_yaxis_min_spin.setDecimals(ROSETTE_FIXED_Y_DECIMALS)
        self.rosette_yaxis_min_spin.setSingleStep(ROSETTE_FIXED_Y_STEP_OHMS)
        self.rosette_yaxis_min_spin.setSuffix(" ohm")
        self.rosette_yaxis_min_spin.setValue(ROSETTE_FIXED_Y_MIN_DEFAULT_OHMS)
        self.rosette_yaxis_min_spin.setToolTip("Minimum resistance shown when Rosette Y Range is Fixed")
        self.rosette_yaxis_min_spin.valueChanged.connect(self.on_rosette_yaxis_range_changed)
        display_layout.addWidget(self.rosette_yaxis_min_spin, 1, 3)

        self.rosette_yaxis_max_label = QLabel("Max:")
        display_layout.addWidget(self.rosette_yaxis_max_label, 1, 4)
        self.rosette_yaxis_max_spin = QDoubleSpinBox()
        self.rosette_yaxis_max_spin.setRange(
            ROSETTE_FIXED_Y_MIN_LIMIT_OHMS,
            ROSETTE_FIXED_Y_MAX_LIMIT_OHMS,
        )
        self.rosette_yaxis_max_spin.setDecimals(ROSETTE_FIXED_Y_DECIMALS)
        self.rosette_yaxis_max_spin.setSingleStep(ROSETTE_FIXED_Y_STEP_OHMS)
        self.rosette_yaxis_max_spin.setSuffix(" ohm")
        self.rosette_yaxis_max_spin.setValue(ROSETTE_FIXED_Y_MAX_DEFAULT_OHMS)
        self.rosette_yaxis_max_spin.setToolTip("Maximum resistance shown when Rosette Y Range is Fixed")
        self.rosette_yaxis_max_spin.valueChanged.connect(self.on_rosette_yaxis_range_changed)
        display_layout.addWidget(self.rosette_yaxis_max_spin, 1, 5)
        self.on_rosette_yaxis_range_changed()

        display_group.setLayout(display_layout)
        main_layout.addWidget(display_group)

        force_group = QGroupBox("Display Force")
        force_layout = QHBoxLayout()
        self.rosette_force_x_checkbox = QCheckBox("X Force [N]")
        self.rosette_force_x_checkbox.setChecked(True)
        self.rosette_force_x_checkbox.setStyleSheet("QCheckBox { color: red; }")
        self.rosette_force_x_checkbox.stateChanged.connect(self.update_force_plot)
        force_layout.addWidget(self.rosette_force_x_checkbox)

        self.rosette_force_z_checkbox = QCheckBox("Z Force [N]")
        self.rosette_force_z_checkbox.setChecked(True)
        self.rosette_force_z_checkbox.setStyleSheet("QCheckBox { color: blue; }")
        self.rosette_force_z_checkbox.stateChanged.connect(self.update_force_plot)
        force_layout.addWidget(self.rosette_force_z_checkbox)
        force_layout.addStretch()
        force_group.setLayout(force_layout)
        main_layout.addWidget(force_group)

        group.setLayout(main_layout)
        return group

    def update_pzt_rs_timeseries_tabs_visibility(self):
        """Show the PZT/RS split time-series tabs only for PZT_RS mode."""
        if not hasattr(self, 'visualization_tabs') or not hasattr(self, 'rosette_tab_index'):
            return

        show_rosette = bool(
            hasattr(self, 'is_array_pzt_rs_mode') and self.is_array_pzt_rs_mode()
        )
        self.visualization_tabs.setTabVisible(self.rosette_tab_index, show_rosette)
        self.visualization_tabs.setTabText(
            self.timeseries_tab_index,
            PZT_RS_PZT_TAB_NAME if show_rosette else TIME_SERIES_TAB_NAME,
        )
        if hasattr(self, 'update_rosette_channel_list'):
            self.update_rosette_channel_list()

        if not show_rosette and self.visualization_tabs.currentIndex() == self.rosette_tab_index:
            self.visualization_tabs.setCurrentIndex(self.timeseries_tab_index)
    
    def update_force_viewbox(self):
        """Update force viewbox geometry to match main plot viewbox."""
        if hasattr(self, 'force_viewbox'):
            self.force_viewbox.setGeometry(self.plot_widget.getViewBox().sceneBoundingRect())

    def update_rosette_force_viewbox(self):
        """Update Rosette force viewbox geometry to match the Rosette plot."""
        if not hasattr(self, 'rosette_force_viewbox'):
            return
        self.rosette_force_viewbox.setGeometry(
            self.rosette_plot_widget.getViewBox().sceneBoundingRect()
        )
        self._sync_rosette_force_x_range()

    def _sync_rosette_force_x_range(self, *_args):
        """Push main rosette plot X range into the force viewbox (one-directional, no feedback)."""
        if not hasattr(self, 'rosette_force_viewbox') or not hasattr(self, 'rosette_plot_widget'):
            return
        x_min, x_max = self.rosette_plot_widget.getViewBox().viewRange()[0]
        self.rosette_force_viewbox.setXRange(x_min, x_max, padding=0)

    def on_rosette_yaxis_range_changed(self, _value=None):
        """Apply Rosette Y-axis control visibility and queue a redraw."""
        fixed = (
            hasattr(self, 'rosette_yaxis_range_combo')
            and self.rosette_yaxis_range_combo.currentText() == "Fixed"
        )
        for widget_name in (
            'rosette_yaxis_min_label',
            'rosette_yaxis_min_spin',
            'rosette_yaxis_max_label',
            'rosette_yaxis_max_spin',
        ):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                widget.setVisible(fixed)
        if hasattr(self, 'apply_rosette_y_axis_range'):
            self.apply_rosette_y_axis_range()
        if hasattr(self, 'trigger_plot_update'):
            self.trigger_plot_update()

    def create_visualization_controls(self) -> QGroupBox:
        """Create the Time Series control group: channel chips, view row, display-mode row."""
        group = QGroupBox("Visualization Controls")
        group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        main_layout = QVBoxLayout(group)
        main_layout.setContentsMargins(*CONTROLS_MARGINS)
        main_layout.setSpacing(CONTROLS_SPACING)
        main_layout.addWidget(ChannelChipPanel(self.channel_selection))
        main_layout.addLayout(self._build_controls_row())
        self.channel_selection.subscribe(self._sync_plot_layout_views)
        self._sync_plot_layout_views()
        return group

    @staticmethod
    def _labeled(text: str, *widgets) -> QWidget:
        """A label with its controls as one unit, so a wrapping row never splits them."""
        box = QWidget()
        layout = QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(CONTROLS_SPACING)
        layout.addWidget(QLabel(text))
        for widget in widgets:
            layout.addWidget(widget)
        return box

    def _build_controls_row(self) -> FlowLayout:
        """View and display-mode controls as one flowing row: a single line when the
        window is wide, wrapping onto more lines only as it narrows."""
        row = FlowLayout()
        row.set_justified(True)
        self._add_view_controls(row)
        row.add_widget(self._make_divider())
        self._add_display_mode_controls(row)
        return row

    def _add_view_controls(self, row: FlowLayout) -> None:
        """Y range, units, window size, view buttons and the plot layout toggle."""

        self.yaxis_range_combo = QComboBox()
        self.yaxis_range_combo.addItems(["Adaptive", "Full-Scale"])
        self.yaxis_range_combo.setCurrentIndex(0)  # Default to Adaptive
        self.yaxis_range_combo.setToolTip("Adaptive: Auto-scale to visible data | Full-Scale: 0 to max ADC value")
        self.yaxis_range_combo.currentIndexChanged.connect(self.on_yaxis_range_changed)
        row.add_widget(self._labeled("Y Range:", self.yaxis_range_combo))

        self.yaxis_units_combo = QComboBox()
        self.yaxis_units_combo.addItems(["Values", "Voltage"])
        self.yaxis_units_combo.setToolTip("Values: Raw ADC samples | Voltage: Convert using Vref")
        self.yaxis_units_combo.currentIndexChanged.connect(self.on_yaxis_units_changed)
        row.add_widget(self._labeled("Y Units:", self.yaxis_units_combo))

        self.window_size_spin = QSpinBox()
        self.window_size_spin.setRange(WINDOW_SIZE_MIN, WINDOW_SIZE_MAX)
        self.window_size_spin.setValue(DEFAULT_WINDOW_SIZE)
        self.window_size_spin.setToolTip("Number of sweeps to display during capture (scrolling mode)")
        self.live_time_window_spin = QDoubleSpinBox()
        self.live_time_window_spin.setRange(0.0, 60.0)
        self.live_time_window_spin.setDecimals(3)
        self.live_time_window_spin.setSingleStep(0.1)
        self.live_time_window_spin.setValue(1.0)
        self.live_time_window_spin.setSuffix(' s')
        self.live_time_window_spin.setToolTip('TestBoard live time window; bounded by retained history. Zero uses Window Size in sweeps.')
        self.live_time_window_spin.valueChanged.connect(lambda: self.trigger_plot_update())
        row.add_widget(self._labeled("Window Size:", self.window_size_spin, self.live_time_window_spin))

        self.reset_graph_btn = QPushButton("Reset View")
        self.reset_graph_btn.clicked.connect(self.reset_graph_view)
        self.reset_graph_btn.setToolTip("Reset X-axis to show window size")
        self.reset_graph_btn.setMaximumWidth(100)
        row.add_widget(self.reset_graph_btn)

        self.full_view_btn = QPushButton("Full View")
        self.full_view_btn.clicked.connect(self.full_graph_view)
        self.full_view_btn.setToolTip("Show the complete capture from Start to Stop, loading cache data when needed")
        self.full_view_btn.setMaximumWidth(100)
        self.full_view_btn.setEnabled(False)  # Disabled by default (enabled after capture)
        row.add_widget(self.full_view_btn)

        row.add_widget(self._build_plot_layout_toggle())

    def _build_plot_layout_toggle(self) -> QWidget:
        """'Plots: Stacked | Single' toggle buttons; shown only for two-array boards."""
        self.plot_layout_toggle = QWidget()
        layout = QHBoxLayout(self.plot_layout_toggle)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(CONTROLS_SPACING)
        layout.addWidget(QLabel("Plots:"))
        self.plot_layout_toggle.setStyleSheet(PLOT_TOGGLE_STYLE)
        self.plot_layout_buttons = {}
        group = QButtonGroup(self.plot_layout_toggle)
        for plot_layout, text in ((PlotLayout.STACKED, "Stacked"), (PlotLayout.SINGLE, "Single")):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setToolTip("Draw each array on its own plot" if plot_layout is PlotLayout.STACKED
                              else "Draw every array on one plot")
            button.clicked.connect(lambda _checked=False, chosen=plot_layout: self.channel_selection.set_layout(chosen))
            group.addButton(button)
            layout.addWidget(button)
            self.plot_layout_buttons[plot_layout] = button
        self.plot_layout_toggle.setVisible(False)
        return self.plot_layout_toggle

    def _sync_plot_layout_views(self):
        """Model observer: show/hide the secondary plot, toggle state and plot titles."""
        model = self.channel_selection
        is_stacked = model.is_stacked
        self.plot_widget_secondary.setVisible(is_stacked)
        bottom_axis = self.plot_widget.getAxis('bottom')
        bottom_axis.setStyle(showValues=not is_stacked)
        bottom_axis.showLabel(not is_stacked)
        self.plot_layout_toggle.setVisible(model.is_multi_array)
        self.plot_layout_toggle.setEnabled(model.scope is ArrayScope.BOTH)
        self.plot_layout_buttons[model.layout].setChecked(True)
        self._plot_y_range_signature = None
        self._update_plot_titles()

    def _update_plot_titles(self):
        """Two-array boards title each plot by the array(s) it draws; others keep their own title."""
        model = self.channel_selection
        if not model.is_multi_array:
            return
        if model.is_stacked:
            self.plot_widget.setTitle(f"Array {min(model.array_ids)}")
            self.plot_widget_secondary.setTitle(f"Array {SECONDARY_ARRAY_ID}")
        elif model.scope is ArrayScope.BOTH:
            self.plot_widget.setTitle("Arrays " + " + ".join(str(i) for i in model.array_ids))
        else:
            self.plot_widget.setTitle(f"Array {model.scope.value}")

    @staticmethod
    def _make_divider() -> QFrame:
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFrameShadow(QFrame.Shadow.Plain)
        divider.setStyleSheet(f"color: {CONTROLS_DIVIDER_COLOR};")
        divider.setFixedHeight(CONTROLS_DIVIDER_HEIGHT)
        return divider

    def _add_display_mode_controls(self, row: FlowLayout) -> None:
        """Repeat mode, baseline and ghost controls."""

        self.show_all_repeats_radio = QCheckBox("All Repeats")
        self.show_all_repeats_radio.setChecked(True)
        self.show_all_repeats_radio.toggled.connect(self.trigger_plot_update)
        row.add_widget(self.show_all_repeats_radio)

        self.show_average_radio = QCheckBox("Average")
        self.show_average_radio.setChecked(False)
        self.show_average_radio.toggled.connect(self.trigger_plot_update)
        row.add_widget(self.show_average_radio)
        row.add_widget(self._make_divider())

        self.subtract_baseline_check = QCheckBox("Subtract Baseline")
        self.subtract_baseline_check.setChecked(False)
        self.subtract_baseline_check.setToolTip("Subtract the initial DC baseline from each channel")
        self.subtract_baseline_check.stateChanged.connect(self.trigger_plot_update)
        row.add_widget(self.subtract_baseline_check)

        self.zero_signals_btn = QPushButton("Zero Signals")
        self.zero_signals_btn.setToolTip("Reset the baseline to the current values")
        self.zero_signals_btn.setMaximumWidth(90)
        self.zero_signals_btn.clicked.connect(self.zero_plot_baselines)
        row.add_widget(self.zero_signals_btn)
        row.add_widget(self._make_divider())

        self.remove_ghost_check = QCheckBox("Remove Ghost")
        self.remove_ghost_check.setChecked(False)
        self.remove_ghost_check.setToolTip(
            "Remove previous-channel MUX ghosting from Array PZT data using the existing baseline calibration"
        )
        self.remove_ghost_check.toggled.connect(self._on_pzt_ghost_controls_changed)
        row.add_widget(self.remove_ghost_check)

        self.remove_ghost_attenuation_spin = QDoubleSpinBox()
        self.remove_ghost_attenuation_spin.setRange(PZT_GHOST_ATTENUATION_MIN, PZT_GHOST_ATTENUATION_MAX)
        self.remove_ghost_attenuation_spin.setDecimals(PZT_GHOST_ATTENUATION_DECIMALS)
        self.remove_ghost_attenuation_spin.setSingleStep(PZT_GHOST_ATTENUATION_STEP)
        self.remove_ghost_attenuation_spin.setValue(PZT_GHOST_DEFAULT_ATTENUATION)
        self.remove_ghost_attenuation_spin.setPrefix("Ghost: ")
        self.remove_ghost_attenuation_spin.setToolTip(
            "Fraction of the previous PZT channel's net signal removed from the next channel"
        )
        self.remove_ghost_attenuation_spin.valueChanged.connect(self._on_pzt_ghost_controls_changed)
        row.add_widget(self.remove_ghost_attenuation_spin)

    def _on_pzt_ghost_controls_changed(self, _value=None):
        if not hasattr(self, 'set_pzt_ghost_removal_settings'):
            return
        self.set_pzt_ghost_removal_settings(
            self.remove_ghost_check.isChecked(),
            self.remove_ghost_attenuation_spin.value(),
        )
        # Toggling ghost removal changes whether buffered/incoming blocks are
        # net-space or raw, which the accumulated Force Display state was
        # built against.  Reset it exactly once per toggle, mirroring the
        # Time Series baseline-change reset.
        if hasattr(self, 'reset_pressure_force_display_for_baseline_change'):
            self.reset_pressure_force_display_for_baseline_change()

    def set_pzt_ghost_controls_enabled(self, enabled: bool):
        """Keep canonical-data controls fixed for the duration of a capture."""
        for widget_name in ('remove_ghost_check', 'remove_ghost_attenuation_spin'):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                widget.setEnabled(bool(enabled))

    def create_timing_section(self) -> QWidget:
        """Create the borderless one-line timing strip."""
        strip = QWidget()
        layout = QHBoxLayout(strip)
        layout.setContentsMargins(*TIMING_MARGINS)
        layout.setSpacing(CONTROLS_SPACING)

        layout.addWidget(QLabel("Per-Channel Rate:"))
        self.per_channel_rate_label = QLabel("- Hz")
        self.per_channel_rate_label.setStyleSheet("QLabel { font-weight: bold; color: #2196F3; }")
        layout.addWidget(self.per_channel_rate_label)

        layout.addWidget(QLabel("|"))

        # Keep total-rate label for internal timing updates but hide it from the GUI
        self.total_rate_label = QLabel("- Hz")
        self.total_rate_label.setStyleSheet("QLabel { font-weight: bold; color: #FF9800; }")
        self.total_rate_label.setVisible(False)

        layout.addWidget(QLabel("Sample Interval:"))
        self.between_samples_label = QLabel("- µs")
        self.between_samples_label.setStyleSheet("QLabel { font-weight: bold; }")
        layout.addWidget(self.between_samples_label)

        layout.addWidget(QLabel("|"))

        # Total per-sweep overhead (block gap + mux/settle/transfer), measured
        layout.addWidget(QLabel("Total Overhead:"))
        self.sweep_overhead_label = QLabel("- ms")
        self.sweep_overhead_label.setStyleSheet("QLabel { font-weight: bold; color: #E91E63; }")
        layout.addWidget(self.sweep_overhead_label)

        layout.addWidget(QLabel("|"))

        layout.addWidget(QLabel("Block Gap:"))
        self.block_gap_label = QLabel("- ms")
        self.block_gap_label.setStyleSheet("QLabel { font-weight: bold; }")
        layout.addWidget(self.block_gap_label)

        layout.addStretch()
        return strip
