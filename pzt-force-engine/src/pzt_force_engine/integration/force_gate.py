"""Frozen baseline band gate; no event resets or automatic zeroing."""
import numpy as np

DEFAULT_THRESHOLD_LSB = 0
MAX_THRESHOLD_LSB = 5
BASELINE_WATCH_S = 10.
EQUIVALENT_RATE_TOOLTIP = ("Assumes one channel produces the package's full calibrated response. "
    "Actual package loading sensitivity depends on how the response is distributed across channels.")


def gate_mask(volts, baseline, threshold=DEFAULT_THRESHOLD_LSB, *, span_volts=2.5):
    if type(threshold) is not int or not 0 <= threshold <= MAX_THRESHOLD_LSB:
        raise ValueError("gate threshold must be an integer from 0 to 5 LSB")
    v = np.asarray(volts)
    if threshold == 0:
        return np.ones(v.shape, bool)
    if baseline is None or not np.isfinite(baseline):
        raise ValueError("gate requires the frozen start-up baseline")
    inside = abs(v - baseline) <= threshold * span_volts / 4096
    passed = np.ones(v.shape, bool)
    if len(v):
        passed[0] = True
        passed[1:] = ~(inside[:-1] & inside[1:])
    return passed


def route_threshold(threshold, ref):
    """``threshold`` is one LSB value for every route, or a mapping route -> LSB."""
    return threshold.get(ref, 0) if isinstance(threshold, dict) else threshold


def any_threshold(threshold):
    return any(threshold.values()) if isinstance(threshold, dict) else bool(threshold)


def apply_gate(charge, samples, baselines, threshold, span_volts):
    # Preserve the original object, operations and rounding when disabled.
    if not any_threshold(threshold):
        return charge
    from pzt_force_engine.boards.testboard_7953.v1.forward import GroupCharge
    dq = charge.dq.copy()
    per_route = {}
    for i, (ref, (t, q)) in enumerate(charge.per_route_q.items()):
        selected = charge.route == i
        dq[selected] = np.where(gate_mask(samples[ref]['volts'], baselines.get(ref),
                                         route_threshold(threshold, ref), span_volts=span_volts),
                                dq[selected], 0.)
        per_route[ref] = t, np.cumsum(dq[selected])
    return GroupCharge(charge.t, np.cumsum(dq), dq, charge.route, per_route)


def equivalent_1ch_rate(threshold, lsb, retained_fraction, charge_factor, gain, dt):
    if not np.isfinite(gain) or gain == 0 or np.any(np.asarray(dt) <= 0):
        raise ValueError("equivalent rate needs nonzero gain and positive visit period")
    return threshold * lsb * (1-np.asarray(retained_fraction)) * np.asarray(charge_factor) / (abs(gain)*dt)


class BaselineWatch:
    def __init__(self, baselines, threshold, span_volts=2.5, watch_s=BASELINE_WATCH_S):
        self.baselines, self.threshold, self.span_volts = dict(baselines), threshold, span_volts
        self.watch_s, self.since, self.warned = watch_s, {}, set()

    def update(self, ref, data):
        threshold = route_threshold(self.threshold, ref)
        if not threshold:
            return self._messages()
        t, v = np.asarray(data['t']), np.asarray(data['volts'])
        outside = abs(v-self.baselines[ref]) > threshold*self.span_volts/4096
        # Scan runs, not visits, so a long high-rate chunk remains cheap.
        edges = np.r_[0, np.flatnonzero(outside[1:] != outside[:-1])+1, len(t)]
        for a,b in zip(edges[:-1],edges[1:]):
            if a == b:
                continue
            if not outside[a]:
                self.since.pop(ref,None)
            else:
                self.since.setdefault(ref,float(t[a]))
                if t[b-1] - self.since[ref] >= self.watch_s:
                    self.warned.add(ref)
        return self._messages()

    def _messages(self):
        return ['route %d:%d has stayed off its baseline for %g s: the baseline may have moved; restart to measure it again' % (*r,self.watch_s)
                for r in sorted(self.warned)]

