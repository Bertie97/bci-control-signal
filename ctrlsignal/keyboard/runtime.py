"""LSL runtime identity and heartbeat protocol."""

from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from time import monotonic, time
from typing import Any

STREAM_NAME = "BCI Quadrotor Runtime"
STREAM_TYPE = "BCIControlRuntime"


@dataclass(frozen=True)
class RuntimeHeartbeat:
    runtime_id: str
    sequence: int
    battery: float | None
    position: tuple[float, float, float] | None
    flight_state: str | None
    visual_lock: bool = False
    timestamp: float = 0.0
    preflight: dict[str, Any] | None = None
    endpoint_id: str | None = None
    fence_mode: str | None = None


def new_runtime_id(prefix: str = "runtime") -> str:
    return f"{prefix}-{uuid.uuid4()}"


def encode_heartbeat(
    runtime_id: str,
    sequence: int,
    *,
    battery: float | None = None,
    position: tuple[float, float, float] | None = None,
    flight_state: str | None = None,
    visual_lock: bool = False,
    preflight: dict[str, Any] | None = None,
    endpoint_id: str | None = None,
    fence_mode: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "runtime_id": runtime_id,
        "seq": int(sequence),
        "timestamp": time(),
    }
    if battery is not None:
        payload["battery"] = float(battery)
    if position is not None:
        payload["position"] = [float(value) for value in position]
    if flight_state is not None:
        payload["flight_state"] = str(flight_state)
    payload["visual_lock"] = bool(visual_lock)
    if preflight is not None:
        payload["preflight"] = dict(preflight)
    if endpoint_id is not None:
        payload["endpoint_id"] = str(endpoint_id)
    if fence_mode is not None:
        payload["fence_mode"] = str(fence_mode)
    return json.dumps(payload, separators=(",", ":"))


def parse_heartbeat(payload: str) -> RuntimeHeartbeat | None:
    try:
        value = json.loads(payload)
        runtime_id = str(value["runtime_id"])
        sequence = int(value["seq"])
        raw_position = value.get("position")
        position = tuple(float(item) for item in raw_position) if raw_position is not None else None
        battery = None if value.get("battery") is None else float(value["battery"])
        flight_state = None if value.get("flight_state") is None else str(value["flight_state"])
        visual_lock = bool(value.get("visual_lock", False))
        timestamp = float(value.get("timestamp", 0.0))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if (
        not runtime_id
        or sequence < 0
        or not math.isfinite(timestamp)
        or (position is not None and len(position) != 3)
    ):
        return None
    preflight = value.get("preflight")
    if preflight is not None and not isinstance(preflight, dict):
        preflight = None
    endpoint_id = value.get("endpoint_id")
    if endpoint_id is None:
        endpoint_id = runtime_id.rsplit("-drone-", 1)[0] if "-drone-" in runtime_id else "quadrotor"
    fence_mode = value.get("fence_mode")
    if fence_mode not in {"location", "floor-pad", "none"}:
        fence_mode = None
    return RuntimeHeartbeat(
        runtime_id,
        sequence,
        battery,
        position,
        flight_state,
        visual_lock,
        timestamp,
        preflight,
        str(endpoint_id),
        fence_mode,
    )


class LSLRuntimeOutlet:
    def __init__(self, prefix: str, rate_hz: float = 10.0) -> None:
        from pylsl import StreamInfo, StreamOutlet

        self.runtime_id = new_runtime_id(prefix)
        self.endpoint_id = self.runtime_id
        self._sequence = 0
        info = StreamInfo(STREAM_NAME, STREAM_TYPE, 1, rate_hz, "string", self.runtime_id)
        self._outlet = StreamOutlet(info)

    def close(self) -> None:
        self._outlet = None

    def publish(
        self,
        *,
        battery: float | None = None,
        position: tuple[float, float, float] | None = None,
        flight_state: str | None = None,
        visual_lock: bool = False,
        preflight: dict[str, Any] | None = None,
    ) -> None:
        self._outlet.push_sample(
            [
                encode_heartbeat(
                    self.runtime_id,
                    self._sequence,
                    battery=battery,
                    position=position,
                    flight_state=flight_state,
                    visual_lock=visual_lock,
                    preflight=preflight,
                    endpoint_id=self.endpoint_id,
                )
            ]
        )
        self._sequence += 1


