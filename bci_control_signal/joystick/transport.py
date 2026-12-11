"""Control output transports for the joystick controller (Protobuf mTLS, Paired mTLS, and LSL)."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from ..keyboard.protobuf_transport import ProtobufPublisher
from ..keyboard.state import SignalEvent
from ..mtls import PeripheralMTLSConfig
from ..sm_bridge.paired_arm import ArmChannel

_FIVE_WAY_POSITION = {
    "W": ("tool_forward", "tool_control"),
    "A": ("j6_swing_left", "tool_control"),
    "S": ("tool_backward", "tool_control"),
    "D": ("j6_swing_right", "tool_control"),
}
_FIVE_WAY_ORIENTATION = {
    "W": ("tool_ascend", "tool_control"),
    "A": ("j7_sweep", "tool_control"),
    "S": ("tool_descend", "tool_control"),
    "D": ("flange_sweep", "tool_control"),
}


@dataclass(frozen=True)
class ArmTLSConfig:
    """Parameters for connecting the joystick controller to the arm over mTLS."""

    arm_host: str = "127.0.0.1"
    arm_port: int = 18765
    arm_ca: Path | None = None
    arm_cert: Path | None = None
    arm_key: Path | None = None
    arm_password: str = ""

    def is_complete(self) -> bool:
        return bool(
            self.arm_host.strip()
            and 1 <= int(self.arm_port) <= 65535
            and self.arm_ca
            and self.arm_cert
            and self.arm_key
        )


class ArmProtobufMTLSTransport:
    """Publish 5-way dual-mode arm snapshots over Protobuf mTLS (--communication tls)."""

    def __init__(self, config: ArmTLSConfig, *, task: str = "arm_reach"):
        if not config.is_complete():
            raise ValueError("Arm mTLS configuration requires host, port, CA, client cert, and key")
        self.config = config
        self.task = task
        self.source_id = f"bci-{task}-joystick-{uuid.uuid4()}"
        self._sequence = 0
        self._orientation = False
        self._r_since: float | None = None
        self._last_signal = "idle"
        mtls_cfg = PeripheralMTLSConfig(
            host=config.arm_host.strip(),
            port=int(config.arm_port),
            ca_path=Path(config.arm_ca),
            cert_path=Path(config.arm_cert),
            key_path=Path(config.arm_key),
            password=config.arm_password or "",
        )
        self._publisher = ProtobufPublisher(mtls_cfg.host, mtls_cfg.port, mtls_config=mtls_cfg)

    @property
    def orientation_mode(self) -> bool:
        return self._orientation

    def _resolve_five_way(self, action: str, now: float) -> tuple[str, str]:
        if action == "R":
            if self._r_since is None:
                self._r_since = now
            if now - self._r_since >= 0.3:
                return "gripper_cycle", "tool_control"
            return "idle", "tool_control"

        if self._r_since is not None and 0.0 <= now - self._r_since < 0.3:
            self._orientation = not self._orientation
        self._r_since = None

        table = _FIVE_WAY_ORIENTATION if self._orientation else _FIVE_WAY_POSITION
        return table.get(action, ("idle", "tool_control"))

    def send_action(self, action: str, *, now: float | None = None) -> None:
        stamp = time.time() if now is None else float(now)
        signal, act_kind = self._resolve_five_way(action, stamp)
        if signal == "idle":
            if self._last_signal == "idle":
                return
            phase = "stop"
            active: list[str] = []
        else:
            phase = "start" if signal != self._last_signal else "update"
            active = [signal]

        self._last_signal = signal
        self._sequence += 1
        payload = {
            "task": self.task,
            "source_id": self.source_id,
            "sequence": self._sequence,
            "signal": signal,
            "action": act_kind,
            "phase": phase,
            "active": active,
            "timestamp": stamp,
        }
        self._publisher.push_sample([json.dumps(payload, ensure_ascii=False)])

    def close(self) -> None:
        try:
            if self._last_signal != "idle":
                self.send_action("IDLE")
        except OSError:
            pass
        finally:
            self._publisher.close()


class ArmMTLSTransport:
    """Thin wrapper over sm_bridge.paired_arm.ArmChannel (--communication paired)."""

    def __init__(self, config: ArmTLSConfig):
        if not config.is_complete():
            raise ValueError("Arm mTLS configuration requires host, port, CA, client cert, and key")
        self.config = config
        args = SimpleNamespace(
            arm_host=config.arm_host.strip(),
            arm_port=int(config.arm_port),
            arm_ca=Path(config.arm_ca),
            arm_cert=Path(config.arm_cert),
            arm_key=Path(config.arm_key),
            arm_password=config.arm_password or "",
        )
        self._channel = ArmChannel(args)

    def send_action(self, action: str) -> None:
        self._channel.send(action)

    def close(self) -> None:
        self._channel.close()


class TaskLSLTransport:
    """Publish task-configured SignalEvent frames over LSL, matching keyboard_lsl.py."""

    def __init__(self, task_config: dict):
        from pylsl import StreamInfo, StreamOutlet

        self.task = str(task_config.get("task", "arm_reach"))
        self.source_id = f"bci-{self.task}-joystick-{uuid.uuid4()}"
        self._sequence = 0
        info = StreamInfo(
            str(task_config.get("stream_name", "BCI Arm Control")),
            str(task_config.get("stream_type", "BCIControlSignal")),
            1,
            0,
            "string",
            self.source_id,
        )
        self._outlet = StreamOutlet(info)

    def send_event(self, event: SignalEvent, active: tuple[str, ...]) -> None:
        self._sequence += 1
        payload = {
            "task": self.task,
            "source_id": self.source_id,
            "sequence": self._sequence,
            "signal": event.signal,
            "action": event.action,
            "phase": event.phase,
            "value": event.value,
            "active": list(active),
            "timestamp": event.timestamp,
        }
        self._outlet.push_sample([json.dumps(payload, ensure_ascii=False)])

    def close(self) -> None:
        self._outlet = None
