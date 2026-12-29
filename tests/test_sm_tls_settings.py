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


def wait_until(predicate, timeout_ms):
    from time import monotonic, sleep
    from PySide6.QtWidgets import QApplication

    deadline = monotonic() + timeout_ms / 1000
    while not predicate() and monotonic() < deadline:
        QApplication.processEvents()
        sleep(0.005)
    return predicate()


def test_manual_ip_probed_and_saved_over_discovered_item(monkeypatch, tmp_path):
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
        assert wait_until(lambda: box.currentData() == discovered.host, 1000)
        box.setEditText('192.0.2.9')
        assert box.currentData() == discovered.host
        assert wait_until(lambda: bool(calls), 1500)
        assert calls == ['192.0.2.9']
        dialog.findChild(QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(QDialog, 'exec', interact)
    opts, _ = qt_tls.configure(None, None, False, input_only=True)
    assert opts.host == '192.0.2.9'


def test_bridge_dialog_visible_during_probe_and_stable_on_retry(monkeypatch, tmp_path):
    from threading import Event
    from PySide6.QtWidgets import QDialog, QLabel
    from bci_control_signal.qt_ui import application
    from bci_control_signal.sm_bridge import qt_tls

    app = application()
    release = Event()
    calls = []
    def probe(cfg, timeout, *, keyboard_relay):
        assert release.wait(3)
        calls.append(cfg.host)
        return (True, '') if len(calls) > 1 else (False, ConnectionRefusedError('refused'))

    monkeypatch.setattr(qt_tls, 'probe_outputs', probe)
    monkeypatch.setattr(qt_tls, 'discover_upstream_tls_hosts', lambda **kw: release.wait(3) and [])
    previous = SimpleNamespace(host='', port=15215, server_name='', certs=tmp_path,
                               arm_host='test', arm_port=18765)

    def interact(dialog):
        dialog.show()
        app.processEvents()
        size = dialog.size()
        status = next(w for w in dialog.findChildren(QLabel) if '正在检测' in w.text())
        assert status.isVisible() and not calls
        release.set()
        assert wait_until(lambda: '下游不可达' in status.text(), 1000)
        assert dialog.size() == size
        assert wait_until(lambda: '证书认证成功' in status.text(), 2500)
        assert dialog.size() == size
        dialog.reject()
        return dialog.result()

    monkeypatch.setattr(QDialog, 'exec', interact)
    try:
        qt_tls.configure(None, (previous, ''), False)
    finally:
        release.set()