class LSLRuntimeSource:
    """Receive runtime heartbeats, reconnecting when an execution endpoint restarts."""

    def __init__(
        self,
        stream_type: str = STREAM_TYPE,
        *,
        resolve_byprop: Any | None = None,
        stream_inlet: Any | None = None,
        clock: Any = monotonic,
        resolve_interval: float = 0.5,
        stream_timeout: float = 0.75,
    ) -> None:
        if resolve_byprop is None or stream_inlet is None:
            from pylsl import StreamInlet
            from pylsl import resolve_byprop as pylsl_resolve_byprop

            resolve_byprop = resolve_byprop or pylsl_resolve_byprop
            stream_inlet = stream_inlet or StreamInlet
        self._stream_inlet = stream_inlet
        self._resolve_byprop = resolve_byprop
        self._stream_type = stream_type
        self._clock = clock
        self._resolve_interval = float(resolve_interval)
        self._stream_timeout = float(stream_timeout)
        self._last_resolve = float("-inf")
        self._inlets: dict[str, Any] = {}
        self._active_stream_id: str | None = None
        self._latest_by_stream: dict[str, RuntimeHeartbeat] = {}
        self._last_sample_at: dict[str, float] = {}

    @staticmethod
    def _stream_id(stream: Any) -> str:
        source_id = getattr(stream, "source_id", None)
        return str(source_id() if callable(source_id) else id(stream))

    def _ensure_inlets(self) -> None:
        now = float(self._clock())
        if now - self._last_resolve < self._resolve_interval:
            return
        self._last_resolve = now
        streams = self._resolve_byprop("type", self._stream_type, timeout=0.05)
        for stream in streams:
            stream_id = self._stream_id(stream)
            if stream_id not in self._inlets:
                self._inlets[stream_id] = self._stream_inlet(stream, max_buflen=1)

    @staticmethod
    def _endpoint_priority(heartbeat: RuntimeHeartbeat) -> int:
        identity = (heartbeat.endpoint_id or heartbeat.runtime_id).strip().lower()
        if identity.startswith("real-"):
            return 2
        if identity.startswith("sim-"):
            return 1
        return 0

    def live_heartbeats(self) -> tuple[RuntimeHeartbeat, ...]:
        now = float(self._clock())
        return tuple(
            heartbeat
            for stream_id, heartbeat in self._latest_by_stream.items()
            if now - self._last_sample_at.get(stream_id, float("-inf")) <= self._stream_timeout
        )

    def read_latest(self) -> RuntimeHeartbeat | None:
        self._ensure_inlets()
        now = float(self._clock())
        fresh: dict[str, RuntimeHeartbeat] = {}
        for stream_id, inlet in tuple(self._inlets.items()):
            raw_latest: list[str] | None = None
            try:
                while True:
                    sample, _ = inlet.pull_sample(timeout=0.0)
                    if not sample:
                        break
                    raw_latest = sample
            except Exception:
                del self._inlets[stream_id]
                self._latest_by_stream.pop(stream_id, None)
                self._last_sample_at.pop(stream_id, None)
                if self._active_stream_id == stream_id:
                    self._active_stream_id = None
                continue
            if raw_latest:
                heartbeat = parse_heartbeat(raw_latest[0])
                if heartbeat is not None:
                    fresh[stream_id] = heartbeat
                    self._latest_by_stream[stream_id] = heartbeat
                    self._last_sample_at[stream_id] = now

        candidates = [
            (stream_id, heartbeat)
            for stream_id, heartbeat in self._latest_by_stream.items()
            if now - self._last_sample_at.get(stream_id, float("-inf")) <= self._stream_timeout
        ]
        active_id = self._active_stream_id
        if active_id is not None and candidates:
            active = self._latest_by_stream.get(active_id)
            if active is not None:
                higher_priority = [
                    item
                    for item in candidates
                    if self._endpoint_priority(item[1]) > self._endpoint_priority(active)
                ]
                if higher_priority:
                    stream_id, heartbeat = max(
                        higher_priority,
                        key=lambda item: (
                            self._endpoint_priority(item[1]),
                            item[1].timestamp,
                            item[1].sequence,
                        ),
                    )
                    self._active_stream_id = stream_id
                    return heartbeat
        if active_id in fresh:
            return fresh[active_id]
        if active_id is not None:
            last_active = self._last_sample_at.get(active_id, float("-inf"))
            if now - last_active <= self._stream_timeout:
                return None
            self._active_stream_id = None

        if not candidates:
            return None
        stream_id, heartbeat = max(
            candidates,
            key=lambda item: (
                self._endpoint_priority(item[1]),
                item[1].timestamp,
                item[1].sequence,
            ),
        )
        self._active_stream_id = stream_id
        return heartbeat
