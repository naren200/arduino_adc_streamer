"""Compatibility module identity for the shared TestBoard forward model."""
import sys
from pzt_force_engine.boards.testboard_7953.v1 import forward as _implementation

sys.modules[__name__] = _implementation
