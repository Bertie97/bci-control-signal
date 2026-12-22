"""Host a five-way manual input as a gForce-compatible SMbridge upstream."""
import os
import socketserver
import ssl
import struct
import threading
import time
import uuid
import queue
import json
import select
from pathlib import Path
from .mtls import connection_detail, load_identity

from .sm_bridge.classification import pack_vector
from .terminal_bindings import client_authorization_pb2 as auth, data_message_pb2 as dm, node_pb2 as node

LABELS = ('idle', 'w', 'a', 's', 'd', 'r')
KEYBOARD_ALPN = 'sm-keyboard/1'


def add_host_options(parser):
    parser.add_argument('--listen-host', default='0.0.0.0')
    parser.add_argument('--listen-port', type=int, default=15215)
    parser.add_argument('--host-certs', type=Path, help='Directory with rootCA.crt, terminal.crt and terminal.key')


class ManualSource:
    def __init__(self, host, port, directory, source, *, labels=LABELS, keyboard=False, feedback=None, regression=False):
        self.labels = tuple(labels)
        self.regression = regression
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        directory = Path(directory)
        load_identity(ctx, directory / 'rootCA.crt', directory / 'terminal.crt', directory / 'terminal.key',
                      os.getenv('MANUAL_TLS_KEY_PASSWORD', ''), '服务端')
        ctx.verify_mode = ssl.CERT_REQUIRED
        if keyboard:
            ctx.set_alpn_protocols([KEYBOARD_ALPN])
        self._frames = None
        self._sample = ('idle', 0.)
        self._click_edge = 0.
        self._field_state = None
        self.manual_rates = (0.,0.,0.)
        self.gripper_align = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._clients = set()
        self._tls_error = ''
        self.feedback_source_id = source
        self.feedback_prefix = 'tls-'+uuid.uuid4().hex+'-'
        metadata = dict(action_names=self.labels, classes=self.labels, name=source, source_id=source,
                        type='BCIRegressionResult' if regression else 'BCIClassificationResult', nominal_srate=20)
        owner = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.settimeout(2)
                try:
                    with ctx.wrap_socket(self.request, server_side=True) as peer:
                        if keyboard:
                            if peer.selected_alpn_protocol() != KEYBOARD_ALPN:
                                with owner._lock:
                                    owner._tls_error = f'{self.client_address[0]} 未协商 {KEYBOARD_ALPN}，请在 SMbridge 选择完整键盘指令转发'
                                return
                            frames = queue.Queue(32)
                            with owner._lock:
                                if owner._frames is not None:
                                    return
                                owner._frames = frames
                                owner._clients.add(self)
                                owner._tls_error = ''
                            try:
                                buffer = bytearray()
                                while not owner._stop.is_set():
                                    if peer.pending() or select.select([peer], [], [], 0)[0]:
                                        chunk = peer.recv(65536)
                                        if not chunk:
                                            break
                                        buffer.extend(chunk)
                                        while len(buffer) >= 4:
                                            size, = struct.unpack_from('!I',buffer)
                                            if not 0 < size <= 4*1024*1024:
                                                raise ValueError('invalid keyboard feedback frame')
                                            if len(buffer) < size+4:
                                                break
                                            raw = bytes(buffer[4:4+size]).decode()
                                            del buffer[:4+size]
                                            if feedback:
                                                feedback(raw)
                                    try:
                                        stamp, frame = frames.get(timeout=.01)
                                    except queue.Empty:
                                        continue
                                    if time.monotonic() - stamp > .25:
                                        break
                                    peer.sendall(frame)
                            finally:
                                with owner._lock:
                                    if feedback:
                                        feedback(None)
                                    owner._frames = None
                            return
                        def send(data):
                            peer.sendall(struct.pack('<I', len(data)) + data)

                        reply = dm.DataMessage(send_from=node.NODE_DATAHUB, send_to=[node.NODE_ROBOTARM],
                                               type=dm.MSG_CLIENT_AUTHORIZATION, timestamp=time.time_ns() // 1000)
                        reply.client_authorization.type = auth.CLIENT_AUTHORIZATION_STATUS
                        reply.client_authorization.key.role = node.NODE_ROBOTARM
                        reply.client_authorization.status = auth.CLIENT_AUTHORIZATION_STATUS_ALLOWED
                        send(reply.SerializeToString())
                        with owner._lock:
                            owner._clients.add(self)
                            owner._tls_error = ''
                        session, seq = uuid.uuid4().bytes, 0
                        seen_click = time.monotonic()
                        buffer = bytearray()
                        outlet = None
                        next_input = time.monotonic()
                        while not owner._stop.is_set():
                            # Drain feedback between input deadlines, not one TLS record per sample.
                            remaining = next_input - time.monotonic()
                            if remaining > 0 and (peer.pending() or select.select([peer], [], [], remaining)[0]):
                                chunk = peer.recv(65536)
                                if not chunk:
                                    break
                                buffer.extend(chunk)
                                while len(buffer) >= 4:
                                    size, = struct.unpack_from('<I', buffer)
                                    if not 0 < size <= 4*1024*1024:
                                        raise ValueError('invalid upstream feedback frame')
                                    if len(buffer) < size+4:
                                        break
                                    from .sm_bridge.peripheral_v1_pb2 import Envelope, DEC_LIVE_STATUS
                                    packet = Envelope.FromString(bytes(buffer[4:4+size]))
                                    del buffer[:4+size]
                                    if packet.send_from != node.NODE_ROBOTARM or packet.decoder.type != DEC_LIVE_STATUS:
                                        continue
                                    raw = packet.decoder.classification.stream.extra.get('arm_feedback')
                                    if raw:
                                        data = json.loads(raw)
                                        data['control_source'] = owner.feedback_source_id
                                        if outlet is None:
                                            outlet = _telemetry_outlet(owner.feedback_prefix+session.hex())
                                        outlet.push_sample([json.dumps(data)])
                                continue
                            action, stamp = owner._sample
                            edge = owner._click_edge
                            if edge > seen_click:
                                seen_click = edge
                                if time.monotonic()-edge < .12 and action == 'idle':
                                    action,stamp = 'click',edge
                            if time.monotonic() - stamp > .2:
                                action = 'idle'
                            seq += 1
                            values = [float(label == action) for label in owner.labels]
                            fields = owner._field_state
                            if fields is not None:
                                current, updated, pulse, pressed = fields
                                now = time.monotonic()
                                if pressed > seen_click:
                                    seen_click = pressed
                                    if current is None and now - pressed < .12:
                                        current = pulse
                                if current is not None and now - updated < .2:
                                    values = current
                            align = owner.gripper_align
                            meta = dict(metadata, gripper_align=align[0]) if align and time.monotonic()-align[1] < .15 else metadata
                            send(pack_vector(values, meta, weights=fields is not None and not regression,
                                             is_value=(True,) * len(values) if regression else None,
                                             manual_rates=owner.manual_rates,
                                             continuous_values=values if fields is not None and not regression else (),
                                             session=session, sequence=seq, timestamp_us=time.time_ns() // 1000,
                                             destination=node.NODE_ROBOTARM))
                            next_input = time.monotonic() + .05
                except ssl.SSLError as exc:
                    with owner._lock:
                        owner._tls_error = connection_detail('客户端握手失败', *self.client_address, exc)
                except (OSError, ValueError):
                    return
                finally:
                    with owner._lock:
                        owner._clients.discard(self)

        self._server = socketserver.ThreadingTCPServer((host, port), Handler, bind_and_activate=False)
        # Rebind after server-initiated disconnects without sharing a live listener.
        self._server.allow_reuse_address = os.name == 'posix'
        self._server.daemon_threads = True
        try:
            self._server.server_bind()
            self._server.server_activate()
        except OSError as exc:
            self._server.server_close()
            raise OSError(f'发布端无法监听 {host}:{port}：检查端口占用、本机网卡地址和权限。{exc}') from exc
        except BaseException:
            self._server.server_close()
            raise
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, args=(.05,), daemon=True)
        self._thread.start()

    def update(self, action):
        action = action.lower()
        now = time.monotonic()
        if action == 'click' and self._sample[0] != 'click':
            self._click_edge = now
        self._sample = (action if action in self.labels else 'idle', now)

    def update_fields(self, fields):
        now = time.monotonic()
        if self.regression:
            self._field_state = tuple(fields.get(k, 0.) for k in self.labels), now, None, 0.
            return
        current = None if not fields or 'idle' in fields else tuple(fields.get(k, 0.) for k in self.labels)
        previous, _, pulse, pressed = self._field_state or (None, 0., None, 0.)
        if current is not None and previous is None:
            pulse, pressed = current, now
        self._field_state = current, now, pulse, pressed

    def push_frame(self, frame):
        with self._lock:
            if self._frames is None:
                raise ConnectionError('等待 SMbridge 键盘转发连接')
            try:
                self._frames.put_nowait((time.monotonic(), frame))
            except queue.Full:
                self._stop.set()
                raise ConnectionError('键盘转发拥塞，请停止并重新发布')

    @property
    def connected(self):
        with self._lock:
            return bool(self._clients)

    @property
    def tls_error(self):
        with self._lock:
            return self._tls_error

    def close(self):
        self._stop.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


def _telemetry_outlet(uid):
    from pylsl import StreamInfo, StreamOutlet
    return StreamOutlet(StreamInfo('BCI Arm Control Telemetry','BCIArmTelemetry',1,0,'string',uid))


class KeyboardPublisher:
    source = None

    def push_sample(self, sample):
        from .keyboard.protobuf_transport import payload_to_message
        if self.source is None:
            raise ConnectionError('请在 TLS 面板中发布键盘控制')
        if self.source.regression:
            return  # Raw key state is sampled separately; never tunnel executor commands here.
        data = payload_to_message(json.loads(sample[0])).SerializeToString()
        if len(data) > 1 << 20:
            raise ValueError('control frame exceeds 1 MiB')
        self.source.push_frame(struct.pack('!I', len(data)) + data)

    def close(self):
        if self.source is not None:
            self.source.close()
            self.source = None
