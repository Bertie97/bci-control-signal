import asyncio
import ssl
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import trustme

from bci_control_signal.sm_bridge import peripheral_v1_pb2 as wire
from bci_control_signal.sm_bridge.classification import decode_distribution, pack_vector
from bci_control_signal.sm_bridge.peripheral_v1_pb2 import DEC_CONTROL_CLASSIFICATION, Envelope
from bci_control_signal.sm_bridge.tls_runtime import bridge, default_tls_config
from bci_control_signal.terminal_bindings import terminal_client as kit

LABELS = 'idle|open_palm|fist|thumb|index_pinch|middle_pinch|ring_pinch|little_pinch'


@pytest.mark.parametrize('multiplier', [1, 2, 5, 10])
def test_gamepad_timestamp_error_reports_measured_times(multiplier, tmp_path):
    from bci_control_signal.sm_bridge.bridge import BridgeConfig
    from bci_control_signal.sm_bridge.tls_runtime import _gamepad_timing
    stamp = 1800000000000000
    path = tmp_path / 'legacy.json'
    path.write_text('{"latency_tolerance_ms": %d}' % (100 * multiplier))
    window = BridgeConfig.load(path).latency_window_s
    lo, hi = -10000 * multiplier, 200000 * multiplier
    for diff, reason in ((lo-1, '时间戳超前'), (hi+1, '时间戳过期')):
        with pytest.raises(ValueError) as error:
            _gamepad_timing(stamp, stamp + diff, window)
        for field in (reason, f'检查时间={stamp + diff}', f'timestamp={stamp}',
                      f'{diff/1000:+.3f} ms', f'[{lo/1000:+.3f}, {hi/1000:+.3f}] ms'):
            assert field in str(error.value)
    for boundary in (lo, hi):
        assert _gamepad_timing(stamp, stamp+boundary, window)[1] == boundary/1e6


