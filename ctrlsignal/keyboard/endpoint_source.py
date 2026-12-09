"""Endpoint-scoped LSL source discovery shared by controller return streams."""

from __future__ import annotations

from time import monotonic
from typing import Any


class LSLEndpointSource:
    def __init__(
        self,
        stream_type: str,
        stream_suffix: str,
        *,
        resolve_byprop: Any | None = None,
        stream_inlet: Any | None = None,
        clock: Any = monotonic,
        resolve_interval: float = 0.5,
    ) -> None:
        if resolve_byprop is None or stream_inlet is None:
            from pylsl import StreamInlet
            from pylsl import resolve_byprop as pylsl_resolve_byprop

            resolve_byprop = resolve_byprop or pylsl_resolve_byprop
            stream_inlet = stream_inlet or StreamInlet
        self._resolve_byprop = resolve_byprop
        self._stream_inlet = stream_inlet
        self._stream_type = stream_type
        self._stream_suffix = stream_suffix
        self._clock = clock
        self._resolve_interval = float(resolve_interval)
        self._last_resolve = float("-inf")
        self._inlets: dict[str, tuple[str, Any]] = {}

    @staticmethod
    def _stream_value(stream: Any, field: str) -> str | None:
        value = getattr(stream, field, None)
        if value is None:
            return None
        resolved = value() if callable(value) else value
        return None if resolved is None else str(resolved)

    def _ensure_inlets(self) -> None:
        now = float(self._clock())
        if now - self._last_resolve < self._resolve_interval:
            return
        self._last_resolve = now
        for stream in self._resolve_byprop("type", self._stream_type, timeout=0.05):
            source_id = self._stream_value(stream, "source_id") or str(id(stream))
            stream_key = self._stream_value(stream, "uid") or source_id
            if stream_key not in self._inlets:
                self._inlets[stream_key] = (
                    source_id,
                    self._stream_inlet(stream, max_buflen=1),
                )

    @property
    def connected(self) -> bool:
        self._ensure_inlets()
        return bool(self._inlets)

    def read_latest(self, endpoint_id: str | None) -> str | None:
        self._ensure_inlets()
        expected_source_id = None if not endpoint_id else f"bci-{endpoint_id}-{self._stream_suffix}"
        selected: str | None = None
        for stream_key, (source_id, inlet) in tuple(self._inlets.items()):
            latest: list[str] | None = None
            try:
                while True:
                    sample, _ = inlet.pull_sample(timeout=0.0)
                    if not sample:
                        break
                    latest = sample
            except Exception:
                del self._inlets[stream_key]
                continue
            if source_id == expected_source_id and latest:
                selected = latest[0]
        return selected
