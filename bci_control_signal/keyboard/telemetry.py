"""LSL transport for RoboMaster TT-compatible telemetry packets."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from bci_control_signal.keyboard.endpoint_source import LSLEndpointSource
from bci_control_signal.keyboard.tello_state import (
    TelloState,
    encode_tello_state,
    parse_tello_state,
    state_from_simulation,
)

STREAM_NAME = "BCI Quadrotor TT State"
STREAM_TYPE = "RoboMasterTTState"


class TelloTelemetryEncoder:
    def __init__(self, rate_hz: float = 10.0, ground_height: float = 0.05) -> None:
        if rate_hz <= 0:
            raise ValueError("telemetry rate must be positive")
        self.interval = 1.0 / rate_hz
        self.ground_height = ground_height
        self._last_time: float | None = None
        self._last_velocity: tuple[float, float, float] | None = None
        self._motor_started_at: float | None = None

    def encode(
        self,
        observation: Mapping[str, object],
        info: Mapping[str, object],
        sim_time: float,
    ) -> str | None:
        if self._last_time is not None and sim_time - self._last_time < self.interval - 1e-9:
            return None
        velocity = tuple(float(value) for value in observation["linear_velocity"])
        if self._last_time is None or self._last_velocity is None:
            acceleration = (0.0, 0.0, 0.0)
        else:
            dt = max(1e-9, sim_time - self._last_time)
            acceleration = tuple(
                (current - previous) / dt
                for current, previous in zip(velocity, self._last_velocity, strict=True)
            )
        if info.get("flight_state") in {"taking_off", "airborne", "landing"}:
            if self._motor_started_at is None:
                self._motor_started_at = sim_time
            motor_time = sim_time - self._motor_started_at
        else:
            motor_time = 0.0
            self._motor_started_at = None
        self._last_time = sim_time
        self._last_velocity = velocity
        state = state_from_simulation(
            observation,
            motor_time=motor_time,
            acceleration_world=acceleration,
            ground_height=self.ground_height,
        )
        return encode_tello_state(state)


class LSLTelloTelemetryOutlet:
    def __init__(
        self,
        rate_hz: float = 10.0,
        ground_height: float = 0.05,
        *,
        endpoint_id: str = "quadrotor",
    ) -> None:
        try:
            from pylsl import StreamInfo, StreamOutlet
        except ImportError as exc:
            raise RuntimeError("LSL telemetry requires `uv sync --extra lsl`") from exc
        info = StreamInfo(
            STREAM_NAME,
            STREAM_TYPE,
            1,
            rate_hz,
            "string",
            f"bci-{endpoint_id}-tt-state",
        )
        self._outlet = StreamOutlet(info)
        self._encoder = TelloTelemetryEncoder(rate_hz, ground_height)

    def close(self) -> None:
        self._outlet = None

    def publish(
        self,
        observation: Mapping[str, object],
        info: Mapping[str, object],
        sim_time: float,
    ) -> bool:
        payload = self._encoder.encode(observation, info, sim_time)
        if payload is None:
            return False
        self._outlet.push_sample([payload])
        return True


class LSLTelloTelemetrySource:
    def __init__(self, stream_type: str = STREAM_TYPE, **transport: Any) -> None:
        self._source = LSLEndpointSource(stream_type, "tt-state", **transport)

    @property
    def connected(self) -> bool:
        return self._source.connected

    def read_latest(self, endpoint_id: str | None = None) -> TelloState | None:
        latest = self._source.read_latest(endpoint_id)
        return parse_tello_state(latest) if latest else None
