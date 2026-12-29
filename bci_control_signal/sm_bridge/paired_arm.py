"""Authenticate the arm and present the locally held SM client identity."""
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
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


def endpoint_configs(cfg):
    from ..mtls import default_local_pairing_dir, ensure_local_pairing
    from .tls_settings import downstream_ports
    base = default_local_pairing_dir()
    dirs = (base, base.with_name('smbridge-drone-mtls'), base.with_name('rm75-sim-mtls'))
    local = cfg.host in ('localhost', '127.0.0.1') and any(
        (Path(cfg.ca_path), Path(cfg.cert_path), Path(cfg.key_path)) ==
        (d/'ca.crt', d/'client.crt', d/'client.key') for d in dirs)
    for port in downstream_ports(cfg.port):
        paths = ensure_local_pairing(dirs[2 if port == 18775 else int(port in (18766, 18767))]) if local else {}
        yield replace(cfg, port=port, **{k: paths[k] for k in ('ca_path','cert_path','key_path') if paths})


def peer_options(args):
    cfg = PeripheralMTLSConfig(args.arm_host, args.arm_port, args.arm_ca, args.arm_cert, args.arm_key)
    return [SimpleNamespace(**(vars(args) | dict(arm_port=c.port, arm_ca=c.ca_path,
            arm_cert=c.cert_path, arm_key=c.key_path))) for c in endpoint_configs(cfg)]


class OutputGroup:
    """Independent authenticated sessions; one dispatch barrier per control tick."""
    def __init__(self, peers, factory):
        self.pool = ThreadPoolExecutor(max_workers=len(peers))
        self.channels = []
        self.endpoints = [f'{p.arm_host}:{p.arm_port}' for p in peers]
        self.request_id = None
        self.succeeded = set()
        futures = [self.pool.submit(factory, p) for p in peers]
        try:
            for p, f in zip(peers, futures):
                try:
                    self.channels.append(f.result())
                except Exception as exc:
                    raise PairingError(f'{p.arm_host}:{p.arm_port}: {exc}') from exc
            first = self.channels[0]
            self.fields, self.descriptions = first.fields, first.descriptions
            if any(c.descriptions != self.descriptions or c.fields != self.fields for c in self.channels):
                raise PairingError('多个下游的输出目录不一致，未开始发布')
            self.duplex = all(c.duplex for c in self.channels)
            self.glove_hands = set().union(*(getattr(c, 'glove_hands', set()) for c in self.channels))
            self.catalog_editor = None
        except BaseException:
            self.pool.shutdown(wait=True)
            for f in futures:
                if not f.exception():
                    f.result().sock.close()
            raise

    def send(self, command, **kwargs):
        stamp = time.time_ns() // 1000
        target = kwargs.get('hand', 'right')
        selected = [i for i,c in enumerate(self.channels) if kwargs.get('glove_commands') is not None
                    or (getattr(c, 'arm_hand', None) or 'right') == target]
        if not selected and (command != 'IDLE' or kwargs.get('request_id') or kwargs.get('gripper_align')):
            raise PairingError(f'没有 {target} 侧接收端')
        futures = [self.pool.submit(c.send, command, timestamp_us=stamp, **kwargs) if i in selected else
                   self.pool.submit(c.send, 'IDLE', timestamp_us=stamp, hand=getattr(c, 'arm_hand', None) or 'right')
                   for i,c in enumerate(self.channels)]
        wait(futures)
        batches = [f.result() for f in futures]
        request_id = kwargs.get('request_id')
        if (request_id, target) != self.request_id:
            self.request_id = (request_id, target)
            self.succeeded.clear()
        if not request_id:
            return batches[selected[0]] if selected else []

        # Ordinary telemetry is primary-only; an atomic success needs every peer.
        feedback = []
        success = None
        for i, batch in enumerate(batches):
            if i not in selected:
                continue
            for raw in batch or ():
                item = json.loads(raw)
                if item.get('event') != 'atomic_status' or item.get('request_id') != request_id:
                    if i == selected[0]:
                        feedback.append(raw)
                elif item['status'] == 'succeeded':
                    self.succeeded.add(i)
                    success = raw
                else:
                    self.succeeded.discard(i)
                    item['message'] = f"{self.endpoints[i]}: {item.get('message') or item['status']}"
                    feedback.append(json.dumps(item, ensure_ascii=False))
        if success and self.succeeded == set(selected):
            feedback.append(success)
        return feedback

    def close(self):
        try:
            futures = [self.pool.submit(c.close) for c in self.channels]
            for f in futures:
                f.result()
        finally:
            self.pool.shutdown(wait=True)