def test_continuous_value_is_not_probability_or_normalized():
    import struct
    from unittest.mock import Mock
    from bci_control_signal.sm_bridge.paired_arm import ArmChannel
    msg = pack_vector([0,1], {'classes':['idle','speed']}, session=b'x'*16, sequence=1,
                      timestamp_us=time.time_ns()//1000, destination=13, continuous_values=[0,-12.5])
    assert list(Envelope.FromString(msg).decoder.classification.continuous_values) == [0,-12.5]
    ch = ArmChannel.__new__(ArmChannel)
    ch.sock, ch.seq, ch.session = Mock(), 0, b'x'*16
    ch.fields = ('IDLE','move')
    ch.descriptions = {'move':{'preview':'移动','parameter':'速度'}}
    ch.send('move', parameter=-12.5)
    frame = ch.sock.sendall.call_args.args[0]
    assert struct.unpack('<I',frame[:4])[0] == len(frame)-4
    out = Envelope.FromString(frame[4:]).decoder.classification
    assert out.stream.extra['action_parameter'] == '-12.5'
    assert out.scores[1].value == 1.


def frame(values, classes, n=1, weights=False, **metadata):
    return pack_vector(values, dict(classes=classes, **metadata), session=b'x'*16,
                       sequence=n, timestamp_us=time.time_ns()//1000, destination=13, weights=weights)


def test_glove_descriptor_and_generic_weights():
    assert DEC_CONTROL_CLASSIFICATION == 8
    assert not hasattr(wire, 'ArmFive')
    data = frame([0,0,1,0,0,0,0,0], LABELS, channel_count=8, channel_format='float32',
                 nominal_srate=50, window_ms='200', window_hop_ms='20', feature_layout_id='a',
                 source_id='emg_drone_probability:001', model_version='2')
    env = Envelope.FromString(data)
    assert env.decoder.type == DEC_CONTROL_CLASSIFICATION
    cls = env.decoder.classification
    assert list(cls.action_names) == LABELS.split('|')
    stream = cls.stream
    assert not stream.classes and stream.window_ms == 200
    assert stream.extra['feature_layout_id'] == 'a'
    assert decode_distribution(data,13)[2]['fist'] == 1
    assert decode_distribution(frame([2,6], ['y','x'], weights=True),13)[2] == {'y':.25,'x':.75}
    # Missing action_names or wrong DecMsgType must be rejected.
    bad_type = Envelope.FromString(data)
    bad_type.decoder.type = wire.DEC_LIVE_STATUS
    with pytest.raises(ValueError): decode_distribution(bad_type.SerializeToString(), 13)
    no_names = Envelope.FromString(data)
    del no_names.decoder.classification.action_names[:]
    with pytest.raises(ValueError): decode_distribution(no_names.SerializeToString(), 13)
    with pytest.raises(ValueError): frame([1,0], 'x|y', channels=[dict(label='y'),dict(label='x')])
    with pytest.raises(ValueError): frame([float('nan'),0], 'x|y')


def test_compact_and_legacy_distributions():
    names = ['idle', 'w', 'a', 's', 'd', 'r']
    env = Envelope.FromString(frame([1/6]*6, names))
    cls = env.decoder.classification
    assert not cls.scores and not cls.HasField('stream') and cls.ByteSize() == 67
    for name in names:
        cls.scores.add(label=name, value=1/6)
    with pytest.raises(ValueError):
        decode_distribution(env.SerializeToString(), 13)
    cls.ClearField('values')
    cls.stream.classes.extend(names)
    assert cls.ByteSize() == 151
    assert decode_distribution(env.SerializeToString(), 13)[2] == dict.fromkeys(names, 1/6)
    with pytest.raises(ValueError):
        frame([1], names)


@pytest.mark.parametrize(('gamepad','remap'), [(False,False),(True,False),('xyz',False),('xyz',True),('classification',False)])
def test_authorized_tls_to_realman_lease(tmp_path, monkeypatch, gamepad, remap):
    arm = Path(__file__).resolve().parents[2] / 'bci-control-arm' / 'src'
    if not arm.is_dir(): pytest.skip('requires sibling bci-control-arm checkout')
    monkeypatch.syspath_prepend(str(arm))
    from bci_control_arm.paired_input import PairedInlet
    from bci_control_arm.realman import Lease

    ca = trustme.CA()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert('localhost').configure_cert(ctx)
    ca.configure_trust(ctx); ctx.verify_mode = ssl.CERT_REQUIRED
    ca.cert_pem.write_to_path(tmp_path/'rootCA.crt')
    client = ca.issue_cert('test-bridge')
    client.cert_chain_pems[0].write_to_path(tmp_path/'terminal.crt')
    client.private_key_pem.write_to_path(tmp_path/'terminal.key')
    from bci_control_signal.terminal_bindings.create_csr import create_identity
    identity, public = tmp_path/'sm', tmp_path/'exchange'
    create_identity(identity, 'sm-bridge', b'local')
    inlet = PairedInlet('127.0.0.1',0,identity/'terminal.csr','arm_reach',public,state=tmp_path/'issuer', fence_revision='a'*64)
    cfg = default_tls_config()
    assert not cfg.mappings and not cfg.outputs
    from bci_control_signal.sm_bridge.bridge import ActionMapping, OutputSignal
    from bci_control_signal.sm_bridge.paired_arm import ArmChannel
    cfg.mappings = [ActionMapping(s, 'left', s) for s in ('up', 'idle', 'strength')]
    cfg.outputs = [OutputSignal('up', 'control:tool_forward', 1., value_input='strength')]
    cfg.policy_type = 'none'
    cfg.policy_config['state_inputs'] = {'up': 'up', 'idle': 'idle'}
    if gamepad:
        from bci_control_signal.sm_bridge.control_profiles import apply_profile
        apply_profile(cfg, 'gamepad_regression')
        cfg.mappings = [ActionMapping(k,'left',k) for k in ('dpad_up','dx','dy')]
        cfg.outputs = [OutputSignal('dpad_up','control:tool_forward',1.,value_input='dy')]
        if gamepad == 'xyz':
            cfg.mappings = []
            cfg.outputs = []
            if remap:
                apply_profile(cfg, 'gamepad_regression')
                axis = {r.component:r for r in cfg.outputs}
                axis['dx'].value_input = 'dy'
                axis['dy'].enabled = False
                axis['dz'].value_input = ''
        if gamepad == 'classification':
            cfg.mappings = []
            apply_profile(cfg, 'gamepad_classification')
    transmitted = []
    send_command = ArmChannel.send
    def record(channel, command, **kwargs):
        transmitted.append(command)
        return send_command(channel, command, **kwargs)
    monkeypatch.setattr(ArmChannel, 'send', record)
    finished = None

    async def run():
        nonlocal finished
        finished = asyncio.Event(); seen = []; vectors_received = []
        async def hub(reader, writer):
            try:
                async def send(n, labels, values):
                    packet = Envelope.FromString(frame(values,labels,n))
                    if gamepad and n > 1:
                        packet = Envelope.FromString(pack_vector([float(n < 15), -.5, .75],
                            {'classes':['dpad_up','dx','dy'], 'source_id':'manual-gamepad'},
                            is_value=[True]*3, session=b'x'*16, sequence=n,
                            timestamp_us=time.time_ns()//1000, destination=13))
                        if gamepad == 'xyz':
                            packet = Envelope.FromString(pack_vector(
                                ([0.,0.,0.,.5,-.25] if 6 <= n < 10 else
                                 [.5,-.375,-.2,-.5,.25] if 10 <= n < 16 else [0.]*5)
                                + [.5 if 10 <= n < 26 else -.5 if 26 <= n < 36 else 0., float(n < 36)],
                                {'classes':['dx','dy','dz','dtheta','dpsi','dphi','pad_present'],'source_id':'manual-gamepad'},
                                is_value=[True]*7,session=b'x'*16,sequence=n,
                                timestamp_us=time.time_ns()//1000,destination=13))
                    if 4 <= n < (36 if gamepad == 'xyz' else 18):
                        packet.decoder.classification.manual_rates.extend((0 if gamepad == 'xyz' and n<10 else n, .18, 900))
                    if gamepad == 'classification':
                        labels = ['idle','left_stick_up','right_stick_left']
                        values = [0,1,0] if 5 <= n < 11 else [0,0,1] if 11 <= n < 17 else [1,0,0]
                        packet = Envelope.FromString(pack_vector(values, {'classes':labels,'source_id':'manual-gamepad'},
                            weights=True, continuous_values=values, manual_rates=(10,.18,900),
                            session=b'g'*16, sequence=n, timestamp_us=time.time_ns()//1000, destination=13))
                    await kit.send_message(writer, packet)
                await send(1,LABELS,[0,0,1,0,0,0,0,0]); await asyncio.sleep(.25)
                m = kit.dm.DataMessage(type=kit.dm.MSG_CLIENT_AUTHORIZATION,send_from=kit.node.NODE_DATAHUB)
                a=m.client_authorization; a.type=kit.auth.CLIENT_AUTHORIZATION_STATUS
                a.status=kit.auth.CLIENT_AUTHORIZATION_STATUS_ALLOWED; a.key.role=13
                await kit.send_message(writer,m)
                # Non-classification DecMsgType must be ignored by SM layer without error.
                other = kit.dm.DataMessage(timestamp=time.time_ns()//1000, send_from=kit.node.NODE_DECODER,
                                           send_to=[13], type=kit.dm.MSG_DECODER)
                other.decoder.type = wire.DEC_LIVE_STATUS
                await kit.send_message(writer, other)
                for n in range(2, 40 if gamepad == 'xyz' else 24):
                    await send(n,'up|idle|strength',[.25,0,.75]); await asyncio.sleep(.02)
                await asyncio.sleep(.35)
            finally:
                finished.set(); writer.close()
        srv=await asyncio.start_server(hub,'127.0.0.1',0,ssl=ctx)
        args=SimpleNamespace(certs=tmp_path,host='127.0.0.1',port=srv.sockets[0].getsockname()[1],
                             server_name='localhost',mapping=None,arm_host='127.0.0.1',arm_port=inlet.listener.getsockname()[1],
                             arm_cert=public/'sm-bridge.crt',arm_ca=public/'arm-ca.crt',arm_key=identity/'terminal.key',arm_password='local')
        lease=Lease(); stop=asyncio.Event()
        displayed = []
        task=asyncio.create_task(bridge(args,None,stop=stop,config=cfg,sent=displayed.append))
        try:
            while not finished.is_set() and not task.done():
                sample,stamp=inlet.pull_sample()
                if sample:
                    now=time.monotonic(); lease.accept(sample[0],time.time(),now)
                    seen.append(lease.current(now))
                    if seen[-1] and lease.manual_rates == (80., .4, 16000.):
                        assert not gamepad or gamepad != 'xyz'
                    elif seen[-1] == ('gamepad_xyz',):
                        vectors_received.append((lease.gamepad_xyz, lease.gamepad_angular))
                        assert lease.manual_rates[1:] == (.18,900)
                        if lease.gamepad_angular == (.5,0.,-.25):
                            assert lease.manual_rates[0] == 0
                    elif seen[-1]:
                        assert lease.manual_rates[1:] == (.18,900)
                        assert 4 <= lease.manual_rates[0] < 18
                await asyncio.sleep(.005)
            stop.set()
            try: await task
            except asyncio.IncompleteReadError: pass
            assert seen[-1] == ()
            if gamepad != 'xyz':
                assert seen[0] == ()
            if gamepad == 'xyz':
                assert ('j7_ccw',) not in seen and ('j7_cw',) not in seen
                assert ('gamepad_xyz',) in seen
                expected = (-.375,0.,0.) if remap else (.5,-.375,-.2)
                assert any(xyz == pytest.approx(expected) and angles == (-.5,.5,.25)
                           for xyz, angles in vectors_received)
                for sign in (1,-1):
                    assert ((0.,0.,0.), (0.,sign*.5,0.)) in vectors_received
                axes = ('dx','dy','dz','dtheta','dpsi','dphi')
                vectors = [tuple(row[k] for k in axes) for row in displayed if 'dx' in row]
                assert any(v == pytest.approx((*expected,-.5,.25,.5)) for v in vectors)
                assert vectors[-1] == (0.,)*6
            elif gamepad == 'classification':
                assert ('forward',) in seen and ('yaw_left',) in seen
            else:
                assert ('tool_forward',) in seen
                assert {'control:tool_forward': .75, 'IDLE': .25} in transmitted
        finally:
            srv.close(); await srv.wait_closed()
    try: asyncio.run(asyncio.wait_for(run(),8))
    finally: inlet.close_stream()


def test_gamepadlite_discovery_and_score_decoding(tmp_path):
    from bci_control_signal.sm_bridge.tls_runtime import (
        GAMEPADLITE_ACTIONS,
        decode_gamepadlite_scores,
        discover_upstream_streams,
        UpstreamTLSMonitor,
    )
    from bci_control_signal.terminal_bindings import decoder_pb2 as dec, effector_pb2 as eff

    assert GAMEPADLITE_ACTIONS == ('idle', 'up', 'down', 'left', 'right', 'a', 'b')
    assert decode_gamepadlite_scores(0, 0)['idle'] == 1.0
    assert decode_gamepadlite_scores(0x01, 0)['up'] == 1.0
    assert decode_gamepadlite_scores(0, 0x02)['down'] == 1.0
    assert decode_gamepadlite_scores(0x04, 0)['left'] == 1.0
    assert decode_gamepadlite_scores(0, 0x08)['right'] == 1.0
    assert decode_gamepadlite_scores(0x10, 0)['a'] == 1.0
    assert decode_gamepadlite_scores(0, 0x20)['b'] == 1.0
    combo = decode_gamepadlite_scores(0x01, 0x10)
    assert combo['up'] == 0.5 and combo['a'] == 0.5 and combo['idle'] == 0.0

    ca = trustme.CA()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert('localhost').configure_cert(ctx)
    ca.configure_trust(ctx)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ca.cert_pem.write_to_path(tmp_path / 'rootCA.crt')
    client = ca.issue_cert('test-bridge')
    client.cert_chain_pems[0].write_to_path(tmp_path / 'smbridge.crt')
    client.private_key_pem.write_to_path(tmp_path / 'smbridge.key')

    async def run():
        connections = []
        async def hub(reader, writer):
            connections.append(writer)
            try:
                m = kit.dm.DataMessage(type=kit.dm.MSG_CLIENT_AUTHORIZATION, send_from=kit.node.NODE_DATAHUB)
                a = m.client_authorization
                a.type = kit.auth.CLIENT_AUTHORIZATION_STATUS
                a.status = kit.auth.CLIENT_AUTHORIZATION_STATUS_ALLOWED
                a.key.role = kit.node.NODE_ROBOTARM
                await kit.send_message(writer, m)

                online = kit.dm.DataMessage(type=kit.dm.MSG_CONNECTION, send_from=kit.node.NODE_DATAHUB)
                online.connection.type = kit.conn.CONN_IS_CONNECTED
                online.connection.is_connected.extend([kit.node.NODE_CONSOLE, kit.node.NODE_DECODER])
                await kit.send_message(writer, online)
                announce = await kit.read_message(reader)
                assert announce.connection.type == kit.conn.CONN_DEVICE_NAME
                for sequence in (1, 2):
                    msg = await kit.read_message(reader)
                    assert msg.type == kit.dm.MSG_DECODER and list(msg.send_to) == [kit.node.NODE_DECODER]
                    assert msg.decoder.type == dec.DEC_INPUT_LEASE
                    lease = msg.decoder.input_lease
                    assert len(lease.session) == 16 and lease.sequence == sequence and not lease.display

                gp = kit.dm.DataMessage(
                    timestamp=time.time_ns() // 1000,
                    send_from=kit.node.NODE_DECODER,
                    send_to=[kit.node.NODE_ROBOTARM],
                    type=kit.dm.MSG_DECODER,
                )
                gp.decoder.type = dec.DEC_EFFECTOR_STATUS
                gp.decoder.effector_status.type = eff.EFF_GAMEPADLITE
                gp.decoder.effector_status.output_sequence = 1
                gp.decoder.effector_status.basis.CopyFrom(lease)
                gp.decoder.effector_status.gamepadlite = 0x01
                gp.decoder.effector_status.gamepad_down = 0x01
                await kit.send_message(writer, gp)
                await asyncio.sleep(1.0)
            finally:
                writer.close()

        srv = await asyncio.start_server(hub, '127.0.0.1', 0, ssl=ctx)
        args = SimpleNamespace(
            certs=tmp_path,
            host='127.0.0.1',
            port=srv.sockets[0].getsockname()[1],
            server_name='localhost',
        )
        try:
            streams = await discover_upstream_streams(args, '', timeout_s=0.4)
            assert len(streams) == 1
            assert streams[0].source_id == 'EFF_GAMEPADLITE'
            assert streams[0].action_names == ('idle', 'up', 'down', 'left', 'right', 'a', 'b')
            monitor = UpstreamTLSMonitor(args)
            try:
                async with asyncio.timeout(2):
                    while not monitor.snapshot()[1]: await asyncio.sleep(.01)
                _, (current,), stale_values = monitor.snapshot(streams[0])
                assert current.source_id == streams[0].source_id
                assert current.stream_session != streams[0].stream_session and not stale_values
                for _ in range(4):
                    state, live, values = monitor.snapshot(current)
                    assert state == 'authorized' and live == [current] and values['up'] == 1
                    await asyncio.sleep(.02)
                assert len(connections) == 2  # one discovery, one persistent input
            finally:
                await asyncio.to_thread(monitor.close)
            assert monitor.snapshot()[1:] == ([], {})
        finally:
            srv.close()
            await srv.wait_closed()

    asyncio.run(asyncio.wait_for(run(), 5))
