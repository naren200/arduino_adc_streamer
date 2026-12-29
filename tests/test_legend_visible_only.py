"""Legends list only the channels that are currently drawn."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pyqtgraph as pg
from PyQt6.QtWidgets import QApplication

from data_processing.adc_plotting import ADCPlottingMixin

QT_APP = QApplication.instance() or QApplication([])


class _Host(ADCPlottingMixin):
    def __init__(self):
        self.plot_widget = pg.PlotWidget()
        self.plot_widget.addLegend()


class LegendVisibleOnlyTests(unittest.TestCase):
    @staticmethod
    def _names(host):
        return [label.text for _, label in host.plot_widget.getPlotItem().legend.items]

    def test_hidden_curve_is_dropped_and_order_is_kept(self):
        host = _Host()
        host.plot_widget.plot(np.arange(3), np.arange(3), name="first")
        second = host.plot_widget.plot(np.arange(3), np.arange(3), name="second")
        host.plot_widget.plot(np.arange(3), np.arange(3), name="third")
        second.setVisible(False)

        host._sync_legend_with_visible_curves()

        self.assertEqual(self._names(host), ["first", "third"])

    def test_curve_shown_again_returns_in_its_original_position(self):
        host = _Host()
        host.plot_widget.plot(np.arange(3), np.arange(3), name="first")
        second = host.plot_widget.plot(np.arange(3), np.arange(3), name="second")
        second.setVisible(False)
        host._sync_legend_with_visible_curves()

        second.setVisible(True)
        host._sync_legend_with_visible_curves()

        self.assertEqual(self._names(host), ["first", "second"])

    def test_unchanged_drawn_set_does_not_rebuild_the_legend(self):
        host = _Host()
        host.plot_widget.plot(np.arange(3), np.arange(3), name="only")
        host._sync_legend_with_visible_curves()
        rows_before = list(host.plot_widget.getPlotItem().legend.items)

        host._sync_legend_with_visible_curves()

        self.assertEqual(host.plot_widget.getPlotItem().legend.items, rows_before)


if __name__ == "__main__":
    unittest.main()
