"""Small LSL JSON receiver used by simulation tasks."""

from __future__ import annotations

import json
from time import monotonic
from typing import Any


class LSLSignalSource:
    """Receive the latest JSON sample from an LSL control stream."""

    def __init__(self, stream_type: str = "BCIControlSignal", *, task: str | None = None) -> None:
        try:
            from pylsl import StreamInlet, resolve_byprop
        except ImportError as exc:
            raise RuntimeError("LSL input requires `uv sync --extra lsl`") from exc
        self._stream_inlet = StreamInlet
        self._resolve_byprop = resolve_byprop
        self._stream_type = stream_type
        self._task = task
        self._inlets: dict[str, Any] = {}
        self._last_sequence_by_stream: dict[str, int] = {}
        self._last_resolve = 0.0

    def _ensure_inlet(self) -> None:
        if monotonic() - self._last_resolve < 0.5:
            return
        self._last_resolve = monotonic()
        streams = self._resolve_byprop("type", self._stream_type, timeout=0.05)
        for stream in streams:
            stream_id = stream.source_id()
            if stream_id not in self._inlets:
                self._inlets[stream_id] = self._stream_inlet(stream, max_buflen=1)

    @property
    def connected(self) -> bool:
        self._ensure_inlet()
        return bool(self._inlets)

    def read_latest(self) -> dict[str, Any] | list[dict[str, Any]] | None:
        self._ensure_inlet()
        if not self._inlets:
            return None
        payloads: list[dict[str, Any]] = []
        for stream_id, inlet in tuple(self._inlets.items()):
            try:
                sample, _ = inlet.pull_sample(timeout=0.0)
            except Exception:
                del self._inlets[stream_id]
                getattr(self, "_last_sequence_by_stream", {}).pop(stream_id, None)
                continue
            if not sample:
                continue
            try:
                payload = json.loads(sample[0])
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            if self._task is None or payload.get("task") == self._task:
                sequence = payload.get("sequence")
                emergency_land = payload.get("signal") == "land" and payload.get("phase") != "stop"
                if not emergency_land and sequence is not None:
                    if isinstance(sequence, bool) or not isinstance(sequence, int):
                        continue
                    last_sequences = getattr(self, "_last_sequence_by_stream", {})
                    if sequence <= last_sequences.get(stream_id, -1):
                        continue
                    last_sequences[stream_id] = sequence
                    self._last_sequence_by_stream = last_sequences
                # Source identity is part of the receiver-side safety boundary.
                # Consumers must expire each producer independently before
                # combining their active motion snapshots.
                payload["_lsl_source_id"] = stream_id
                payloads.append(payload)
        if len(payloads) == 1:
            return payloads[0]
        return payloads or None

    def discard_available(self) -> int:
        """Drop queued samples after an execution-endpoint confirmation completes."""
        self._ensure_inlet()
        discarded = 0
        for stream_id, inlet in tuple(self._inlets.items()):
            try:
                while True:
                    sample, _ = inlet.pull_sample(timeout=0.0)
                    if not sample:
                        break
                    discarded += 1
            except Exception:
                del self._inlets[stream_id]
                self._last_sequence_by_stream.pop(stream_id, None)
        return discarded

    def close(self) -> None:
        self._inlets.clear()
        getattr(self, "_last_sequence_by_stream", {}).clear()


class MultiLSLSignalSource:
    """Aggregate control payloads from multiple LSL stream types."""

    def __init__(self, stream_types: tuple[str, ...], *, task: str | None = None) -> None:
        unique_types = tuple(dict.fromkeys(stream_types))
        if not unique_types:
            raise ValueError("stream_types cannot be empty")
        self._sources = tuple(
            LSLSignalSource(stream_type, task=task) for stream_type in unique_types
        )

    @property
    def connected(self) -> bool:
        return any(source.connected for source in self._sources)

    def read_latest(self) -> dict[str, Any] | list[dict[str, Any]] | None:
        payloads: list[dict[str, Any]] = []
        for source in self._sources:
            sample = source.read_latest()
            if sample is None:
                continue
            if isinstance(sample, list):
                payloads.extend(sample)
            else:
                payloads.append(sample)
        if len(payloads) == 1:
            return payloads[0]
        return payloads or None

    def discard_available(self) -> int:
        return sum(source.discard_available() for source in self._sources)

    def close(self) -> None:
        for source in self._sources:
            source.close()
