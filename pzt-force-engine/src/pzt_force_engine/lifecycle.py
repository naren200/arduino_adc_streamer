"""Measurement zero retains electrical history; discontinuity breaks it."""

from dataclasses import dataclass, field


@dataclass
class Lifecycle:
    generation: int = 0
    pending: list = field(default_factory=list)

    def transition(self, reason, position=None):
        self.generation += 1
        self.pending.append((self.generation, reason, position))

    def take_events(self):
        events = tuple(self.pending)
        self.pending.clear()
        return events


class SharedSession:
    """Publish one immutable engine result to subscribers of the same config."""

    def __init__(self, engine):
        self.engine = engine
        self._subscribers = {}
        self._unprocessed_input = False
        self._last_batch = None
        self.last_result = None
        self.subscriber_errors = ()

    def subscribe(self, name, callback):
        if name in self._subscribers:
            raise ValueError(f"subscriber already registered: {name}")
        self._subscribers[name] = callback

    def unsubscribe(self, name):
        self._subscribers.pop(name, None)

    def process(self, batch):
        if batch is self._last_batch:
            return self.last_result
        if not self._subscribers:
            self._unprocessed_input = True
            self.last_result = None
            self._last_batch = batch
            return None
        if self._unprocessed_input:
            self.engine.reset("no subscribers processed input")
            self._unprocessed_input = False
        result = self.engine.process(batch)
        self._last_batch, self.last_result = batch, result
        errors = []
        for name, callback in tuple(self._subscribers.items()):
            try:
                callback(result)
            except Exception as error:
                errors.append((name, str(error)))
        self.subscriber_errors = tuple(errors)
        return result