class SetupCatalog:
    """Use the paired arm port before publishing; never keep a control lease open."""
    def __init__(self, options):
        from types import SimpleNamespace
        self.args = SimpleNamespace(**(vars(options) | dict(discover_fields=True,
                                    arm_password=getattr(options, 'arm_password', ''))))

    def request(self, op, **kwargs):
        import uuid
        rid = uuid.uuid4().hex
        raw = json.dumps(dict(op=op, id=rid, **kwargs), ensure_ascii=False)
        if len(raw.encode()) > 12000:
            raise ValueError('动作修改超出控制帧容量')
        peers = peer_options(self.args)
        if len(peers) > 1 and op not in ('fields', 'get'):
            raise ValueError('编辑动作目录时请单独选择一个下游端口')
        channel = ArmChannel(peers[0], catalog_only=(op == 'fields'))
        try:
            if op == 'fields':
                return {'fields': {k:channel.descriptions.get(k, {}) for k in channel.fields}}
            if not channel.catalog_editor:
                raise ValueError('下游动作目录只读')
            batch = channel.send('IDLE', catalog_edit=raw)
            for item in batch:
                reply = json.loads(item)
                if reply.get('event') == 'catalog_status' and reply.get('id') == rid:
                    if 'error' in reply:
                        raise ValueError(reply['error'])
                    return reply
            raise PairingError('机械臂未返回动作库回执，请确认接收端支持动作库修改')
        finally:
            channel.sock.close()


