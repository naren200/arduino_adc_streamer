"""
Plot Export Mixin
=================
Handles plot image export operations.
"""


from diagnostics import diagnostic
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QMessageBox
from pyqtgraph.exporters import ImageExporter

from constants.plotting import PLOT_EXPORT_WIDTH


class PlotExporterMixin:
    """Mixin class for plot export operations."""
    
    def save_plot_image(self):
        """Save the current plot as an image."""
        # Check if we have any captured data (either in buffer or in list)
        has_data = (self.raw_data_buffer is not None and self.sweep_count > 0) or len(self.raw_data) > 0
        if not has_data:
            QMessageBox.warning(self, "No Data", "No plot to save.")
            return

        directory = Path(self.dir_input.text())
        filename = self.filename_input.text()
        # Use minute-resolution filenames (no seconds)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M")

        image_path = directory / f"{filename}_{timestamp}.png"

        try:
            self._render_time_series_image().save(str(image_path))

            self.log_status(f"Plot image saved to {image_path}")
            QMessageBox.information(
                self,
                "Save Successful",
                f"Plot image saved successfully:\n{image_path}"
            )

        except Exception as e:
            diagnostic(self, 'error', f"ERROR: Failed to save plot image - {e}", status='Plot save failed. See log for details.')
            QMessageBox.critical(self, "Save Error", f"Failed to save plot image:\n{e}")

    def _render_time_series_image(self) -> QImage:
        """Render the visible Time Series plots, stacked top to bottom when two are shown."""
        plots = [widget for widget in self._time_series_plot_widgets() if widget.isVisibleTo(self)]
        images = [self._render_plot_image(widget) for widget in plots or [self.plot_widget]]
        if len(images) == 1:
            return images[0]
        combined = QImage(
            max(image.width() for image in images),
            sum(image.height() for image in images),
            QImage.Format.Format_ARGB32,
        )
        combined.fill(Qt.GlobalColor.white)
        painter = QPainter(combined)
        top = 0
        for image in images:
            painter.drawImage(0, top, image)
            top += image.height()
        painter.end()
        return combined

    @staticmethod
    def _render_plot_image(widget) -> QImage:
        exporter = ImageExporter(widget.plotItem)
        exporter.parameters()['width'] = PLOT_EXPORT_WIDTH  # High resolution
        return exporter.export(toBytes=True)
