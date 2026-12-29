"""Authenticated Kit input -> existing SM -> independent QR-paired arm receiver."""
import argparse
import asyncio
from dataclasses import dataclass
import getpass
import json
import math
import ssl
import time
import threading
import struct
import uuid
from .control_profiles import validate_profile
from .tls_settings import DEFAULT_CLOCK_PORT
from contextlib import suppress
from pathlib import Path

from ..terminal_bindings import decoder_pb2 as dec, effector_pb2 as eff, node_pb2 as node
from ..terminal_bindings.terminal_client import session

GAMEPADLITE_SESSION = b"eff_gamepadlite\x00"
GAMEPADLITE_BUTTONS = ("up", "down", "left", "right", "a", "b")
GAMEPADLITE_ACTIONS = ("idle",) + GAMEPADLITE_BUTTONS


def _gamepad_timing(timestamp_us, now_us, window_s):
    delta_us = now_us - timestamp_us if timestamp_us else 0
    age = delta_us / 1e6
    lower, upper = window_s
    if not lower <= age <= upper:
        reason = '时间戳超前' if age < lower else '时间戳过期'
        raise ValueError(f'stale or future gamepad timestamp：{reason}；桥接检查时间={now_us} Unix µs，'
                         f'消息 timestamp={timestamp_us} Unix µs，本机减消息={delta_us/1000:+.3f} ms，'
                         f'允许范围=[{lower*1000:+.3f}, {upper*1000:+.3f}] ms')
    return (timestamp_us or now_us) / 1e6, age


def decode_gamepadlite_scores(edges: int, held: int) -> dict[str, float]:
    """Convert EFF_GAMEPADLITE bitmasks (up/down/left/right/a/b) to a normalized distribution."""
    mask = int(held or 0) | int(edges or 0)
    active = [name for i, name in enumerate(GAMEPADLITE_BUTTONS) if mask & (1 << i)]
    if not active:
        return {name: (1.0 if name == "idle" else 0.0) for name in GAMEPADLITE_ACTIONS}
    weight = 1.0 / len(active)
    return {name: (weight if name in active else 0.0) for name in GAMEPADLITE_ACTIONS}
from .bridge import ActionMapping, BridgeConfig, GraphStateMachine, ProbabilityGraph, ProbabilitySmoother, build_policy, direct_state, match_command, passthrough, state_scores, sync_outputs
from .evidence import FIVE_INPUTS
from .classification import decode_distribution
from .paired_arm import ArmChannel, OutputGroup, PairingError, peer_options
from .regression import ScalarFilter, split_fields
from .peripheral_v1_pb2 import DEC_CONTROL_CLASSIFICATION, DEC_CONTROL_REGRESSION, Envelope




@dataclass(frozen=True)
class UpstreamStreamInfo:
    """Metadata of an upstream TLS protobuf classification stream."""

    stream_session: bytes
    source_id: str
    name: str
    model_type: str
    model_version: str
    action_names: tuple[str, ...]
    nominal_srate: float = 0.0
    input_kind: str = 'probability'
    is_value: tuple[bool, ...] = ()

    @property
    def session_hex(self) -> str:
        return self.stream_session.hex()

    def display_label(self) -> str:
        title = self.source_id or self.name or self.session_hex[:8]
        parts = [title]
        if self.model_version:
            parts.append(f"v{self.model_version}")
        elif self.model_type:
            parts.append(self.model_type)
        parts.append(f"[{', '.join(self.action_names)}]")
        return " · ".join(parts)


async def _connect_tls(host, port, ctx, name, timeout, stage):
    from ..mtls import connection_detail
    try:
        return await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ctx, server_hostname=name), timeout)
    except OSError as exc:
        raise ConnectionError(connection_detail(stage, host, port, exc, name)) from exc


async def _open_input(args, password, timeout=5.):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if getattr(args, 'keyboard_relay', False):
        from ..manual_source import KEYBOARD_ALPN
        ctx.set_alpn_protocols([KEYBOARD_ALPN])
    ctx.hostname_checks_common_name = False
    from ..mtls import load_identity, resolve_upstream_identity_files

    ca_path, cert_path, key_path = resolve_upstream_identity_files(args.certs)
    load_identity(ctx, ca_path, cert_path, key_path, password, '上游客户端')

    host, port, server_name = args.host, args.port, args.server_name
    if not host:
        from ..mtls import resolve_upstream_tls_host

        found = await asyncio.to_thread(
            resolve_upstream_tls_host, args.certs, port=port or 15215, role="robotarm"
        )
        if found is None:
            raise ConnectionError(
                "未自动扫描到上游 TLS 主机，请确认上游服务已启动，或在“上游高级配置”中手动指定主机"
            )
        host, port, server_name = found.host, found.port, (found.server_name or found.host)
    server_name = server_name or host

    return await _connect_tls(host, port, ctx, server_name, timeout, '连接上游')


def _decode_input(message):
        if message.decoder.type == dec.DEC_EFFECTOR_STATUS and message.decoder.HasField("effector_status"):
            st = message.decoder.effector_status
            if st.type != eff.EFF_GAMEPADLITE:
                return
            sid = st.basis.session if len(st.basis.session) == 16 else GAMEPADLITE_SESSION
            names = GAMEPADLITE_ACTIONS
            return UpstreamStreamInfo(
                    stream_session=sid,
                    source_id="EFF_GAMEPADLITE",
                    name="Neuralinsight GamepadLite",
                    model_type="EFF_GAMEPADLITE",
                    model_version="",
                    action_names=names,
                    nominal_srate=0.0,
                ), decode_gamepadlite_scores(st.gamepadlite, st.gamepad_down)
        if message.decoder.type not in (DEC_CONTROL_CLASSIFICATION, DEC_CONTROL_REGRESSION):
            return
        data = message.SerializeToString()
        try:
            sid, _seq, _values = decode_distribution(data, node.NODE_ROBOTARM, allow_regression=True)
        except ValueError:
            return
        cls = Envelope.FromString(data).decoder.classification
        info = cls.stream
        names = tuple(cls.action_names)
        return UpstreamStreamInfo(
                stream_session=sid,
                source_id=info.source_id,
                name=info.name,
                model_type=info.model_type,
                model_version=info.model_version,
                action_names=names,
                nominal_srate=float(info.nominal_srate or 0.0),
                input_kind='mixed' if cls.is_value else 'value' if cls.continuous_values else 'probability',
                is_value=tuple(cls.is_value),
            ), _values