class ArmChannel:
    def __init__(self, args, *, catalog_only=False):
        self.catalog_only = catalog_only
        self.sock, self.session = _connect(
            PeripheralMTLSConfig(
                host=args.arm_host,
                port=args.arm_port,
                ca_path=args.arm_ca,
                cert_path=args.arm_cert,
                key_path=args.arm_key,
                password=args.arm_password or '',
            ), 3.0, not catalog_only and getattr(args, 'require_manual_rates', False), getattr(args, 'discover_fields', False)
        )
        self.fence_revision = None
        self.fields = ()
        self.descriptions = {}
        self.glove_hands = set()
        self.arm_hand = None
        self.catalog_editor = None
        if getattr(args, 'discover_fields', False) or self.sock.selected_alpn_protocol() == 'sm-pair/6':
            try:
                size, = struct.unpack('!I', _exact(self.sock, 4))
                if not 0 < size <= 65536:
                    raise PairingError('Invalid downstream field catalog size')
                fields = json.loads(_exact(self.sock, size))
                if self.sock.selected_alpn_protocol() == 'sm-pair/6':
                    rev = fields.get('fence_revision') if isinstance(fields, dict) else None
                    if isinstance(rev,str) and len(rev)==64 and all(c in '0123456789abcdef' for c in rev):
                        self.fence_revision = rev
                    elif not catalog_only:
                        raise PairingError('机械臂未声明有效的本地围栏版本，无法发布')
                    fields = fields.get('fields') if isinstance(fields, dict) else None
                if self.sock.selected_alpn_protocol() in ('sm-pair/6','sm-pair/5','sm-pair/4'):
                    if not isinstance(fields, dict) or not all(isinstance(d,dict) and isinstance(d.get('preview'),str) for d in fields.values()):
                        raise PairingError('Invalid action descriptions')
                    self.descriptions = fields
                    capability = fields.get('IDLE', {}).get('catalog', {})
                    if not isinstance(capability, dict):
                        raise PairingError('Invalid catalog capabilities')
                    if 'arm_hand' in capability:
                        self.arm_hand = capability.pop('arm_hand')
                        if self.arm_hand not in ('left','right'):
                            raise PairingError('Invalid arm hand')
                    if 'glove_hand' in capability:
                        hand = capability.pop('glove_hand')  # Endpoint identity, not part of the shared action catalog.
                        if hand not in ('left', 'right'):
                            raise PairingError('Invalid glove hand')
                        self.glove_hands.add(hand)
                    if self.fence_revision:
                        self.catalog_editor = capability.get('catalog_editor')
                    for description in fields.values():
                        axes = description.get('axes', [])
                        if not isinstance(axes, list) or not all(isinstance(k,str) for k in axes):
                            raise PairingError('Invalid catalog axes')
                    fields = list(fields)
                if (not isinstance(fields, list) or not 2 <= len(fields) <= 256 or 'IDLE' not in fields
                        or any(not isinstance(f, str) or not 0 < len(f.strip()) <= 128 for f in fields)
                        or len(set(fields)) != len(fields)):
                    raise PairingError('Invalid downstream field catalog')
                self.fields = tuple(fields) if getattr(args, 'discover_fields', False) else ()
                if not catalog_only and getattr(args, 'require_motion_contract', False) and not self.fence_revision:
                    contract = self.descriptions.get('IDLE', {}).get('catalog', {}).get('motion_contract')
                    if contract == 'fenced-arm-v1':
                        raise PairingError('机械臂未声明有效的本地围栏版本，无法发布')
                    if contract != 'paired-classification-v1':
                        raise PairingError('下游未声明受支持的运动协议，无法发布')
            except BaseException:
                self.sock.close()
                raise
        self.seq = 0
        self.duplex = self.sock.selected_alpn_protocol() in ('sm-pair/5','sm-pair/6')
        self.last_rates = self.last_source = None

    def send(self, command, *, manual_rates=None, source_id=None, parameter=None, request_id=None, speed_percent=None, xyz=None, angular=None, catalog_edit=None, drone_xyz=None, gripper_align=None, timestamp_us=None, hand='right', glove_commands=None):
        if glove_commands is not None:
            if not self.glove_hands:
                raise PairingError('下游未声明手套侧别')
            hand, = self.glove_hands
            command = glove_commands[hand]
        if hand not in ('left', 'right'):
            raise ValueError('hand must be left or right')
        if not getattr(self, 'glove_hands', None):
            side = getattr(self, 'arm_hand', None) or 'right'
            if command == 'IDLE' and not (gripper_align or request_id):
                hand = side
            elif hand != side:
                raise PairingError(f'指令为 {hand}，接收端为 {side}；左臂须声明 arm_hand=left')
        if getattr(self, 'catalog_only', False):
            raise ValueError('只读目录连接不能发布指令')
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
        msg = wire.Envelope(timestamp=time.time_ns() // 1000 if timestamp_us is None else timestamp_us, send_from=node.NODE_DECODER, send_to=[node.NODE_ROBOTARM], type=6)
        msg.decoder.type = wire.DEC_CONTROL_CLASSIFICATION
        self.seq += 1
        sample = msg.decoder.classification
        sample.stream.extra['hand'] = hand
        if gripper_align:
            if command != 'IDLE' or not self.descriptions.get('IDLE',{}).get('gripper_align'):
                raise ValueError('机械臂接收端不支持调姿，请更新后重启')
            sample.stream.extra['gripper_align'] = gripper_align
        if catalog_edit is not None:
            sample.stream.extra['catalog_edit'] = catalog_edit
        if getattr(self, 'fence_revision', None):
            sample.stream.extra['fence_revision'] = self.fence_revision
        if xyz is not None:
            if angular is None or self.descriptions.get('gamepad_xyz', {}).get('angular_fields') != ['dtheta','dphi','dpsi']:
                raise PairingError('gamepad_xyz requires pitch/roll/yaw receiver and angular triple')
            sample.stream.extra['angular_order'] = 'dtheta,dphi,dpsi'
            if command != 'gamepad_xyz' or len(xyz) != 3 or not all(map(math.isfinite, xyz)) or math.hypot(*xyz) > 1.00001:
                raise ValueError('invalid gamepad translation')
            sample.continuous_values.extend(xyz)
        if drone_xyz is not None:
            if (command not in ('drone_xyz','yaw_left','yaw_right') or len(drone_xyz) != 3
                    or not all(map(math.isfinite, drone_xyz)) or math.hypot(*drone_xyz) > 1.00001):
                raise ValueError('invalid drone translation')
            sample.continuous_values.extend(drone_xyz)
        if angular is not None:
            if (xyz is None or len(angular) != 3 or not all(map(math.isfinite, angular))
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
            if not self.catalog_only:
                self.send('IDLE', manual_rates=self.last_rates, source_id=self.last_source,
                          hand=next(iter(self.glove_hands), 'right'))
        finally:
            self.sock.close()
