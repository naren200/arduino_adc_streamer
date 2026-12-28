"""
Data Processing Module
======================
ADC and force data processing, plotting, timing calculations, and spectrum generation.

Module structure:
- serial_parser.py: Parse ASCII serial messages
- binary_processor.py: Process binary ADC data blocks
- adc_filter_engine.py: Plain ADC-only filter design and block-processing engine
- filter_processor.py: Real-time IIR filter pipeline (raw -> processed)
- force_processor.py: Process force sensor data
- processing_stack.py: Main mixin composition layer
"""

from data_processing.binary_processor import BinaryProcessorMixin
from data_processing.adc_plotting import ADCPlottingMixin
from data_processing.capture_cache import CaptureCacheMixin
from data_processing.capture_lifecycle import CaptureLifecycleMixin
from data_processing.filter_processor import FilterProcessorMixin
from data_processing.pzt_ghost_removal import PztGhostRemovalMixin
from data_processing.force_overlay import ForceOverlayMixin
from data_processing.force_processor import ForceProcessorMixin
from data_processing.heatmap_processor import HeatmapProcessorMixin
from data_processing.pressure_map_generator import (
    PressureFieldModel,
    PressureMapGenerator,
    PressureMapResult,
    PressureQuadrantPlane,
)
from data_processing.pressure_map_array_generator import (
    PressureMapArrayGenerator,
    PressureMapArrayForcePackage,
    PressureMapArrayPackage,
    PressureMapArrayResult,
)
from data_processing.pressure_map_mask import PressureMapMaskGeometry, mask_inside_grid
from data_processing.pressure_force_display import (
    ForceMapArrayResult,
    ForceMapPackageResult,
    PressureForceDisplayEngine,
)
from data_processing.signal_integration_processor import SignalIntegrationProcessorMixin
from data_processing.timing_display import TimingDisplayMixin
from data_processing.spectrum_processor import SpectrumProcessorMixin
from data_processing.processing_stack import DataProcessorMixin

__all__ = [
    'DataProcessorMixin',
    'ADCPlottingMixin',
    'CaptureCacheMixin',
    'CaptureLifecycleMixin',
    'BinaryProcessorMixin',
    'FilterProcessorMixin',
    'PztGhostRemovalMixin',
    'ForceOverlayMixin',
    'ForceProcessorMixin',
    'HeatmapProcessorMixin',
    'PressureMapGenerator',
    'PressureFieldModel',
    'PressureMapResult',
    'PressureQuadrantPlane',
    'PressureMapArrayGenerator',
    'PressureMapArrayForcePackage',
    'PressureMapArrayPackage',
    'PressureMapArrayResult',
    'PressureMapMaskGeometry',
    'mask_inside_grid',
    'ForceMapPackageResult',
    'ForceMapArrayResult',
    'PressureForceDisplayEngine',
    'SignalIntegrationProcessorMixin',
    'TimingDisplayMixin',
    'SpectrumProcessorMixin',
]
