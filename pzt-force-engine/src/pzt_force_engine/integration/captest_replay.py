"""CapTest diagnostic accumulation and replay with its explicit provisional gain.

This consumer profile retains recording history on purpose. It does not grant
compact SensorParams calibration readiness to provisional/initial gains.
"""

import math
from dataclasses import dataclass, replace
import numpy as np
from pzt_force_engine.boards.testboard_7953.v1 import (
    forward as fm,
    corrections as force_zero,
)
from .raw import ordered_sum


@dataclass
class DisplayFrame:
    t: np.ndarray
    force: np.ndarray
    channels: dict
    warnings: list
    param_force: object = None
    drift_force: object = None
    param_channels: object = None
    drift_channels: object = None
    zeroed_counts: object = None

    def __post_init__(self):
        if self.param_force is None:self.param_force=self.force
        if self.drift_force is None:self.drift_force=np.zeros_like(self.force)
        if self.param_channels is None:self.param_channels=self.channels
        if self.drift_channels is None:self.drift_channels={r:(t,np.zeros_like(y)) for r,(t,y) in self.channels.items()}
        if self.zeroed_counts is None:self.zeroed_counts={}

    def for_correction(self,enabled=True):
        channels={r:(t,y-self.drift_channels[r][1] if enabled else y) for r,(t,y) in self.param_channels.items()}
        return replace(self,force=self.param_force-self.drift_force if enabled else self.param_force,channels=channels)



class ForceAccumulator:
    """Incremental shared-model integration; keep full traces but thin live views."""

    def __init__(self, parameters):
        self.bridge=None
        if hasattr(parameters,'backend'):
            from .captest_accumulator import BackendAccumulator
            self.bridge=BackendAccumulator(parameters,parameters.backend())
        self.parameters = parameters
        self.previous = {}
        self.route_q = {r: 0.0 for r in parameters.models}
        self.group_q = 0.0
        self.routes = {r: [] for r in parameters.models}
        self.group = []
        self.warnings = set()
        self.count = 0

    def append(self, samples):
        if self.bridge is not None:return self.bridge.append(samples)
        combined = {}
        carry = {}
        for ref, data in samples.items():
            carry[ref] = ref in self.previous
            combined[ref] = {
                key: np.concatenate((self.previous[ref][key], value))
                if carry[ref]
                else np.asarray(value)
                for key, value in data.items()
            }
        p = self.parameters
        charge = fm.accumulate(
            p.models,
            combined,
            force_zero.bias_values(p.drift),
            p.polarity,
            p.leakage,
            force_zero.drift_values(p.drift),
            p.route_polarity,
        )
        times, increments = [], []
        for route_index, (ref, (t, q)) in enumerate(charge.per_route_q.items()):
            skip = 1 if carry[ref] else 0
            inc = charge.dq[charge.route == route_index][skip:]
            tt, qq = (
                t[skip:].copy(),
                ordered_sum(inc[:, None], np.array([self.route_q[ref]]))[:, 0],
            )
            self.route_q[ref] = float(qq[-1])
            self.routes[ref].append((tt, qq))
            times.append(tt)
            increments.append(inc)
            self.previous[ref] = {
                key: np.asarray(value)[-1:].copy()
                for key, value in samples[ref].items()
            }
            report = fm.range_report(
                p.models[ref],
                samples[ref]["volts"],
                span_volts=p.provenance["span_volts"],
            )
            name = p.positions[ref]
            if report["clipped"]:
                self.warnings.add(
                    name + ": ADC clipping/headroom; force may be incomplete"
                )
            if report["outside_fitted_range"] or report["above_vd_count"]:
                self.warnings.add(name + ": electrical model extrapolation")
        order = np.argsort(np.concatenate(times), kind="stable")
        tt = np.concatenate(times)[order]
        qq = ordered_sum(
            np.concatenate(increments)[order, None], np.array([self.group_q])
        )[:, 0]
        self.group_q = float(qq[-1])
        self.group.append((tt, qq))
        self.count += 1
        if self.count % 64 == 0:
            self.group = self._merge_tail(self.group)
            self.routes = {
                r: self._merge_tail(parts) for r, parts in self.routes.items()
            }

    @staticmethod
    def _merge_tail(parts):
        # Merge just the newest blocks; no repeated concatenation of all history.
        if len(parts) < 64:
            return parts
        tail = parts[-64:]
        return parts[:-64] + [
            (np.concatenate([v[0] for v in tail]), np.concatenate([v[1] for v in tail]))
        ]

    @staticmethod
    def _joined(parts, limit=None):
        if not parts:
            return np.zeros(0), np.zeros(0)
        count = sum(len(v[0]) for v in parts)
        step = max(1, math.ceil(count / limit)) if limit else 1
        times, values = [], []
        offset = 0
        for t, q in parts:
            start = (-offset) % step
            times.append(t[start::step])
            values.append(q[start::step])
            offset += len(t)
        # Always retain the newest value in the live view.
        if limit and (count - 1) % step:
            times.append(parts[-1][0][-1:])
            values.append(parts[-1][1][-1:])
        return np.concatenate(times), np.concatenate(values)

    def frame(self, full=False):
        if self.bridge is not None:return self.bridge.frame(full)
        t, q = self._joined(self.group, None if full else 6000)
        channels = {
            r: self._joined(parts, None if full else 3000)
            for r, parts in self.routes.items()
            if parts
        }
        return DisplayFrame(
            t,
            q / self.parameters.d33,
            {r: (tt, qq / self.parameters.d33) for r, (tt, qq) in channels.items()},
            sorted(self.warnings),
        )


def calculate_frame(parameters, samples):
    if hasattr(parameters,"backend"):
        accumulator=ForceAccumulator(parameters)
        accumulator.append(samples)
        return accumulator.frame(full=True)
    if not samples or not any(len(d["t"]) for d in samples.values()):
        return DisplayFrame(np.zeros(0), np.zeros(0), {}, [])
    charge = fm.accumulate(
        parameters.models,
        samples,
        force_zero.bias_values(parameters.drift),
        parameters.polarity,
        parameters.leakage,
        force_zero.drift_values(parameters.drift),
        parameters.route_polarity,
    )
    channels = {
        ref: (t.copy(), (q - q[0]) / parameters.d33)
        for ref, (t, q) in charge.per_route_q.items()
    }
    warnings = []
    for ref, data in samples.items():
        report = fm.range_report(
            parameters.models[ref],
            data["volts"],
            span_volts=parameters.provenance["span_volts"],
        )
        name = parameters.positions[ref]
        if report["clipped"]:
            warnings.append(name + ": ADC clipping/headroom; force may be incomplete")
        if report["outside_fitted_range"] or report["above_vd_count"]:
            warnings.append(name + ": electrical model extrapolation")
    return DisplayFrame(
        charge.t.copy(), charge.force(parameters.d33), channels, warnings
    )
