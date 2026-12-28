"""Calibrated TestBoard electrical contract; unsupported timing fails closed."""

import numpy as np
from .delta_force import ElectricalStage as Visits
from pzt_force_engine.boards.base import ElectricalResult


class ElectricalStage:
    def __init__(self, config, calibration):
        self.config, self.calibration = config, calibration
        self.visits = Visits(calibration)
        self.packages = (
            {p.package: p for p in calibration.packages} if calibration else {}
        )
        self.previous_domain = None

    def process(
        self,
        volts,
        times,
        *,
        connected_s=None,
        off_s=None,
        pre_sample_s=None,
        routes=(),
        centered=False,
        timing_source="explicit",
        acquisition_signature=None,
    ):
        unavailable = np.full_like(volts, np.nan)
        if centered:
            raise ValueError("TestBoard predictor requires absolute sensor voltage")
        package = self.packages.get(routes[0].package)
        if package is None:
            return ElectricalResult(
                unavailable,
                unavailable,
                quality_reasons=("no SensorParams calibration",),
            )
        if (
            connected_s is None
            or off_s is None
            or timing_source != "verified_route_telemetry"
        ):
            return ElectricalResult(
                unavailable,
                unavailable,
                quality_reasons=(
                    "TestBoard requires verified route connection/release telemetry",
                ),
            )
        ordered = [
            next((r for r in package.routes if r.position == p), None) for p in "CLRTB"
        ]
        if any(r is None for r in ordered):
            return ElectricalResult(
                unavailable,
                unavailable,
                quality_reasons=("incomplete electrical calibration",),
            )
        for actual, model in zip(routes, ordered):
            if (actual.array, actual.adc, actual.input) != (
                model.array,
                *model.model.ref,
            ):
                raise ValueError("physical routing differs from calibration")
            if (
                self.calibration.board_instance
                and actual.board_instance != self.calibration.board_instance
            ):
                raise ValueError("board instance differs from calibration")
        if (
            np.any(~np.isfinite(connected_s))
            or np.any(connected_s <= 0)
            or np.any(~np.isfinite(off_s))
            or np.any(off_s < 0)
        ):
            raise ValueError("invalid TestBoard connected/off timing")
        charge, residual, linked = self.visits.process(
            volts, times, connected_s, off_s, ordered
        )
        reasons = list(package.reasons)
        if (
            not acquisition_signature
            or acquisition_signature != package.capture_signature
        ):
            reasons.append("acquisition signature incompatible/unknown")
        if self.calibration.origin != "hardware":
            reasons.append("calibration is not from hardware")
        span = self.calibration.voltage_span_v
        in_domain = (volts > 8 * span / 4096) & (volts < span * (1 - 8 / 4096))
        for j, route in enumerate(ordered):
            if route.voltage_range is not None:
                in_domain[:, j] &= (volts[:, j] >= route.voltage_range[0]) & (
                    volts[:, j] <= route.voltage_range[1]
                )
            else:
                reasons.append(f"{route.position}: validated voltage domain unknown")
            if route.toff_range is not None and route.leakage.active:
                in_domain[:, j] &= (off_s[:, j] >= route.toff_range[0]) & (
                    off_s[:, j] <= route.toff_range[1]
                )
        if reasons:
            return ElectricalResult(unavailable, charge, residual, tuple(reasons))
        # Per-observation domain failures cannot invalidate an arbitrary whole
        # caller chunk. A sample after an out-of-domain visit seeds a new link.
        previous_domain = np.vstack(
            [
                self.previous_domain
                if self.previous_domain is not None
                else in_domain[0],
                in_domain[:-1],
            ]
        )
        self.previous_domain = in_domain[-1].copy()
        valid = in_domain & previous_domain & linked
        delta = np.where(
            in_domain, np.where(valid, charge / package.gain_c_per_n, 0.0), np.nan
        )
        dynamic = (
            ()
            if np.all(in_domain)
            else ("sample outside calibrated voltage/off-time domain",)
        )
        return ElectricalResult(delta, charge, residual, dynamic, valid)