async def _read_input(args, password, publish, status):
    reader, writer = await _open_input(args, password)
    status('waiting for authorization')
    def sample(message):
        decoded = _decode_input(message)
        if decoded: publish(*decoded)
    try:
        await session(reader, writer, node.NODE_ROBOTARM, 'SM Bridge', getattr(args, 'clock_port', DEFAULT_CLOCK_PORT),
                      bool(getattr(args, 'bench_lease', True)), sample, status)
    finally:
        writer.close()
        with suppress(OSError, asyncio.TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), 1)


class UpstreamTLSMonitor:
    """One input session; GUI polling and source selection never open a socket."""
    def __init__(self, args, password=''):
        self._lock = threading.Lock()
        self._samples = {}
        self._status = 'connecting'
        self._stop = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._run(args, password)), daemon=True)
        self._thread.start()

    def _set_status(self, value):
        with self._lock:
            if '校时' in value:
                self.clock_status = value
            else:
                self._status = value

    def _publish(self, stream, values):
        with self._lock:
            self._samples[stream.stream_session, stream.source_id] = stream, time.monotonic(), values

    async def _run(self, args, password):
        task = asyncio.create_task(_read_input(args, password, self._publish, self._set_status))
        status = 'disconnected'
        try:
            while not self._stop.is_set() and not task.done():
                await asyncio.wait([task], timeout=.1)
            if task.done(): await task
        except Exception as exc:
            status = f'disconnected: {exc}'
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            with self._lock:
                self._samples.clear()
                self._status = status

    def snapshot(self, selected=None, stale_after_s=0.5):
        with self._lock:
            sample = selected and self._samples.get((selected.stream_session, selected.source_id))
            values = sample[2] if sample and sample[0] == selected and time.monotonic()-sample[1] <= stale_after_s else {}
            return self._status, [s[0] for s in self._samples.values()], dict(values)

    def close(self):
        self._stop.set()
        self._thread.join()


async def discover_upstream_streams(args, password='', *, timeout_s=2.0):
    found_streams = {}
    def publish(stream, values):
        found_streams[stream.stream_session, stream.source_id] = stream

    task = asyncio.create_task(
        _read_input(args, password, publish, lambda _: None)
    )
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=timeout_s)
    except asyncio.TimeoutError:
        pass
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    return list(found_streams.values())


def discover_upstream_streams_sync(
    args,
    password: str = "",
    *,
    timeout_s: float = 2.0,
) -> list[UpstreamStreamInfo]:
    return asyncio.run(discover_upstream_streams(args, password, timeout_s=timeout_s))


def default_tls_config():
    return BridgeConfig(task='arm_five',output_stream_type='Classification',output_stream_name='Paired arm',
        output_protocol_path='classification-v1')


RATE_LIMITS = (100., .5, 20000.)
DEFAULT_REQUEST_RATES = tuple(.8 * limit for limit in RATE_LIMITS)


def upstream_rates(values):
    if len(values) != 3 or not all(math.isfinite(v) and v >= 0 for v in values):
        return None
    return tuple(min(v, cap) for v,cap in zip(values,RATE_LIMITS))


def control_rates(key, description, setting, scalar_values):
    field = description.get('executor_field', key)
    if not (field.startswith(('control:', 'action:')) or field.lower() in {'w','a','s','d','up','down','left','right'}):
        return None
    if description.get('manual_rates') is not True:
        raise PairingError('下游未声明分项调速支持，请更新并重启机械臂接收端')
    rates, source = setting
    magnitude = scalar_values.get(source, 0.) if source else 1.
    factor = abs(magnitude) if math.isfinite(magnitude) and abs(magnitude) <= 1 else 0.
    return tuple(rate * factor for rate in rates)


class LiveSources:
    """Source catalog and selection shared by the GUI and its running bridge."""
    def __init__(self):
        self._lock = threading.Lock()
        self._streams = {}
        self._selection = None
        self.fields = ()
        self.descriptions = {}
        self.catalog_replies = {}
        self.catalog_edit = None
        self.catalog_editor = None
        self.parameter_sample = (0., {})
        self._measured = None
        self.reinitialize = threading.Event()

    def observe_feedback(self, raw):
        from ..keyboard.arm_telemetry import decode_telemetry
        try:
            packet = json.loads(raw)
            if isinstance(packet,dict) and packet.get('event') == 'catalog_status':
                if len(self.catalog_replies) >= 8:
                    self.catalog_replies.clear()
                self.catalog_replies[packet['id']] = packet
                return
            if not isinstance(packet,dict) or packet.get('event') or packet.get('task') != 'arm_reach':
                return
            sample = decode_telemetry(raw,packet['control_source'],'arm_reach')
        except (TypeError,KeyError,ValueError):
            return
        with self._lock:
            if self._measured is None or sample['timestamp'] >= self._measured['timestamp']:
                self._measured = sample

    def current_state(self):
        with self._lock:
            if self._measured is None or not 0 <= time.time()-self._measured['timestamp'] <= .5:
                raise ValueError('未收到当前机械臂最近 500 ms 内的实测状态，请检查下游遥测')
            return self._measured.copy()

    def observe(self, stream):
        with self._lock:
            self._streams[stream.stream_session, stream.source_id] = stream

    def streams(self):
        with self._lock:
            return list(self._streams.values())

    def select(self, stream, mappings):
        with self._lock:
            self._selection = stream, list(mappings)

    def selection(self):
        with self._lock:
            return self._selection


