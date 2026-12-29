"""Stacked plots: the linked time axis follows the secondary plot when the primary has no data."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pyqtgraph as pg
from PyQt6.QtWidgets import QApplication

from data_processing.adc_plotting import ADCPlottingMixin

QT_APP = QApplication.instance() or QApplication([])
LATE_TIMES = np.linspace(100.0, 101.0, 50)


class _Selection:
    is_stacked = True


class _Host(ADCPlottingMixin):
    def __init__(self):
        self.channel_selection = _Selection()
        self.plot_widget = pg.PlotWidget()
        self.plot_widget_secondary = pg.PlotWidget()
        self.plot_widget_secondary.setXLink(self.plot_widget)
        self.plot_widget.setXRange(0.0, 1.0, padding=0)


class TimeAxisFollowTests(unittest.TestCase):
    def test_primary_empty_pins_axis_to_secondary_data(self):
        host = _Host()
        host.plot_widget_secondary.plot(LATE_TIMES, np.zeros(50))

        host._drive_linked_time_axis()

        low, high = host.plot_widget_secondary.viewRange()[0]
        self.assertAlmostEqual(low, 100.0, places=3)
        self.assertAlmostEqual(high, 101.0, places=3)

    def test_axis_returns_to_auto_range_when_primary_has_data_again(self):
        host = _Host()
        host.plot_widget_secondary.plot(LATE_TIMES, np.zeros(50))
        host._drive_linked_time_axis()

        host.plot_widget.plot(LATE_TIMES, np.ones(50))
        host._drive_linked_time_axis()

        self.assertTrue(host.plot_widget.getViewBox().autoRangeEnabled()[0])

    def test_switching_to_single_layout_releases_the_pinned_axis(self):
        host = _Host()
        host.plot_widget_secondary.plot(LATE_TIMES, np.zeros(50))
        host._drive_linked_time_axis()
        host.channel_selection.is_stacked = False

        host._drive_linked_time_axis()

        self.assertTrue(host.plot_widget.getViewBox().autoRangeEnabled()[0])

    def test_single_layout_leaves_the_axis_alone(self):
        host = _Host()
        host.channel_selection.is_stacked = False
        host.plot_widget_secondary.plot(LATE_TIMES, np.zeros(50))

        host._drive_linked_time_axis()

        self.assertEqual(host.plot_widget.viewRange()[0], [0.0, 1.0])


if __name__ == "__main__":
    unittest.main()
