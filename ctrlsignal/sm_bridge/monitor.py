from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .bridge import ActionMapping, decode_lsl_probabilities, pull_latest_sample


@dataclass(frozen=True)
class StreamSpec:
    property: str
    value: str
    type: str


def decode_output_sample(payload: Any, signals: Sequence[str]) -> dict[str, float]:
    """Convert a re-read BCIControlSignal payload into binary action activity."""
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes, bytearray)):
        payload = payload[0] if len(payload) == 1 else payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return {signal: 0.0 for signal in signals}
    if not isinstance(payload, dict):
        return {signal: 0.0 for signal in signals}
    has_active_snapshot = isinstance(payload.get("active"), list)
    active = {str(item) for item in payload.get("active", [])}
    signal = str(payload.get("signal", ""))
    if payload.get("phase") == "stop":
        active.discard(signal)
    return {
        name: 1.0
        if name in active or (not has_active_snapshot and name == signal and signal != "idle")
        else 0.0
        for name in signals
    }


def decode_input_sample(
    payload: Any,
    mappings: Sequence[ActionMapping],
) -> dict[str, float]:
    """Decode one LSL outlet schema; keyboard rows are not part of the vector."""
    raw = payload[0] if len(payload) == 1 else payload
    return decode_lsl_probabilities(raw, mappings, [item.signal for item in mappings])


class LSLValueMonitor:
    """Read actual LSL samples on a worker and expose one latest value snapshot."""

    def __init__(
        self,
        specs_provider: Callable[[], dict[StreamSpec, Sequence[ActionMapping] | None]],
        signals_provider: Callable[[], Sequence[str]],
        *,
        output: bool = False,
        event_callback: Callable[[str, str], None] | None = None,
    ) -> None:
        self._specs_provider = specs_provider
        self._signals_provider = signals_provider
        self._output = output
        self._event_callback = event_callback
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._values: dict[str, float] = {}
        self._updated_at = 0.0
        self._reported_states: dict[StreamSpec, str] = {}

    def _report(self, spec: StreamSpec, state: str, detail: str) -> None:
        if self._event_callback is None or self._reported_states.get(spec) == state:
            return
        self._reported_states[spec] = state
        self._event_callback(state, detail)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="sm-bridge-output-monitor" if self._output else "sm-bridge-input-monitor",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.3)
        self._thread = None

    def snapshot(self, *, stale_after_s: float) -> dict[str, float]:
        signals = tuple(self._signals_provider())
        with self._lock:
            if time.monotonic() - self._updated_at > stale_after_s:
                return {signal: 0.0 for signal in signals}
            return {signal: self._values.get(signal, 0.0) for signal in signals}

    def _run(self) -> None:
        try:
            from pylsl import StreamInlet, resolve_byprop
        except ImportError:
            return
        inlets: dict[StreamSpec, Any] = {}
        last_resolve: dict[StreamSpec, float] = {}
        while not self._stop.is_set():
            desired = self._specs_provider()
            inlets = {spec: inlet for spec, inlet in inlets.items() if spec in desired}
            now = time.monotonic()
            for spec in desired:
                if spec in inlets or now - last_resolve.get(spec, float("-inf")) < 0.5:
                    continue
                last_resolve[spec] = now
                streams = resolve_byprop(spec.property, spec.value, timeout=0.05)
                streams = [stream for stream in streams if stream.type() == spec.type]
                if streams:
                    inlets[spec] = StreamInlet(streams[0], max_buflen=1, recover=False)
                else:
                    self._report(
                        spec,
                        "waiting",
                        f"{spec.property}={spec.value}, type={spec.type}",
                    )
            received: list[dict[str, float]] = []
            for spec, inlet in tuple(inlets.items()):
                sample = None
                try:
                    sample = pull_latest_sample(inlet)
                    if sample:
                        mappings = desired.get(spec)
                        values = (
                            decode_output_sample(sample, self._signals_provider())
                            if self._output
                            else decode_input_sample(sample, mappings or ())
                        )
                        received.append(values)
                        self._report(spec, "connected", f"{spec.value}: sample decoded")
                except Exception as exc:
                    inlets.pop(spec, None)
                    self._report(spec, "error", f"{spec.value}: {exc}; sample={sample!r}")
            if received:
                signals = tuple(self._signals_provider())
                combined = {
                    signal: min(1.0, max(item.get(signal, 0.0) for item in received))
                    for signal in signals
                }
                with self._lock:
                    self._values = combined
                    self._updated_at = time.monotonic()
            self._stop.wait(0.02)