class SplitSession(LiveSources):
    """The Qt listener and publisher share one IO loop, but own separate sockets."""
    def __init__(self):
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.writer = self.subscriber = None
        self.preview = (None, 0., {})

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    async def listen(self, args, password, status):
        reader, writer = await _open_input(args, password)
        self.writer = writer
        def receive(message):
            decoded = _decode_input(message)
            if decoded:
                stream, values = decoded
                self.observe(stream)
                selection = self.selection()
                if selection and selection[0] == stream:
                    self.preview = stream, time.monotonic(), values
                if self.subscriber is not None:
                    if self.subscriber.full():
                        self.subscriber.get_nowait()
                    self.subscriber.put_nowait(message)
        try:
            await session(reader, writer, node.NODE_ROBOTARM, 'SM Bridge', getattr(args, 'clock_port', DEFAULT_CLOCK_PORT),
                          getattr(args,'bench_lease',True), receive, status)
        finally:
            self.writer = None
            with self._lock:
                self._selection = None
                self._streams.clear()
            self.preview = (None, 0., {})
            writer.close()
            with suppress(OSError, asyncio.TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), 1)

    async def consume(self, sample):
        queue = self.subscriber = asyncio.Queue(maxsize=64)
        try:
            while True:
                sample(await queue.get())
        finally:
            self.subscriber = None

    def close(self):
        async def cancel():
            tasks = asyncio.all_tasks() - {asyncio.current_task()}
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.submit(cancel()).result()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join()
        self.loop.close()


