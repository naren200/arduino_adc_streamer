"""Ungated V1 package charge of a growing capture, adding only the new sweeps.

The start-up check (once a second) and the live plot (every 0.25 s) both need
``fm.accumulate`` over the whole capture so far. Recalculating it from the first
sample makes each call slower as the capture grows. ``IncrementalCharge`` keeps
the sums and processes only the sweeps added since the previous call. Each
visit's increment depends only on the visit before it, and cumulative sums are
continued in the same order, so the result is bit-identical to a whole
recalculation (``tests/test_live_charge.py``).
"""
import threading

import numpy as np

from . import force_model as fm


class IncrementalCharge:
    def __init__(self, models, *, polarity, leakage, route_polarity):
        self.models, self.polarity = models, polarity
        self.leakage, self.route_polarity = leakage, route_polarity
        self.lock = threading.Lock()
        self._reset()

    def _reset(self):
        self.refs = None
        self.count = 0
        self.route_t, self.route_q = {}, {}
        self.t = self.q = self.dq = np.zeros(0)
        self.route = np.zeros(0, dtype=int)
        self.previous = {}

    def update(self, samples):
        """``samples``: the whole capture so far, every route with the same number of sweeps."""
        with self.lock:
            refs = list(samples)
            lengths = {len(samples[r]["t"]) for r in refs}
            if len(lengths) != 1:
                # Unequal routes cannot be merged block by block; recalculate everything.
                return fm.accumulate(self.models, samples, None, self.polarity, self.leakage, None,
                                     self.route_polarity)
            n = lengths.pop()
            if not n:
                return fm.accumulate(self.models, samples, None, self.polarity, self.leakage, None,
                                     self.route_polarity)
            if refs != self.refs or n < self.count:
                self._reset()
                self.refs = refs
            if n > self.count:
                self._append(samples, n)
            return fm.GroupCharge(self.t, self.q, self.dq, self.route,
                                  {r: (self.route_t[r], self.route_q[r]) for r in self.refs})

    def _append(self, samples, n):
        first = max(self.count - 1, 0)                   # one earlier visit links the first new one
        skip = 1 if self.count else 0
        times, increments, indices = [], [], []
        for k, ref in enumerate(self.refs):
            part = {key: np.asarray(value)[first:n] for key, value in samples[ref].items()}
            dq = fm.accumulate({ref: self.models[ref]}, {ref: part}, None, self.polarity, self.leakage,
                               None, self.route_polarity).dq[skip:]
            t = np.asarray(part["t"], dtype=np.float64)[skip:]
            if self.count and t[0] <= self.route_t[ref][-1]:
                raise fm.ModelError("route %s timestamps must be finite, ordered and match samples" % (ref,))
            last = self.route_q[ref][-1:] if self.count else np.zeros(1)
            q = np.cumsum(np.concatenate([last, dq]))[1:]
            self.route_t[ref] = np.concatenate([self.route_t.get(ref, np.zeros(0)), t])
            self.route_q[ref] = np.concatenate([self.route_q.get(ref, np.zeros(0)), q])
            times.append(t)
            increments.append(dq)
            indices.append(np.full(len(t), k))
        t_new = np.concatenate(times)
        order = np.argsort(t_new, kind="stable")
        if self.count and t_new[order[0]] <= self.t[-1]:
            # A new sweep overlaps an old one; the block merge would differ from a global sort.
            self._reset()
            self.refs = list(samples)
            return self._append(samples, n)
        dq_new = np.concatenate(increments)[order]
        last = self.q[-1:] if self.count else np.zeros(1)
        self.t = np.concatenate([self.t, t_new[order]])
        self.dq = np.concatenate([self.dq, dq_new])
        self.q = np.concatenate([self.q, np.cumsum(np.concatenate([last, dq_new]))[1:]])
        self.route = np.concatenate([self.route, np.concatenate(indices)[order]])
        self.count = n
