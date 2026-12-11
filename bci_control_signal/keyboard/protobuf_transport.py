"""Publish keyboard snapshots as framed data_message messages."""

import json
import socket
import ssl
import struct
import time

from google.protobuf.json_format import ParseDict

from ..mtls import PeripheralMTLSConfig, PeripheralMTLSGate
from .data_message_pb2 import data_message


def payload_to_message(payload):
    fields = dict(payload)
    stamp = fields.pop("timestamp", None)
    millis = time.time_ns() // 1_000_000 if stamp is None else int(stamp * 1000)
    signal = fields.pop("signal")
    drone = fields["task"] in ("quadrotor_hover", "quadrotor_uwb")
    message = data_message(timestamp=millis, send_to="NODE_DRONE" if drone else "NODE_ROBOT_ARM",
                           type="decoder")
    if drone:
        branch = "drone_session" if signal == "control_session" else "drone_command"
        fields.pop("_lsl_source_id", None)
        if "authorization" in fields:
            fields["authorization_json"] = json.dumps(fields.pop("authorization"), allow_nan=False)
    elif signal.startswith("gripper_"):
        branch = "gripper"
    elif signal in ("control_session", "atomic", "joint_hidden_jog", "ik_recovery", "fence_return"):
        branch = signal
    else:
        branch = "motion"

    common = {key: fields.pop(key) for key in (
        "task", "phase", "source_id", "sequence", "active", "action", "speed_percent",
        "fence_revision") if key in fields}
    if branch in ("gripper", "motion", "drone_command"):
        fields["signal"] = signal
    if "fence_scene" in fields:
        fields["fence_scene_json"] = json.dumps(fields.pop("fence_scene"), allow_nan=False)
    ParseDict(dict(common, type=branch, **{branch: fields}), message.decoder)
    return message


class ProtobufPublisher:
    def __init__(self, host, port, *, tls=False, ca_file=None, mtls_config: PeripheralMTLSConfig | None = None,
                 mtls_gate: PeripheralMTLSGate | None = None):
        self.host, self.port = host, port
        self.gate = mtls_gate or (PeripheralMTLSGate(mtls_config) if mtls_config is not None else None)
        if self.gate is not None:
            self.host, self.port = self.gate.config.host, self.gate.config.port
            self.context = None
        else:
            self.context = ssl.create_default_context(cafile=ca_file) if tls else None
        self.sock = None

    def configure_mtls(self, config: PeripheralMTLSConfig):
        self.close()
        self.gate = PeripheralMTLSGate(config)
        self.host, self.port = config.host, config.port
        self.context = None

    def push_sample(self, sample):
        frame = payload_to_message(json.loads(sample[0])).SerializeToString()
        if len(frame) > 1 << 20:
            raise ValueError("control frame exceeds 1 MiB")
        try:
            if self.sock is None:
                if self.gate is not None:
                    self.sock = self.gate.connect(timeout=3.0, nodelay=True)
                else:
                    self.sock = socket.create_connection((self.host, self.port), timeout=0.25)
                    self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    if self.context:
                        self.sock = self.context.wrap_socket(self.sock, server_hostname=self.host)
            self.sock.sendall(struct.pack("!I", len(frame)) + frame)
        except OSError:
            self.close()
            raise

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None
