"""LSL safety notices emitted by the real-drone bridge."""

from __future__ import annotations

import json
from typing import Any

from bci_control_signal.keyboard.endpoint_source import LSLEndpointSource


class LSLSafetyNoticeSource:
    def __init__(self, stream_type: str = "BCIControlSafety", **transport: Any) -> None:
        self._source = LSLEndpointSource(stream_type, "safety", **transport)

    def read_latest(self, endpoint_id: str | None = None) -> dict[str, Any] | None:
        sample = self._source.read_latest(endpoint_id)
        if sample is None:
            return None
        try:
            payload = json.loads(sample)
        except (TypeError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None
