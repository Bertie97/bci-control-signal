from pathlib import Path
from types import SimpleNamespace
import ssl

import pytest
from PIL import Image
from bci_control_signal.terminal_bindings.create_csr import create_identity
from bci_control_signal.sm_bridge.paired_arm import ArmChannel, read_certificate


def test_public_artifacts_and_rejection(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'bci-control-arm'/'src'))
    from bci_control_arm import arm_pki
    from bci_control_arm.paired_input import PairedInlet
    state = tmp_path/'issuer'
    sm, other = tmp_path/'sm', tmp_path/'other'
    for folder in (sm, other):
        create_identity(folder, 'sm', b'pass')
    request = sm/'terminal.req'
    (sm/'terminal.csr').rename(request)
    displayed = []
    monkeypatch.setattr(arm_pki, 'show_qr', displayed.append)
    arm_pki.provision(request, state=state)
    png, = displayed
    public = png.parent
    cert = public/'sm-bridge.crt'
    pem = cert.read_bytes()
    assert read_certificate(png) == read_certificate(cert) == pem
    for suffix in ['.jpg', '.jpeg']:
        with Image.open(png) as image:
            image.convert('RGB').save(png.with_suffix(suffix))
        assert read_certificate(png.with_suffix(suffix)) == pem
    with pytest.raises(ValueError, match='does not match'):
        arm_pki.provision(other/'terminal.csr', public, state)
    inlet = PairedInlet('127.0.0.1',0,request,'arm_reach',public,state=state,fence_revision='a'*64)
    assert cert.read_bytes() == pem
    args = SimpleNamespace(arm_ca=public/'arm-ca.crt',arm_key=other/'terminal.key',arm_cert=png,
                           arm_host='127.0.0.1',arm_port=inlet.listener.getsockname()[1],arm_password='pass')
    try:
        with pytest.raises(ssl.SSLError): ArmChannel(args)
        arm_pki.provision(other/'terminal.csr', other, tmp_path/'other-arm')
        args.arm_key, args.arm_ca = sm/'terminal.key', other/'arm-ca.crt'
        with pytest.raises(ssl.SSLCertVerificationError): ArmChannel(args)
        args.arm_ca = public/'arm-ca.crt'
        args.require_manual_rates = True
        channel = ArmChannel(args)
        try:
            import time
            import json
            channel.send('IDLE', manual_rates=[73, 0, 20000], source_id='paired-joystick')
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                sample, _ = inlet.pull_sample()
                if sample:
                    break
                time.sleep(.005)
            assert sample
            payload = json.loads(sample[0])
            assert payload['manual_rates'] == [73, 0, 20000]
            assert payload['source_id'] == 'paired-joystick'
        finally:
            channel.close()
        args.require_manual_rates = False
        args.discover_fields = True
        channel = ArmChannel(args)
        try:
            assert channel.duplex
            from bci_control_arm.input_errors import InputDisconnected
            with pytest.raises(InputDisconnected):
                inlet.pull_sample()
            assert {'action:claw_idle_z','action:lift','action:put'} <= set(channel.fields)
            field = 'control:forward'
            assert channel.descriptions[field]['speed_percent'] is True
            assert channel.descriptions[field]['manual_rates'] is True
            channel.send(field,manual_rates=(37,0,1200))
            sample, _ = inlet.pull_sample()
            assert json.loads(sample[0])['manual_rates'] == [37,0,1200]
            assert 'speed_percent' not in channel.descriptions['action:lift']
            assert channel.descriptions['action:lift']['manual_rates']
            channel.send('action:lift',manual_rates=(10,.05,500),request_id='a'*32)
            sample, _ = inlet.pull_sample()
            payload = json.loads(sample[0])
            assert payload['bridge_request_id'] == 'a'*32
            assert payload['manual_rates'] == [10,.05,500]
            for percent in (30, 10, 0):
                channel.send(field if percent else 'IDLE', speed_percent=percent)
                sample, _ = inlet.pull_sample()
                payload = json.loads(sample[0])
                assert payload['signal'] == ('forward' if percent else 'idle')
                assert payload['manual_rates'] == pytest.approx([percent, percent*.005, percent*80])
            channel.send('IDLE')
            inlet.return_sample('{"event":"atomic_status"}')
            assert channel.send('IDLE') == ['{"event":"atomic_status"}']
            assert channel.fence_revision == 'a'*64
            for invalid in (None, 'b'*64):
                channel.fence_revision = invalid
                channel.send(field, manual_rates=(1,0,0))
                sample, _ = inlet.pull_sample()
                assert json.loads(sample[0])['signal'] == 'idle'
                channel.fence_revision = 'a'*64
                channel.send(field, manual_rates=(1,0,0))
                sample, _ = inlet.pull_sample()
                assert json.loads(sample[0])['signal'] == 'forward'
        finally:
            channel.close()
    finally:
        inlet.close_stream()

    from bci_control_signal.mtls import PeripheralMTLSConfig
    from bci_control_signal.sm_bridge.paired_arm import PairingError, probe_pairing
    ctx, _ = arm_pki.provision(request, public, state)
    monkeypatch.setattr('bci_control_arm.paired_input.load_local_pairing', lambda _: (ctx, b'other identity'))
    inlet = PairedInlet('127.0.0.1', 0)
    try:
        args.arm_port = inlet.listener.getsockname()[1]
        cfg = PeripheralMTLSConfig(host=args.arm_host, port=args.arm_port, ca_path=args.arm_ca,
                                   cert_path=args.arm_cert, key_path=args.arm_key, password='pass')
        reason = 'Client certificate does not match the paired identity'
        assert probe_pairing(cfg, timeout=1) == (False, reason)
        with pytest.raises(PairingError, match=reason):
            ArmChannel(args)
    finally:
        inlet.close_stream()


