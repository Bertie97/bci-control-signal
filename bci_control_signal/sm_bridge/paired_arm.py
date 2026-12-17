"""Authenticate the arm and present the locally held SM client identity."""
from collections.abc import Mapping
import math
import json
import struct
import time

from ..mtls import PeripheralMTLSConfig, PeripheralMTLSGate, read_certificate
from ..terminal_bindings import node_pb2 as node
from . import peripheral_v1_pb2 as wire

ARM_ACTION_NAMES = ('IDLE', 'W', 'A', 'S', 'D', 'R')

__all__ = ['ARM_ACTION_NAMES', 'ArmChannel', 'read_certificate']


class PairingError(ConnectionError):
    pass


def _exact(sock, size):
    data = bytearray()
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise PairingError('Downstream closed without a complete pairing reply')
        data.extend(part)
    return bytes(data)


def _connect(config, timeout, require_manual_rates=False, discover=False):
    gate = PeripheralMTLSGate(config)
    protocol = 'sm-pair/3' if discover else 'sm-pair/2' if require_manual_rates else 'sm-pair/1'
    offered = ['sm-pair/6','sm-pair/5', 'sm-pair/4', protocol] if discover else ['sm-pair/6', protocol]
    gate.context.set_alpn_protocols(offered)
    sock = gate.connect(timeout=timeout)
    try:
        if discover and sock.selected_alpn_protocol() not in offered:
            raise PairingError('下游不支持输出字段发现，请更新并重启机械臂接收端')
        if require_manual_rates and sock.selected_alpn_protocol() not in (protocol, 'sm-pair/6'):
            raise PairingError('Downstream does not support independent speeds; update the arm receiver')
        if sock.selected_alpn_protocol() in offered:
            status = _exact(sock, 1)
            if status == b'\x01':
                length, = struct.unpack('!H', _exact(sock, 2))
                if length > 4096:
                    raise PairingError('Invalid downstream rejection length')
                raise PairingError(_exact(sock, length).decode('utf-8', 'replace') or 'No reason provided')
            if status != b'\x00':
                raise PairingError('Unknown downstream pairing status')
        return sock, _exact(sock, 16)
    except BaseException:
        sock.close()
        raise


def probe_pairing(config, timeout):
    try:
        sock, _ = _connect(config, timeout)
        sock.close()
        return True, ''
    except ConnectionRefusedError as exc:
        return False, exc
    except Exception as exc:
        return False, str(exc)


