"""Authenticate the arm and present the locally held SM client identity."""
from collections.abc import Mapping
import math
import struct
import time

from ..mtls import PeripheralMTLSConfig, PeripheralMTLSGate, read_certificate
from ..terminal_bindings import node_pb2 as node
from . import peripheral_v1_pb2 as wire

ARM_ACTION_NAMES = ('IDLE', 'W', 'A', 'S', 'D', 'R')

__all__ = ['ARM_ACTION_NAMES', 'ArmChannel', 'read_certificate']


class ArmChannel:
    def __init__(self, args):
        gate = PeripheralMTLSGate(
            PeripheralMTLSConfig(
                host=args.arm_host,
                port=args.arm_port,
                ca_path=args.arm_ca,
                cert_path=args.arm_cert,
                key_path=args.arm_key,
                password=args.arm_password or '',
            )
        )
        self.sock = gate.connect(timeout=3.0)
        try:
            session = bytearray()
            while len(session) < 16:
                part = self.sock.recv(16 - len(session))
                if not part:
                    raise ConnectionError('Pairing rejected')
                session.extend(part)
            self.session = bytes(session)
            self.seq = 0
        except BaseException:
            self.sock.close()
            raise

    def send(self, command):
        if isinstance(command, Mapping):
            raw = []
            for name in ARM_ACTION_NAMES:
                val = float(command.get(name, command.get(name.lower(), 0.0)))
                if not math.isfinite(val) or val < 0.0:
                    raise ValueError(f'invalid action probability for {name}: {val!r}')
                raw.append(val)
            total = sum(raw)
            probs = [v / total for v in raw] if total > 0.0 else [1.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        else:
            key = str(command).upper()
            if key not in ARM_ACTION_NAMES:
                raise ValueError(f'unsupported arm action: {command!r}')
            probs = [1.0 if name == key else 0.0 for name in ARM_ACTION_NAMES]
        msg = wire.Envelope(timestamp=time.time_ns() // 1000, send_from=node.NODE_DECODER, send_to=[node.NODE_ROBOTARM], type=6)
        msg.decoder.type = wire.DEC_CONTROL_CLASSIFICATION
        self.seq += 1
        sample = msg.decoder.classification
        sample.stream_session = self.session
        sample.sequence = self.seq
        sample.scale = wire.Classification.PROBABILITY
        sample.action_names.extend(ARM_ACTION_NAMES)
        for label, value in zip(ARM_ACTION_NAMES, probs, strict=True):
            sample.scores.add(label=label, value=value)
        data = msg.SerializeToString()
        self.sock.sendall(struct.pack('<I', len(data)) + data)

    def close(self):
        try:
            self.send('IDLE')
        finally:
            self.sock.close()
