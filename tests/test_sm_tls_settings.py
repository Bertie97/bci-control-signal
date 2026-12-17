import json
from types import SimpleNamespace

import pytest

from bci_control_signal.sm_bridge import tls_runtime as runtime
from bci_control_signal.sm_bridge.tls_settings import snapshot


def test_export_and_headless_overrides(tmp_path, monkeypatch):
    cfg = runtime.default_tls_config()
    cfg.tls = snapshot(SimpleNamespace(host='upstream', certs='identity', arm_ca='ca.pem',
                       arm_cert='bridge.pem', arm_key='bridge.key', arm_password='not exported'))
    path = tmp_path / 'bridge.json'
    cfg.save(path)
    exported = tmp_path / 'pi.json'
    runtime.main(['--config', str(path), '--arm-host', 'arm.local', '--save-config', str(exported)])
    data = json.loads(exported.read_text())
    assert data['tls']['certs'] == str(tmp_path / 'identity')
    assert 'not exported' not in exported.read_text()
    assert data['policy_config'] == cfg.policy_config
    async def capture(args, password, *, config):
        assert (args.host, args.arm_host, args.port) == ('upstream','arm.local',12345)
        assert args.arm_key == tmp_path / 'bridge.key'
    monkeypatch.setattr(runtime,'bridge',capture)
    monkeypatch.setattr(runtime.getpass,'getpass',lambda prompt: '')
    runtime.main(['--config', str(exported), '--port', '12345'])


def test_missing_identity_is_reported_before_prompt():
    with pytest.raises(SystemExit) as err:
        runtime.main([])
    assert err.value.code == 2


def test_manual_ip_probed_and_saved_over_discovered_item(monkeypatch, tmp_path):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox
    from bci_control_signal.qt_ui import application
    from bci_control_signal.sm_bridge import qt_tls

    app = application()
    calls = []
    discovered = SimpleNamespace(host='192.0.2.1', port=15215, server_name='hub', via_mdns=True)
    monkeypatch.setattr(qt_tls, 'default_upstream_identity_dir', lambda: tmp_path)
    monkeypatch.setattr(qt_tls, 'discover_upstream_tls_hosts', lambda **kw: [discovered])
    monkeypatch.setattr(qt_tls, 'probe_upstream_mtls', lambda certs,host,*a,**kw: (calls.append(host) or True,''))

    def interact(dialog):
        box = next(b for b in dialog.findChildren(QComboBox) if b.isEditable())
        box.setEditText('192.0.2.9')
        assert box.currentData() == discovered.host
        QTest.qWait(850)
        assert calls == ['192.0.2.9']
        dialog.findChild(QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(QDialog, 'exec', interact)
    opts, _ = qt_tls.configure(None, None, False, input_only=True)
    assert opts.host == '192.0.2.9'