class ArmChannel:
    def __init__(self, args):
        self.sock, self.session = _connect(
            PeripheralMTLSConfig(
                host=args.arm_host,
                port=args.arm_port,
                ca_path=args.arm_ca,
                cert_path=args.arm_cert,
                key_path=args.arm_key,
                password=args.arm_password or '',
            ), 3.0, getattr(args, 'require_manual_rates', False), getattr(args, 'discover_fields', False)
        )
        self.fence_revision = None
        self.fields = ()
        self.descriptions = {}
        if getattr(args, 'discover_fields', False) or self.sock.selected_alpn_protocol() == 'sm-pair/6':
            try:
                size, = struct.unpack('!I', _exact(self.sock, 4))
                if not 0 < size <= 65536:
                    raise PairingError('Invalid downstream field catalog size')
                fields = json.loads(_exact(self.sock, size))
                if self.sock.selected_alpn_protocol() == 'sm-pair/6':
                    rev = fields.get('fence_revision') if isinstance(fields, dict) else None
                    if not isinstance(rev,str) or len(rev)!=64 or any(c not in '0123456789abcdef' for c in rev):
                        raise PairingError('Invalid arm fence revision')
                    self.fence_revision, fields = rev, fields.get('fields')
                elif getattr(args,'require_fence_revision',False):
                    raise PairingError('下游未声明本地围栏版本，请更新机械臂接收端')
                if self.sock.selected_alpn_protocol() in ('sm-pair/6','sm-pair/5','sm-pair/4'):
                    if not isinstance(fields, dict) or not all(isinstance(d,dict) and isinstance(d.get('preview'),str) for d in fields.values()):
                        raise PairingError('Invalid action descriptions')
                    self.descriptions = fields
                    fields = list(fields)
                if (not isinstance(fields, list) or not 2 <= len(fields) <= 256 or 'IDLE' not in fields
                        or any(not isinstance(f, str) or not 0 < len(f.strip()) <= 128 for f in fields)
                        or len(set(fields)) != len(fields)):
                    raise PairingError('Invalid downstream field catalog')
                self.fields = tuple(fields) if getattr(args, 'discover_fields', False) else ()
            except BaseException:
                self.sock.close()
                raise
        self.seq = 0
        self.duplex = self.sock.selected_alpn_protocol() in ('sm-pair/5','sm-pair/6')
        self.last_rates = self.last_source = None

    def send(self, command, *, manual_rates=None, source_id=None, parameter=None, request_id=None, speed_percent=None, xyz=None, angular=None, catalog_edit=None):
        names = ARM_ACTION_NAMES
        requested = command if isinstance(command, Mapping) else [str(command)]
        dynamic = [key for key in requested if key.startswith('action:')]
        fields = getattr(self, 'fields', ())
        if fields:
            if not set(requested) <= set(fields):
                raise ValueError('Unadvertised downstream field')
            names = ('IDLE', *(key for key in requested if key != 'IDLE'))
            if len(names) == 1:
                names += (next(f for f in fields if f != 'IDLE'),)
        elif dynamic:
            if not set(dynamic) <= self.descriptions.keys():
                raise ValueError('unsupported arm action')
            names += tuple(dynamic)
        if isinstance(command, Mapping):
            raw = []
            for name in names:
                val = float(command.get(name, command.get(name.lower(), 0.0)))
                if not math.isfinite(val) or val < 0.0:
                    raise ValueError(f'invalid action probability for {name}: {val!r}')
                raw.append(val)
            total = sum(raw)
            probs = [v / total for v in raw] if total > 0.0 else [1.0] + [0.]*(len(names)-1)
        else:
            key = str(command) if dynamic or fields else str(command).upper()
            if key not in names:
                raise ValueError(f'unsupported arm action: {command!r}')
            probs = [1.0 if name == key else 0.0 for name in names]
        msg = wire.Envelope(timestamp=time.time_ns() // 1000, send_from=node.NODE_DECODER, send_to=[node.NODE_ROBOTARM], type=6)
        msg.decoder.type = wire.DEC_CONTROL_CLASSIFICATION
        self.seq += 1
        sample = msg.decoder.classification
        if catalog_edit is not None:
            sample.stream.extra['catalog_edit'] = catalog_edit
        if getattr(self, 'fence_revision', None):
            sample.stream.extra['fence_revision'] = self.fence_revision
        if xyz is not None:
            if command != 'gamepad_xyz' or len(xyz) != 3 or not all(map(math.isfinite, xyz)) or math.hypot(*xyz) > 1.00001:
                raise ValueError('invalid gamepad translation')
            sample.continuous_values.extend(xyz)
        if angular is not None:
            if (xyz is None or len(angular) != 2 or not all(map(math.isfinite, angular))
                    or math.hypot(*angular) > 1.00001):
                raise ValueError('invalid gamepad angular rates')
            sample.continuous_values.extend(angular)
        if speed_percent is not None:
            if not math.isfinite(speed_percent) or not 0 <= speed_percent <= 100 or manual_rates is not None:
                raise ValueError('Invalid control speed')
            sample.stream.extra['control_speed_percent'] = str(speed_percent)
        if request_id:
            sample.stream.extra['bridge_request_id'] = request_id
        if parameter is not None:
            if not math.isfinite(parameter) or not self.descriptions.get(command, {}).get('parameter'):
                raise ValueError('Undeclared or invalid action parameter')
            sample.stream.extra['action_parameter'] = str(parameter)
        sample.stream_session = self.session
        if manual_rates is not None:
            sample.manual_rates.extend(manual_rates)
            sample.stream.source_id = source_id or ''
            self.last_rates, self.last_source = tuple(manual_rates), source_id
        sample.sequence = self.seq
        sample.scale = wire.Classification.PROBABILITY
        sample.action_names.extend(names)
        for label, value in zip(names, probs, strict=True):
            sample.scores.add(label=label, value=value)
        data = msg.SerializeToString()
        self.sock.sendall(struct.pack('<I', len(data)) + data)
        if getattr(self, 'duplex', False):
            size, = struct.unpack('<I', _exact(self.sock,4))
            if not 0 < size <= 4*1024*1024:
                raise PairingError('Invalid feedback batch size')
            return json.loads(_exact(self.sock,size))

    def close(self):
        try:
            self.send('IDLE', manual_rates=self.last_rates, source_id=self.last_source)
        finally:
            self.sock.close()
