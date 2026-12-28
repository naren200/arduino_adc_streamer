"""Numeric LIFO load/unload cancellation, independent of map generation."""

from dataclasses import dataclass
import numpy as np

_FORCE_LAYER_EPSILON_N = 1e-12


@dataclass(slots=True)
class ForceLayer:
    """One loading increment recorded with the exact shape that painted it."""

    shape: np.ndarray  # normalized |jerk| grid, peak == 1.0
    remaining_force_n: float  # magnitude, always >= 0


def reconcile_layers(package, current_normal, shape):
    polarity = 0 if current_normal == 0 else (1 if current_normal > 0 else -1)
    if polarity and package.applied_polarity and polarity != package.applied_polarity:
        clear_layers(package)
    delta = abs(current_normal) - package.applied_load_n
    if delta > _FORCE_LAYER_EPSILON_N:
        if shape is None:
            return
        top = package.force_layers[-1] if package.force_layers else None
        if top is not None and np.array_equal(top.shape, shape):
            top.remaining_force_n += delta
        else:
            package.force_layers.append(ForceLayer(shape.copy(), delta))
        package.accumulated_force_grid_n += shape * delta
        package.applied_load_n += delta
    elif delta < -_FORCE_LAYER_EPSILON_N:
        remove = -delta
        while remove > _FORCE_LAYER_EPSILON_N and package.force_layers:
            layer = package.force_layers[-1]
            take = min(layer.remaining_force_n, remove)
            package.accumulated_force_grid_n -= layer.shape * take
            layer.remaining_force_n -= take
            package.applied_load_n -= take
            remove -= take
            if layer.remaining_force_n <= _FORCE_LAYER_EPSILON_N:
                package.force_layers.pop()
        if not package.force_layers:
            package.accumulated_force_grid_n = np.zeros_like(
                package.accumulated_force_grid_n
            )
            package.applied_load_n = 0.0
    if polarity:
        package.applied_polarity = polarity
    elif package.applied_load_n <= _FORCE_LAYER_EPSILON_N:
        package.applied_polarity = 0


def clear_layers(package):
    package.force_layers.clear()
    package.accumulated_force_grid_n = np.zeros_like(package.accumulated_force_grid_n)
    package.applied_load_n = 0.0
