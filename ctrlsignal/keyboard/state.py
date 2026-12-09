"""Task-agnostic keyboard signal state machine.

The state machine deliberately has no LSL or GUI dependency. Any source (keyboard,
BCI, EMG, or a replay file) can feed key-down/up events into it and publish the
resulting JSON-compatible frames.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import monotonic


@dataclass(frozen=True)
class SignalEvent:
    signal: str
    action: str
    phase: str  # start, update, stop
    value: float
    timestamp: float


class SignalState:
    """Track independently held keys and emit start/update/stop events."""

    def __init__(
        self,
        mapping: Mapping[str, Mapping[str, object]],
        clock: Callable[[], float] = monotonic,
    ):
        self.mapping = mapping
        self.clock = clock
        self._active: dict[str, str] = {}

    @staticmethod
    def normalize_key(key: str) -> str:
        aliases = {"up": "Up", "down": "Down", "left": "Left", "right": "Right"}
        return aliases.get(key.lower(), key.lower())

    @property
    def active(self) -> tuple[str, ...]:
        return tuple(self._active.values())

    def key_down(self, key: str, now: float | None = None) -> SignalEvent | None:
        key = self.normalize_key(key)
        spec = self.mapping.get(key)
        if spec is None or key in self._active:
            return None
        timestamp = self.clock() if now is None else now
        # Lifecycle commands are edges, not held controls.  In particular, a
        # landing event must not be re-published at the keyboard update rate.
        continuous = bool(spec.get("continuous", True))
        signal = str(spec["signal"])
        if continuous:
            self._active[key] = signal
        return SignalEvent(
            signal,
            str(spec["action"]),
            "start",
            float(spec.get("value", 1.0)),
            timestamp,
        )

    def key_up(self, key: str, now: float | None = None) -> SignalEvent | None:
        key = self.normalize_key(key)
        signal = self._active.pop(key, None)
        if signal is None:
            return None
        spec = self.mapping[key]
        timestamp = self.clock() if now is None else now
        return SignalEvent(signal, str(spec["action"]), "stop", 0.0, timestamp)

    def updates(self, now: float | None = None) -> tuple[SignalEvent, ...]:
        timestamp = self.clock() if now is None else now
        return tuple(
            SignalEvent(
                signal,
                str(self.mapping[key]["action"]),
                "update",
                float(self.mapping[key].get("value", 1.0)),
                timestamp,
            )
            for key, signal in self._active.items()
        )

    def release_all(self, now: float | None = None) -> tuple[SignalEvent, ...]:
        events = []
        for key in tuple(self._active):
            event = self.key_up(key, now)
            if event is not None:
                events.append(event)
        return tuple(events)