async def bridge(args, password, *, stop=None, report=None, sent=None, config=None, status=None, sources=None, state_callback=None):
    if getattr(args, 'keyboard_relay', False):
        return await relay_keyboard(args, password, stop, status)
    cfg = config or (
        BridgeConfig.load(args.config)
        if getattr(args, "config", None)
        else default_tls_config()
    )
    cfg.validate()
    validate_profile(cfg)
    claw = cfg.policy_config.get('profile') == 'claw'
    gamepad = cfg.policy_config.get('profile') == 'gamepad_regression'
    glove = cfg.policy_config.get('profile') == 'gamepad_glove'
    if glove and args.mapping:
        raise ValueError('气动手套预设使用带手别的输出规则，不支持外部动作映射')
    drone_profile = cfg.policy_config.get('profile') in ('drone_classification', 'drone_regression')
    drone_regression = cfg.policy_config.get('profile') == 'drone_regression'
    completion = False
    action_fault = False
    pending_key = pending_id = None
    pending_since = 0.
    mapping=json.loads(Path(args.mapping).read_text(encoding='utf-8')) if args.mapping else {}
    if not isinstance(mapping,dict) or mapping.get('idle','IDLE')!='IDLE':
        raise ValueError('Invalid mapping; idle must not move')
    split = isinstance(sources, SplitSession)
    reader,writer=(None,None) if split else await _open_input(args, password, timeout=8)
    model=None; seq=0; scores={}; last=0.; policy=None; smoother=None; retired=set()
    target_session = getattr(args, "stream_session", None)
    target_source_id = getattr(args, "source_id", None)
    active_selection = None
    rows = {}
    catalog = {}
    field_names = {}
    input_values = {}
    scalar_values = {}
    scalar_filter = ScalarFilter()
    pad_present = None
    align_frame = None
    rates_request = None

    axis_rows = []

    def refresh_rows():
        from .bridge import regression_outputs
        axis_rows[:] = regression_outputs(cfg)
        if not args.mapping:
            sync_outputs(cfg, catalog,field_names)
            rows.clear()
            rows.update((o.signal, o) for o in cfg.outputs if not o.component and o.enabled and o.action in catalog)

    def sync_selection():
        nonlocal active_selection, model, seq, scores, last, policy, smoother, rates_request
        selection = sources.selection()
        if selection is not active_selection:
            if claw and model is not None:
                raise ValueError('抓娃娃输入源已切换，须重新启动并初始化')
            active_selection = selection
            rates_request = None
            if selection is None:
                model, seq, scores, last, policy, smoother = None, 0, {}, 0., None, None
                input_values.clear(); scalar_values.clear()
                return
            cfg.mappings = selection[1]
            if not selection[0].is_value:
                available = selection[0].action_names
                validate_profile(cfg, [m.signal for m in cfg.mappings if m.input_mode != 'disabled'
                                       and (m.input_value or m.signal) in available])
            cfg.policy_config['input_kind'] = selection[0].input_kind
            refresh_rows()
            input_values.clear()
            scalar_values.clear()
            if sources is not None:
                sources.parameter_sample = (0., {})
            model, seq, scores, last, policy, smoother = None, 0, {}, 0., None, None
            retired.clear()

    def sample(message):
        nonlocal model,seq,scores,last,policy,smoother,rates_request
        nonlocal scalar_filter, pad_present, align_frame
        if sources is not None:
            decoded = _decode_input(message)
            if not decoded: return
            stream, _ = decoded
            sources.observe(stream)
            sync_selection()
            if not active_selection or stream != active_selection[0]: return
        if message.decoder.type == dec.DEC_EFFECTOR_STATUS and message.decoder.HasField('effector_status'):
            st = message.decoder.effector_status
            if st.type != eff.EFF_GAMEPADLITE:
                return
            sid = st.basis.session if len(st.basis.session) == 16 else GAMEPADLITE_SESSION
            if target_session and sid != target_session:
                if not (target_source_id and target_source_id == 'EFF_GAMEPADLITE'):
                    return
            elif target_source_id and target_source_id != 'EFF_GAMEPADLITE':
                return
            values = decode_gamepadlite_scores(st.gamepadlite, st.gamepad_down)
            if sources is None:
                validate_profile(cfg, GAMEPADLITE_ACTIONS)
            identity = (sid, GAMEPADLITE_ACTIONS, b'EFF_GAMEPADLITE', False, ())
            n = int(st.output_sequence or (seq + 1))
            if model != identity:
                if sources is None and cfg.policy_config.get('profile') == 'input':
                    cfg.mappings = [ActionMapping(k,'left',k) for k in GAMEPADLITE_ACTIONS]
                    refresh_rows()
                if model and model[0] != sid: retired.add(model[0])
                policy = build_policy(cfg)
                smoother = ProbabilitySmoother(cfg.smoother_type, dict(cfg.smoother_config, fixed_alpha=cfg.alpha))
                model = identity
                if status: status('connected', ' · '.join(('EFF_GAMEPADLITE', ', '.join(GAMEPADLITE_ACTIONS))))
            seq = n; last = time.monotonic()
            rates_request = DEFAULT_REQUEST_RATES
            if args.mapping or not cfg.mappings:
                selected = values
            else:
                selected = {m.signal: values.get(m.input_value or m.signal, 0.) for m in cfg.mappings if m.input_mode != 'disabled'}
            if not selected: raise ValueError('No enabled classes')
            input_values.clear(); input_values.update(selected)
            scalar_values.clear()
            if sources is not None:
                sources.parameter_sample = (last, dict(input_values))
            if isinstance(policy, GraphStateMachine) and policy.event_edges:
                stamp, _ = _gamepad_timing(message.timestamp, time.time_ns() // 1000, cfg.latency_window_s)
                policy.observe(selected, stamp, cfg.stale_after_s)
            scores = dict(zip(selected, smoother.update(tuple(selected.values()), last), strict=True))
            if report: report(selected)
            return
        regression = message.decoder.type == DEC_CONTROL_REGRESSION
        if not regression and message.decoder.type!=DEC_CONTROL_CLASSIFICATION: return
        if drone_profile and drone_regression != regression:
            raise ValueError('无人机预设和输入流类型不匹配')
        data=message.SerializeToString(); sid,n,values=decode_distribution(data,node.NODE_ROBOTARM,allow_regression=True)
        cls_preview=Envelope.FromString(data).decoder.classification
        if target_session and sid != target_session:
            if not (target_source_id and cls_preview.stream.source_id == target_source_id):
                return
        elif target_source_id and cls_preview.stream.source_id != target_source_id:
            return
        if regression and (glove or cfg.policy_config.get('profile') == 'gamepad_classification'):
            raise ValueError('实体手柄（分类版）需要上游选择分类输出，而不是回归输出')
        if not regression and sources is None:
            validate_profile(cfg, cls_preview.action_names)
        age=(time.time_ns()//1000-message.timestamp)/1e6
        lower, upper = cfg.latency_window_s
        if not lower <= age <= upper: raise ValueError('stale or future classification timestamp')
        cls=Envelope.FromString(data).decoder.classification
        info=cls.stream
        align = info.extra.pop('gripper_align') if 'gripper_align' in info.extra else None
        align_frame = (sid,n,align,time.monotonic()) if align and info.source_id == 'manual-gamepad' else None
        identity=(sid,tuple(cls.action_names),info.SerializeToString(deterministic=True), bool(cls.continuous_values),tuple(cls.is_value))
        if model is not None and model[0]==sid and n<=seq: raise ValueError('non-increasing sequence')
        if sid in retired: raise ValueError('retired classification session')
        if model!=identity:
            if gamepad and regression and ('droll' in values or ('dphi' in values and 'dpsi' not in values)):
                raise ValueError('手柄姿态字段版本不匹配：新版 dphi 为滚转，须同时声明 dpsi 偏航')
            if sources is None and (cfg.policy_config.get('profile') == 'input' or
                    ((gamepad or glove or drone_profile or cfg.policy_config.get('profile') == 'gamepad_classification') and
                     (not cfg.mappings or {m.signal for m in cfg.mappings} == FIVE_INPUTS))):
                cfg.mappings = [ActionMapping(k,'left',k) for k in cls.action_names]
                refresh_rows()
            if claw and model is not None:
                raise ValueError('抓娃娃输入流已更改，须重新启动并初始化')
            if model and model[0]!=sid: retired.add(model[0])
            if not cfg.mappings and not args.mapping and set(cls.action_names) == FIVE_INPUTS:
                cfg.mappings = [ActionMapping(k,'left',k) for k in cls.action_names]
                refresh_rows()
            cfg.policy_config['input_kind'] = 'mixed' if regression else 'value' if cls.continuous_values else 'probability'
            scalar_filter = ScalarFilter()
            policy=build_policy(cfg)
            smoother=ProbabilitySmoother(cfg.smoother_type,dict(cfg.smoother_config,fixed_alpha=cfg.alpha))
            model=identity
            if status: status('connected', ' · '.join(filter(None,(info.source_id,info.model_version,', '.join(values)))))
        seq=n; last=time.monotonic()
        rates_request = upstream_rates(cls.manual_rates) if cls.manual_rates else DEFAULT_REQUEST_RATES
        pad_present = values.get('pad_present') if gamepad else None
        if args.mapping or not cfg.mappings:
            selected=values
        else:
            selected={m.signal:values.get(m.input_value or m.signal,0.) for m in cfg.mappings if m.input_mode!='disabled'}
        if not selected: raise ValueError('No enabled classes')
        input_values.clear(); input_values.update(selected)
        scalar_values.clear()
        if regression:
            discrete, raw = split_fields(values, cls.is_value, cfg.policy_config)
            if gamepad:
                discrete.pop('pad_present', None)
                raw.pop('pad_present', None)
            if cfg.mappings and not args.mapping:
                def mapped(group):
                    return {m.signal:group[m.input_value or m.signal] for m in cfg.mappings
                            if m.input_mode != 'disabled' and (m.input_value or m.signal) in group}
                discrete, raw = mapped(discrete), mapped(raw)
            scalar_values.update(scalar_filter.update(raw, last, cfg.policy_config, cfg.stale_after_s))
            selected = discrete
            input_values.clear(); input_values.update(selected)
            if not selected:
                scores = {}
                if sources is not None: sources.parameter_sample = (last, dict(scalar_values))
                if report: report(dict(scalar_values))
                return
        if cls.continuous_values:
            raw = dict(zip(cls.action_names, cls.continuous_values, strict=True))
            if not all(math.isfinite(v) for v in raw.values()):
                raise ValueError('Invalid continuous input')
            scalar_values.update({m.signal:raw[m.input_value or m.signal] for m in cfg.mappings
                                  if m.input_mode != 'disabled' and (m.input_value or m.signal) in raw} if cfg.mappings else raw)
        if isinstance(policy, GraphStateMachine) and policy.event_edges:
            if claw and last and policy.last_input and message.timestamp/1e6-policy.last_input > cfg.stale_after_s:
                raise ValueError('抓娃娃输入中断，须重新启动并初始化')
            expected = cfg.policy_config.get('mode_actions',{}).get(policy.current)
            done = float(completion and pending_key == field_names.get(expected,expected))
            evidence = dict(selected,action_completed=done) if claw else selected
            if claw and (action_fault or (pending_id and not completion)):
                # Consume the input heartbeat, not transitions issued during a move.
                policy.last_input = message.timestamp / 1e6
                if isinstance(policy, ProbabilityGraph):
                    policy.observe_release(selected)
            else:
                policy.observe(evidence, message.timestamp / 1e6, cfg.stale_after_s, values=dict(scalar_values,action_completed=done) if claw else scalar_values)
        if sources is not None:
            sources.parameter_sample = (last, input_values | scalar_values)
        scores=dict(zip(selected,smoother.update(tuple(selected.values()),last),strict=True))
        if report: report(selected | scalar_values if regression else selected)
    authorized = asyncio.Event()
    if split:
        authorized.set()
        upstream = asyncio.create_task(sources.consume(sample))
    else:
        upstream=asyncio.create_task(session(reader,writer,node.NODE_ROBOTARM,'SM Bridge',getattr(args,'clock_port',DEFAULT_CLOCK_PORT),bool(getattr(args,'bench_lease',True)),sample,
                                             lambda phase: authorized.set() if phase=='authorized' else None))
    channel=None
    stage = '上游授权'
    try:
        while not authorized.is_set():
            if upstream.done():
                await upstream
                raise ConnectionError('上游主动结束会话')
            if stop and stop.is_set():
                return
            await asyncio.sleep(.01)
        try:
            stage = '下游连接及动作发现'
            options = argparse.Namespace(**(vars(args) | {'discover_fields': True, 'require_motion_contract': True}))
            if '/' in str(getattr(options, 'arm_port', '')):
                channel = await asyncio.to_thread(lambda: OutputGroup(peer_options(options), ArmChannel))
            else:
                if hasattr(options, 'arm_port'):
                    options.arm_port = int(options.arm_port)
                channel = await asyncio.to_thread(ArmChannel, options)
            fields = channel.fields
            if glove:
                from .control_profiles import FINGER_ACTIONS, glove_commands
                if not getattr(channel, 'glove_hands', None) or not set(FINGER_ACTIONS).issubset(fields):
                    raise PairingError('下游未声明手套侧别和五指动作，请连接新版气动手套接收端')
            if gamepad:
                desc = channel.descriptions.get('gamepad_xyz', {})
                if (desc.get('angular_fields') != ['dtheta','dphi','dpsi'] or
                        desc.get('vector_size') != 3 or desc.get('compound_roll') is not True):
                    raise PairingError(f"手柄协议不匹配：需要三轴平移和 [dtheta,dphi,dpsi] 复合姿态，接收端声明 {desc!r}；请更新接收端并核对端口")
            if drone_regression and (not {'IDLE','yaw_left','yaw_right','drone_xyz'} <= set(fields)
                    or channel.descriptions.get('drone_xyz', {}).get('vector_size') != 3):
                raise PairingError('下游未声明无人机三维平移和偏航；请更新无人机接收端')
            if drone_profile and not drone_regression and not {'IDLE', 'forward', 'yaw_left', 'yaw_right'} <= set(fields):
                raise PairingError('下游不是无人机四动作接收端')
            field_names.update({d['executor_field']:k for k,d in getattr(channel,'descriptions',{}).items() if 'executor_field' in d})
            if cfg.policy_config.get('profile'):
                required = {field_names.get(k,k) for k in cfg.policy_config.get('mode_actions', {}).values()}
                if not required <= set(fields):
                    raise PairingError('下游缺少预设动作：'+', '.join(sorted(required-set(fields))))
                if claw and not getattr(channel,'duplex',False):
                    raise PairingError('抓娃娃动作需要支持完成回执的新版机械臂端')
            if any(v not in fields for v in mapping.values()):
                raise PairingError('映射包含下游未声明的输出字段')
            catalog.update((name, (name, 1.)) for name in fields)
            refresh_rows()
            if sources is not None:
                sources.catalog_editor = getattr(channel, 'catalog_editor', None)
                sources.descriptions = getattr(channel, 'descriptions', {})
                sources.fields = fields
        except PairingError:
            raise
        except (OSError, ValueError) as exc:
            raise PairingError(str(exc)) from exc
        first_output = True
        vector_armed = False
        vector_session = None
        last_input_notice = None
        while not upstream.done() and not (stop and stop.is_set()):
            stage = '输入时效与状态机求值'
            if sources is not None:
                sync_selection()
            now=time.monotonic(); stale=now-last>cfg.stale_after_s
            if glove:
                # Use physical amplitudes, not class probabilities (which can all be nonzero).
                values = {} if first_output or stale or model is None else scalar_values
                commands = glove_commands(cfg, rows, values)
                await asyncio.to_thread(channel.send, 'IDLE', glove_commands=commands)
                if sent:
                    sent({r.signal: 1. for r in rows.values() if r.hand in channel.glove_hands and
                          commands[r.hand] != 'IDLE' and commands[r.hand] == r.action and
                          values.get(cfg.policy_config['state_inputs'].get(r.signal), 0.) > 0})
                first_output = False
                await asyncio.sleep(1/min(max(cfg.output_rate_hz,10),100))
                continue
            if claw and stale and last:
                raise ValueError('抓娃娃输入中断，须重新启动并初始化')
            if action_fault and sources is not None and sources.reinitialize.is_set():
                sources.reinitialize.clear()
                policy = build_policy(cfg)
                action_fault = completion = False
                pending_id = pending_key = None
                if status:
                    status('connected', '重新初始化：等待输入回到中立')
            action='idle'
            states = state_scores(cfg, input_values if passthrough(cfg) else scores)
            if isinstance(policy, GraphStateMachine):
                states = scores
            if claw and policy is not None and (action_fault or (pending_id and not completion)):
                action = policy.current
            elif policy is not None: action=policy.update(states,now,stale=stale)
            elif not stale: action=direct_state(cfg, input_values)
            if state_callback:
                state_callback(action if model is not None else '')
            row = rows.get(action)
            key = mapping.get(action) if args.mapping else row.action if row else None
            if not key and not cfg.mappings and not cfg.outputs and not args.mapping:
                key = match_command(action, fields)
            if not drone_profile and policy is None and key and key.lower() in {'up','down','left','right','click','w','a','s','d','r','mode_next'}:
                key = 'IDLE'
            value = (input_values.get(row.value_input, scalar_values.get(row.value_input, 0.)) if row.value_input else row.value) if row else 1.
            parameter = None
            if getattr(channel, 'descriptions', {}).get(key, {}).get('parameter') and row:
                parameter = (scalar_values.get(row.value_input, input_values.get(row.value_input)) if row.value_input else row.value)
                value = 1. if parameter is not None and math.isfinite(parameter) else 0.
            if action_fault or first_output or stale or not any(states.values()) or action == cfg.policy_config.get('safe_class', 'idle') or not key or not 0 < value <= 1:
                key = 'IDLE'
            if rates_request is None:
                key = 'IDLE'
            rates = None if drone_profile else control_rates(key, getattr(channel,'descriptions',{}).get(key,{}),
                                  (rates_request,''), scalar_values)
            if rates is not None and not any(rates) and not key.startswith('action:'):
                key = 'IDLE'
            command = key if key == 'IDLE' or value == 1 else {key: value, 'IDLE': 1-value}
            kwargs = {'parameter':parameter} if parameter is not None and key!='IDLE' else {}
            if row and row.hand != 'right':
                kwargs['hand'] = row.hand
            axes_values = {r.component: (scalar_values.get(r.value_input) if r.enabled and r.value_input else 0.)
                           for r in axis_rows}
            translation_ready = all(axes_values.get(k) is not None for k in ('dx','dy','dz'))
            if drone_regression:
                axes = ('dx','dy','dz')
                valid = (not stale and rates_request is not None and scalar_values.get('pad_present') == 1
                         and translation_ready)
                xyz = tuple(axes_values[k] for k in axes) if valid else (0.,0.,0.)
                if not math.isfinite(math.hypot(*xyz)) or math.hypot(*xyz) > 1.00001:
                    raise ValueError('无效的无人机三维平移向量')
                if not valid or vector_session != model:
                    vector_armed = False
                vector_session = model
                if valid and not any(xyz) and input_values.get('idle') == 1:
                    vector_armed = True
                command = key if vector_armed and not first_output else 'IDLE'
                kwargs = {}
                lifecycle = any(input_values.get(k, 0.) for k in ('takeoff','land')) or action in ('takeoff','land')
                if vector_armed and not first_output and not lifecycle and any(xyz) and command in ('IDLE','yaw_left','yaw_right'):
                    if command == 'IDLE':
                        command = 'drone_xyz'
                    kwargs['drone_xyz'] = xyz
                key = command
                rates = None
            if gamepad and translation_ready:
                xyz = tuple(axes_values[k] for k in ('dx','dy','dz'))
                angular = tuple(axes_values[k] or 0. for k in ('dtheta','dphi','dpsi'))
                if not all(math.isfinite(v) and abs(v)<=1.00001 for v in angular):
                    raise ValueError('无效的手柄角速度')
                if not all(math.isfinite(v) and abs(v)<=1.00001 for v in xyz):
                    raise ValueError('无效的手柄平移向量')
                if channel.descriptions.get('gamepad_xyz', {}).get('vector_size') != 3:
                    raise PairingError('接收端未声明三轴平移，请更新并重启机械臂配对接收端')
                if vector_session != model or stale or rates_request is None or pad_present == 0:
                    vector_armed = False
                vector_session = model
                if not stale and pad_present != 0 and rates_request is not None and not any(xyz + angular):
                    vector_armed = True
                ready = vector_armed and not first_output and not action_fault and not stale and rates_request and key == 'IDLE'
                if (ready and
                        ((pad_present == 1 and any(rates_request[:2])) or
                         (rates_request[0] and any(xyz)) or (rates_request[1] and any(angular)))):
                    norm = max(1., math.hypot(*xyz))
                    command = key = 'gamepad_xyz'
                    rates = rates_request
                    kwargs['xyz'] = tuple(v/norm for v in xyz)
                    kwargs['angular'] = tuple(v/max(1., math.hypot(*angular)) for v in angular)
                    action, value = key, 1.
            elif not drone_regression:
                vector_armed = False
            if gamepad and status and not action_fault:
                notice = ('请选择上游手柄回归流' if model is None else
                          '手柄输入已超时' if stale else
                          '上游未报告手柄连接' if pad_present == 0 else
                          '输入缺少已绑定的平移回归轴' if not translation_ready else
                          '请先松开摇杆并让各轴回中' if not vector_armed else '')
                if notice != last_input_notice:
                    status('connected', notice or '手柄回归输入已就绪')
                    last_input_notice = notice
            first_output = False
            if (align_frame and model and align_frame[:2] == (model[0],seq) and not stale and not action_fault
                    and (gamepad or cfg.policy_config.get('profile') == 'gamepad_classification')
                    and time.monotonic()-align_frame[3] < .15 and rates_request and min(rates_request[:2]) > 0):
                command = key = 'IDLE'
                from .control_profiles import alignment_bound
                kwargs = {'gripper_align':align_frame[2]} if alignment_bound(cfg,align_frame[2]) else {}
                rates = rates_request
            if rates is not None:
                kwargs['manual_rates'] = rates
            if claw and not action_fault and key != pending_key:
                pending_key, completion = key, False
                pending_id = uuid.uuid4().hex if key.startswith('action:') else None
                pending_since = now
            if pending_id and not action_fault:
                kwargs['request_id'] = pending_id
                if not completion and now-pending_since > 120:
                    raise ValueError('等待机械臂动作完成超时')
            stage = '下游指令发送及回执接收'
            if sources is not None and sources.catalog_edit is not None:
                expiry, edit = sources.catalog_edit
                sources.catalog_edit = None
                if sources.catalog_editor == 'arm-actions-v1' and time.monotonic() < expiry:
                    kwargs['catalog_edit'] = edit
            feedback = await asyncio.to_thread(channel.send, command, **kwargs)
            if feedback:
                stage = '反馈回传上游'
                feedback_writer = sources.writer if split else writer
                for raw in feedback:
                    if sources is not None:
                        sources.observe_feedback(raw)
                        result = json.loads(raw)
                        if result.get('event') == 'catalog_status':
                            if 'fields' in result:
                                channel.descriptions = sources.descriptions = result['fields']
                                fields = sources.fields = channel.fields = tuple(channel.descriptions)
                                field_names.clear()
                                field_names.update({d['executor_field']:k for k,d in channel.descriptions.items() if 'executor_field' in d})
                                catalog.clear()
                                catalog.update((name, (name, 1.)) for name in fields)
                                refresh_rows()
                            continue
                    if not feedback_writer or not getattr(args, 'upstream_feedback', True):
                        continue
                    packet = Envelope(timestamp=time.time_ns()//1000, send_from=node.NODE_ROBOTARM, send_to=[node.NODE_DECODER], type=6)
                    packet.decoder.type = dec.DEC_LIVE_STATUS
                    packet.decoder.classification.stream.extra['arm_feedback'] = raw
                    data = packet.SerializeToString()
                    feedback_writer.write(struct.pack('<I',len(data)) + data)
                if feedback_writer and getattr(args, 'upstream_feedback', True):
                    await asyncio.wait_for(feedback_writer.drain(), .25)
                if pending_id and not action_fault:
                    stage = '解析下游动作回执'
                    for raw in feedback:
                        result = json.loads(raw)
                        if result.get('event')=='atomic_status' and result.get('request_id')==pending_id:
                            if result['status'] in ('rejected','cancelled','failed','timed_out','timeout_stopping'):
                                if result['status'] == 'timeout_stopping':
                                    continue  # Still stopping; wait for a terminal acknowledgement.
                                action_fault, completion = True, False
                                if status:
                                    status('action_fault', f'{pending_key} 请求={pending_id}：'
                                           f'{result.get("message") or result["status"]}')
                                break
                            completion = result['status']=='succeeded'
            if sent:
                published = {action:value} if key!='IDLE' else {}
                if gamepad and all(k in scalar_values for k in ('dx','dy','dz')):
                    published.update(zip(('dx','dy','dz'), kwargs.get('xyz',(0.,0.,0.)), strict=True))
                    angles = kwargs.get('angular', ())
                    published.update(zip(('dtheta','dphi','dpsi'), angles or (0.,0.,0.), strict=True))
                sent(published)
            await asyncio.sleep(1/min(max(cfg.output_rate_hz,10),100))
        if upstream.done():
            stage = '上游会话及输入处理'
            await upstream
            if not (stop and stop.is_set()):
                raise ConnectionError('上游主动结束会话')
    except Exception as exc:
        age = f'{time.monotonic()-last:.3f}s' if last else '无'
        exc.add_note(f'{stage}；输入序号={seq}，距最后输入={age}，动作={pending_key or "-"}，请求={pending_id or "-"}')
        raise
    finally:
        if sources is not None:
            sources.fields, sources.descriptions, sources.catalog_editor = (), {}, None
            sources.catalog_edit = None
            sources.catalog_replies.clear()
        upstream.cancel()
        if writer: writer.close()
        try:
            if channel: await asyncio.to_thread(channel.close)
        finally: await asyncio.gather(upstream,return_exceptions=True)


async def relay_keyboard(args, password, stop, status):
    """Forward complete keyboard frames to a standard arm TLS receiver, never to a paired classifier."""
    import struct
    from ..manual_source import KEYBOARD_ALPN
    from ..mtls import DEFAULT_SERVER_NAME, build_client_context
    from ..keyboard.data_message_pb2 import data_message

    from .tls_settings import downstream_ports
    downstream_ports(args.arm_port, keyboard_relay=True)
    peer, = peer_options(args)
    ctx = build_client_context(peer.arm_ca, peer.arm_cert, peer.arm_key, args.arm_password)
    ctx.set_alpn_protocols(['arm-telemetry/1', 'drone-telemetry/1'])
    downstream_reader, downstream = await _connect_tls(peer.arm_host, peer.arm_port, ctx, DEFAULT_SERVER_NAME, 3, '连接下游机械臂')
    upstream = None
    reverse = None
    try:
        negotiated = downstream.get_extra_info('ssl_object').selected_alpn_protocol()
        if negotiated not in (None, 'arm-telemetry/1', 'drone-telemetry/1'):
            raise ValueError('下游未协商完整键盘指令协议')
        drone = negotiated == 'drone-telemetry/1'
        reader, upstream = await _open_input(args, password)
        if upstream.get_extra_info('ssl_object').selected_alpn_protocol() != KEYBOARD_ALPN:
            raise ValueError('上游不是完整键盘控制发布端')
        if status:
            status('connected', ('NODE_DRONE' if drone else 'NODE_ROBOT_ARM') + ' · mTLS')
        async def return_frames():
            while chunk := await downstream_reader.read(65536):
                if getattr(args, 'upstream_feedback', True):
                    upstream.write(chunk)
                    await asyncio.wait_for(upstream.drain(), .25)
            raise ConnectionError('下游机械臂已断开')
        reverse = asyncio.create_task(return_frames())
        while not (stop and stop.is_set()):
            if reverse.done():
                await reverse
            header = await asyncio.wait_for(reader.readexactly(4), 2)
            size, = struct.unpack('!I', header)
            if not 0 < size <= 1 << 20:
                raise ValueError('invalid keyboard frame size')
            payload = await asyncio.wait_for(reader.readexactly(size), .25)
            msg = data_message.FromString(payload)
            if not msg.IsInitialized() or msg.type != 'decoder':
                raise ValueError('invalid control envelope')
            if drone:
                branch = msg.decoder.WhichOneof('payload')
                if (msg.send_to != 'NODE_DRONE' or msg.decoder.task not in ('quadrotor_hover', 'quadrotor_uwb')
                        or branch not in ('drone_session', 'drone_command') or branch != msg.decoder.type):
                    raise ValueError('下游 NODE_DRONE 与键盘路由不匹配')
            elif msg.send_to != 'NODE_ROBOT_ARM' or msg.decoder.task != 'arm_reach':
                raise ValueError('not an arm control frame')
            else:
                bounded = upstream_rates(msg.decoder.manual_rates)
                if bounded is None:
                    raise ValueError('键盘帧缺少有效的三项速度')
                if list(bounded) != list(msg.decoder.manual_rates):
                    msg.decoder.manual_rates[:] = bounded
                    payload = msg.SerializeToString()
                    header = struct.pack('!I',len(payload))
            if stop and stop.is_set():
                break
            downstream.write(header + payload)
            await asyncio.wait_for(downstream.drain(), .25)
    finally:
        if reverse:
            reverse.cancel()
            await asyncio.gather(reverse, return_exceptions=True)
        for writer in (upstream, downstream):
            if writer:
                writer.close()
                with suppress(OSError, TimeoutError):
                    await asyncio.wait_for(writer.wait_closed(), 1)


def main(argv=None):
    from .tls_settings import PATH_KEYS, options_for, snapshot
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('host','server-name','arm-host'): parser.add_argument('--'+key)
    parser.add_argument('--port', type=int)
    parser.add_argument('--arm-port', help='18765 or 18765/18775')
    for key in PATH_KEYS: parser.add_argument('--'+key.replace('_','-'),type=Path)
    parser.add_argument('--mapping',type=Path)
    parser.add_argument('--keyboard-relay', action='store_true', default=None)
    parser.add_argument('--upstream-feedback', action=argparse.BooleanOptionalAction, default=None)
    source=parser.add_mutually_exclusive_group()
    source.add_argument('--config',type=Path)
    parser.add_argument('--save-config', type=Path, help='Write graph, outputs and TLS settings, then exit without connecting')
    args=parser.parse_args(argv)
    try:
        cfg = BridgeConfig.load(args.config) if args.config else default_tls_config()
        overrides = snapshot(args)
        for key in PATH_KEYS:
            if key in overrides:
                overrides[key] = str(Path(overrides[key]).expanduser().resolve())
        options = options_for(cfg.tls | overrides)
        vars(args).update(vars(options))
        if args.save_config:
            cfg.tls = snapshot(options)
            cfg.save(args.save_config)
            return
        missing = ['--'+key.replace('_','-') for key in PATH_KEYS if getattr(args,key) is None]
        if missing:
            parser.error('missing TLS settings in config or CLI: '+', '.join(missing))
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    args.arm_password=getpass.getpass('Downstream SM key password: ')
    asyncio.run(bridge(args,getpass.getpass('Upstream terminal key password: '),config=cfg))


if __name__=='__main__': main()