def test_control_speed_uses_only_explicit_analog_input():
    from bci_control_signal.sm_bridge.tls_runtime import control_rates, PairingError
    alias = {'executor_field':'control:right','manual_rates':True}
    rates = (40,0,3000)
    assert control_rates('control:custom',alias,(rates,''),{}) == rates
    for raw, expected in [({},(0,0,0)), ({'axis':-.5},(20,0,1500)), ({'axis':2},(0,0,0))]:
        assert control_rates('control:custom',alias,(rates,'axis'),raw) == expected
    assert control_rates('action:put',{'manual_rates':True},(rates,''),{}) == rates
    for key in ('mode_next','IDLE'):
        assert control_rates(key,{},(rates,''),{}) is None
    with pytest.raises(PairingError):
        control_rates('control:right',{'speed_percent':True},(rates,''),{})


def test_keyboard_protobuf_mtls_gate_end_to_end(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'bci-control-arm' / 'src'))
    import json
    from bci_control_arm import arm_pki
    from bci_control_arm.protobuf_transport import ProtobufInputServer
    from bci_control_signal.keyboard.protobuf_transport import ProtobufPublisher
    from bci_control_signal.mtls import PeripheralMTLSConfig

    state = tmp_path / 'issuer'
    kb, other = tmp_path / 'kb', tmp_path / 'other'
    for folder in (kb, other):
        create_identity(folder, 'kb-01', b'secret')
    public = tmp_path / 'public'
    ctx, peer_cert = arm_pki.provision(kb / 'terminal.csr', public, state, cert_name='keyboard.crt', title='Keyboard TLS')
    assert (public / 'keyboard.crt').is_file()

    server = ProtobufInputServer('127.0.0.1', 0, ssl_context=ctx, peer_cert=peer_cert)
    port = server.listener.getsockname()[1]
    packet = json.dumps({
        'task': 'arm_reach',
        'source_id': 'kb-test',
        'sequence': 1,
        'phase': 'start',
        'signal': 'forward',
        'active': ['forward'],
        'timestamp': 100.0,
    })
    try:
        # Wrong private key must fail TLS context creation
        with pytest.raises(ssl.SSLError):
            ProtobufPublisher('127.0.0.1', port, mtls_config=PeripheralMTLSConfig(
                host='127.0.0.1', port=port, ca_path=public / 'arm-ca.crt',
                cert_path=public / 'keyboard.crt', key_path=other / 'terminal.key', password='secret'))

        # Valid mTLS identity delivers frame to ProtobufInputServer
        pub = ProtobufPublisher('127.0.0.1', port, mtls_config=PeripheralMTLSConfig(
            host='127.0.0.1', port=port, ca_path=public / 'arm-ca.crt',
            cert_path=public / 'keyboard.crt', key_path=kb / 'terminal.key', password='secret'))
        try:
            import threading
            from bci_control_signal.keyboard.arm_telemetry import TelemetrySource
            from bci_control_signal.keyboard.arm_workspace import WorkspaceSource
            from bci_control_signal.keyboard.tls_feedback import PanelFeedback
            from bci_control_arm.workspace_stream import WorkspacePublisher
            from bci_control_arm.telemetry_stream import ReturnOutlet, TelemetryPublisher
            identity = ('BCI Arm Control', 'kb-test', 'arm_reach')
            telemetry = TelemetrySource(*identity, discover=False)
            workspace = WorkspaceSource(*identity, discover=False)
            pub.feedback = PanelFeedback(telemetry, workspace, *identity[1:])
            err = []
            def send():
                try:
                    pub.push_sample([packet])
                except BaseException as exc:
                    err.append(exc)
            t = threading.Thread(target=send)
            t.start()
            sample = None
            for _ in range(200):
                s, _ = server.pull_sample()
                if s is not None:
                    sample = s
                    break
                import time
                time.sleep(0.005)
            t.join(timeout=3.0)
            assert not err, err
            assert sample is not None
            decoded = json.loads(sample[0])
            assert decoded['signal'] == 'forward' and decoded['source_id'] == 'kb-test'
            outlet = ReturnOutlet(server.return_sample)
            sender = TelemetryPublisher(identity[0], identity[2], outlet)
            state = dict(timestamp=time.time(), monotonic=1, position=[.1,.2,.3], joint_deg=[1]*7)
            sender.publish('other', state)
            sender.publish('kb-test', state)
            boxes = [dict(vertices_mm=[[1,2,3]]*8)]
            guard = SimpleNamespace(model=SimpleNamespace(display=lambda *_: boxes),
                scene=SimpleNamespace(scene={}, enabled=False, revision='revision'), error='', violation='')
            sender.publish_fence('kb-test', SimpleNamespace(arm=SimpleNamespace(latest_sample=state),
                fence=guard, args=SimpleNamespace(arm='RM75')))
            section = dict(version=1, model='RM75', resolution=.01, z_origin=0, clearance=[[.1]], occupied=[[1]])
            WorkspacePublisher(SimpleNamespace(section=lambda:section), identity[0], identity[2], outlet).publish('kb-test', .02)
            for _ in range(100):
                server.pull_sample()
                pub.poll_feedback()
                if workspace.latest: break
                time.sleep(.005)
            assert workspace.latest[0]['model'] == 'RM75'
            assert telemetry.fence_status['boxes'] == boxes
            assert [p['control_source'] for p in telemetry.snapshot()[0]] == ['kb-test']
        finally:
            pub.close()
        assert telemetry.fence_status is None and not telemetry.snapshot()[0] and workspace.latest is None
    finally:
        server.close_stream()
