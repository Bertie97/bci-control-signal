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
    inlet = PairedInlet('127.0.0.1',0,request,'arm_reach',public,state=state)
    assert cert.read_bytes() == pem
    args = SimpleNamespace(arm_ca=public/'arm-ca.crt',arm_key=other/'terminal.key',arm_cert=png,
                           arm_host='127.0.0.1',arm_port=inlet.listener.getsockname()[1],arm_password='pass')
    try:
        with pytest.raises(ssl.SSLError): ArmChannel(args)
        arm_pki.provision(other/'terminal.csr', other, tmp_path/'other-arm')
        args.arm_key, args.arm_ca = sm/'terminal.key', other/'arm-ca.crt'
        with pytest.raises(ssl.SSLCertVerificationError): ArmChannel(args)
        args.arm_ca = public/'arm-ca.crt'
        channel = ArmChannel(args); channel.close()
    finally:
        inlet.close_stream()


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
        finally:
            pub.close()
    finally:
        server.close_stream()
