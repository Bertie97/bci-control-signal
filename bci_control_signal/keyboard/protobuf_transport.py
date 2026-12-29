"""Publish keyboard snapshots as framed data_message messages."""

import json
import select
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
        "fence_revision", "manual_rates", "hand") if key in fields}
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
        self.feedback = None
        self.feedback_protocol = 'arm-telemetry/1'
        self.buffer = bytearray()

    def poll_feedback(self):
        sock = self.sock
        if not self.feedback or sock is None:
            return
        try:
            for _ in range(8):
                if not sock.pending() and not select.select([sock], [], [], 0)[0]:
                    break
                chunk = sock.recv(65536)
                if not chunk:
                    raise ConnectionError('机械臂 TLS 已断开')
                self.buffer.extend(chunk)
                while len(self.buffer) >= 4:
                    size, = struct.unpack_from('!I', self.buffer)
                    if not 0 < size <= 4 << 20:
                        raise ConnectionError('无效 TLS 回流帧')
                    if len(self.buffer) < size + 4:
                        break
                    raw = bytes(self.buffer[4:4+size])
                    del self.buffer[:4+size]
                    self.feedback(raw)
        except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
            pass
        except OSError:
            self.close()
            raise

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
                    if self.feedback:
                        self.gate.context.set_alpn_protocols([self.feedback_protocol])
                    self.sock = self.gate.connect(timeout=3.0, nodelay=True)
                    if self.feedback and self.sock.selected_alpn_protocol() != self.feedback_protocol:
                        raise ConnectionError(f'外设回流协议不匹配: {self.feedback_protocol}')
                else:
                    self.sock = socket.create_connection((self.host, self.port), timeout=0.25)
                    self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    if self.context:
                        self.sock = self.context.wrap_socket(self.sock, server_hostname=self.host)
            self.sock.sendall(struct.pack("!I", len(frame)) + frame)
            if self.feedback:
                self.sock.setblocking(False)
        except OSError:
            self.close()
            raise

    def close(self):
        self.buffer.clear()
        if self.sock is not None:
            self.sock.close()
            self.sock = None
            if self.feedback:
                self.feedback(None)
