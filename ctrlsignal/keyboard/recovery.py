"""LSL event output for simulator fence-recovery ``go`` commands."""

from __future__ import annotations

import json
from time import time
from typing import Any


class LSLRecoveryOutlet:
    def __init__(self) -> None:
        from pylsl import StreamInfo, StreamOutlet

        info = StreamInfo(
            "BCI Quadrotor Recovery",
            "BCIControlRecovery",
            1,
            0,
            "string",
            "bci-quadrotor-recovery",
        )
        self._outlet = StreamOutlet(info)

    def publish(self, event: dict[str, Any]) -> None:
        payload = json.dumps({"timestamp": time(), **event}, separators=(",", ":"))
        self._outlet.push_sample([payload])
