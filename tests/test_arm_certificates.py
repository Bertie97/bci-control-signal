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
