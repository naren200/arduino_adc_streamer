"""Vectorized shared shear and normal calculation."""

from .shear import decompose
from .normal import _normal_force_total


def compute_shear_normal_batch(values, *, mode="zero_reference"):
    lr, tb, residual, _ = decompose(values, mode=mode)
    return lr, tb, _normal_force_total(residual)


def compute_shear_residual_batch(values, *, mode="zero_reference"):
    return decompose(values, mode=mode)[2]
