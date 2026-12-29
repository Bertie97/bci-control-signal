import json
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

from bci_control_arm.actions import catalog
from bci_control_arm.arm_pki import load_local_pairing
from bci_control_arm.paired_input import PairedInlet
from bci_control_arm.protobuf_transport import ProtobufInputServer
from bci_control_signal.keyboard.protobuf_transport import ProtobufPublisher
from bci_control_signal.mtls import build_local_mtls_config
from bci_control_signal.sm_bridge.paired_arm import ArmChannel
from bci_control_signal.sm_bridge.control_profiles import apply_profile


@pytest.mark.parametrize('protocol,contract,error', [
    ('sm-pair/4', 'paired-classification-v1', None),
    ('sm-pair/4', '', '运动协议'),
    ('sm-pair/6', 'fenced-arm-v1', '机械臂.*围栏版本'),
])
def test_setup_only_reads_fields_even_with_publish_options(monkeypatch, protocol, contract, error):
    import io
    import struct
    from bci_control_signal.sm_bridge import paired_arm

    fields = {'IDLE': {'preview':'idle', 'catalog':{'motion_contract':contract}}, 'forward': {'preview':'forward'}}
    payload = json.dumps({'fields':fields} if protocol == 'sm-pair/6' else fields).encode()
    def connect(*args):
        stream = io.BytesIO(struct.pack('!I', len(payload)) + payload)
        return SimpleNamespace(selected_alpn_protocol=lambda: protocol, recv=stream.read, close=stream.close), bytes(16)
    monkeypatch.setattr(paired_arm, '_connect', connect)
    opts = SimpleNamespace(arm_host='localhost', arm_port=1, arm_ca='', arm_key='', arm_cert='',
                           arm_password='', discover_fields=True, require_fence_revision=True, require_motion_contract=True)
    assert paired_arm.SetupCatalog(opts).request('fields')['fields'] == fields
    if error:
        with pytest.raises(paired_arm.PairingError, match=error) as caught:
            ArmChannel(opts)
        if not contract:
            assert '机械臂' not in str(caught.value)
    else:
        ArmChannel(opts).sock.close()


def test_group_waits_for_every_ack_and_reports_secondary_failure():
    from bci_control_signal.sm_bridge.paired_arm import OutputGroup

    def peer(port):
        return SimpleNamespace(arm_port=port, arm_host='localhost', fields=('IDLE', 'action:test'),
                               descriptions={}, duplex=True, close=lambda: None)

    peers = [peer(1001), peer(1002)]
    replies = [[], []]
    for i, p in enumerate(peers):
        p.send = lambda *args, i=i, **kwargs: replies[i]
    group = OutputGroup(peers, lambda p: p)

    def tick(request, first=None, second=None):
        for i, status in enumerate((first, second)):
            replies[i] = [json.dumps(dict(event='atomic_status', request_id=request, status=status))] if status else []
        return [json.loads(raw) for raw in group.send('action:test', request_id=request)]

    try:
        assert tick('one', 'succeeded') == []
        assert [r['status'] for r in tick('one', second='succeeded')] == ['succeeded']
        assert tick('two', second='succeeded') == []
        rejected, = tick('three', 'succeeded', 'rejected')
        assert rejected['status'] == 'rejected' and 'localhost:1002' in rejected['message']
    finally:
        group.close()


def test_keyboard_multiport_rejected_before_connection():
    import asyncio
    from bci_control_signal.sm_bridge.tls_runtime import relay_keyboard
    from bci_control_signal.sm_bridge.tls_settings import validate_settings

    settings = dict(arm_port='18765/18775', keyboard_relay=True)
    with pytest.raises(ValueError, match='一个下游端口'):
        validate_settings(settings)
    with pytest.raises(ValueError, match='一个下游端口'):
        asyncio.run(relay_keyboard(SimpleNamespace(**settings), '', None, None))
    validate_settings(settings | dict(keyboard_relay=False))


@pytest.mark.parametrize('hands', [('right','right'), ('left','right'), ('right','left')])
def test_two_paired_outputs_receive_same_tick(tmp_path, hands):
    from bci_control_signal.sm_bridge.paired_arm import OutputGroup, peer_options
    identity = build_local_mtls_config(directory=tmp_path)
    servers = [PairedInlet('127.0.0.1', 0, local_pairing_dir=tmp_path, fence_revision=r*64, hand=hand)
               for r,hand in zip(('a', 'b'),hands,strict=True)]
    group = None
    try:
        options = SimpleNamespace(arm_host='127.0.0.1', arm_ca=identity.ca_path,
            arm_port='/'.join(str(s.listener.getsockname()[1]) for s in servers),
            arm_cert=identity.cert_path, arm_key=identity.key_path, arm_password='',
            discover_fields=True, require_motion_contract=True)
        group = OutputGroup(peer_options(options), ArmChannel)
        group.send('control:forward', manual_rates=[1., .1, 10.], source_id='multi-test')
        payloads = [json.loads(s.pull_sample()[0][0]) for s in servers]
        assert [p['hand'] for p in payloads] == list(hands)
        if hands == ('right','right'):
            assert payloads[0] == payloads[1] and payloads[0]['signal'] == 'forward'
        else:
            assert [p['signal'] for p in payloads] == ['forward' if h == 'right' else 'idle' for h in hands]
            group.send('control:forward', manual_rates=[1., .1, 10.], hand='left')
            assert [json.loads(s.pull_sample()[0][0])['signal'] for s in servers] == [
                'forward' if h == 'left' else 'idle' for h in hands]
    finally:
        try:
            if group: group.close()
        finally:
            for server in servers: server.close_stream()


def test_arm_without_fence_is_browsable_but_cannot_publish(tmp_path):
    from bci_control_signal.sm_bridge.paired_arm import PairingError
    identity = build_local_mtls_config(directory=tmp_path)
    server = PairedInlet('127.0.0.1', 0, local_pairing_dir=tmp_path)
    options = SimpleNamespace(arm_host='127.0.0.1', arm_port=server.listener.getsockname()[1],
                              arm_ca=identity.ca_path, arm_cert=identity.cert_path, arm_key=identity.key_path,
                              arm_password='', discover_fields=True)
    try:
        channel = ArmChannel(options)
        try:
            assert channel.fields and not channel.catalog_editor
        finally:
            channel.sock.close()
        options.require_motion_contract = True
        with pytest.raises(PairingError, match='围栏版本'):
            ArmChannel(options)
        assert server.pull_sample() == (None, None)
    finally:
        server.close_stream()


@pytest.mark.parametrize('profile', ['five', 'drone_regression', 'gamepad_classification'])
def test_drone_library_matches_live_mapping_choices(monkeypatch, profile):
    from PySide6.QtWidgets import QApplication, QDialog, QListWidget
    from bci_control_signal.sm_bridge import qt_gui
    from bci_control_signal.sm_bridge.tls_runtime import default_tls_config
    app = QApplication.instance() or QApplication([])
    cfg = default_tls_config()
    apply_profile(cfg, profile)
    window = qt_gui.BridgeGUI(cfg)
    lists = []
    def inspect(dialog):
        if isinstance(dialog, qt_gui.MappingDialog):
            lists.append([dialog.action.itemText(i) for i in range(1, dialog.action.count())])
        else:
            widget = dialog.findChild(QListWidget)
            lists.append([widget.item(i).text() for i in range(widget.count())])
        return 0
    monkeypatch.setattr(QDialog, 'exec', inspect)
    try:
        window.library.click()
        assert not lists and '外设未连接' in window.log.toPlainText()
        window.worker = object()
        window.live_sources = SimpleNamespace(fields=('IDLE','ascend','descend','drone_xyz'),
                                              catalog_editor=None, descriptions={'ascend':{'name':'上升'},
                                              'descend':{'name':'下降'}, 'drone_xyz':{'axes':['dx','dy','dz'], 'vector_size':3}})
        window.library.click()
        window.lists[1].setCurrentItem(window.lists[1].topLevelItem(0))
        window.edit_row(1, 'edit')
        assert lists == [['IDLE','上升 (ascend)','下降 (descend)','drone_xyz (dx, dy, dz)']] * 2
        window.live_sources = SimpleNamespace(fields=('IDLE','open_hand'), catalog_editor=None,
                                              descriptions={'open_hand':{'name':'张手'}})
        window.library.click()
        assert lists[-1] == ['IDLE','张手 (open_hand)']
    finally:
        window.worker = window.live_sources = None
        window.close()


def test_library_button_never_opens_pairing_dialog(monkeypatch):
    from PySide6.QtWidgets import QApplication
    from bci_control_signal.keyboard.qt_arm import Library
    from bci_control_signal.sm_bridge import qt_gui, qt_tls
    from bci_control_signal.sm_bridge.tls_runtime import default_tls_config
    app = QApplication.instance() or QApplication([])
    config = default_tls_config()
    apply_profile(config, 'five')
    window = qt_gui.BridgeGUI(config)
    monkeypatch.setattr(qt_tls, 'configure', lambda *a, **kw: pytest.fail('unexpected mTLS dialog'))
    opened = []
    def fetch(dialog, client):
        client.send('test request')
        opened.append(True)
    monkeypatch.setattr(Library, 'fetch', fetch)
    monkeypatch.setattr(Library, 'exec', lambda self: 0)
    monkeypatch.setattr(qt_gui.QDialog, 'exec', lambda self: qt_gui.QDialog.DialogCode.Accepted)
    try:
        window.library.click()
        assert not opened and 'TLS 证书' in window.log.toPlainText()
        window.worker = object()
        window.live_sources = SimpleNamespace(fields=('IDLE', 'forward'), catalog_replies={},
                                              descriptions={}, catalog_editor='arm-actions-v1')
        window.library.click()
        assert opened and window.live_sources.catalog_edit[1] == 'test request'
    finally:
        window.worker = window.live_sources = None
        window.close()


def test_setup_mapping_reads_arm_without_upstream_or_publishing(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from bci_control_signal.sm_bridge import qt_gui
    from bci_control_signal.sm_bridge.tls_runtime import default_tls_config
    app = QApplication.instance() or QApplication([])
    certs = tmp_path/'certs'
    identity = build_local_mtls_config(directory=certs)
    server = PairedInlet('127.0.0.1', 0, local_pairing_dir=certs, fence_revision='a'*64)
    config = default_tls_config()
    apply_profile(config, 'five')
    config.tls.update(arm_host='127.0.0.1', arm_port=server.listener.getsockname()[1],
                      arm_ca=str(identity.ca_path), arm_cert=str(identity.cert_path), arm_key=str(identity.key_path))
    window = qt_gui.BridgeGUI(config)
    observed = []
    def inspect(dialog):
        observed.append(dialog.action.findData('control:forward'))
        return 0
    monkeypatch.setattr(qt_gui.MappingDialog, 'exec', inspect)
    try:
        assert not window.worker and not window.protocol_catalog
        window.lists[1].setCurrentItem(window.lists[1].topLevelItem(0))
        window.edit_row(1, 'edit')
        assert observed and observed[0] >= 0
        assert server.pull_sample() == (None, None)
        assert window.arm_catalog_client().request('get')['revision']
    finally:
        window.close()
        server.close_stream()


@pytest.mark.parametrize('paired', [False, True])
def test_edit_and_conflict_on_one_authenticated_connection(tmp_path, monkeypatch, paired):
    path = tmp_path/'actions.json'
    monkeypatch.setattr(catalog, 'DEFAULT_PATH', path)
    certs = tmp_path/'certs'
    cfg = build_local_mtls_config(directory=certs)
    stop = threading.Event()
    feedback = []
    if paired:
        server = PairedInlet('127.0.0.1', 0, local_pairing_dir=certs, fence_revision='a'*64)
        client = ArmChannel(SimpleNamespace(arm_host=cfg.host, arm_port=server.listener.getsockname()[1],
                            arm_ca=cfg.ca_path, arm_cert=cfg.cert_path, arm_key=cfg.key_path,
                            arm_password='', discover_fields=True))
    else:
        from dataclasses import replace
        ctx, peer = load_local_pairing(certs)
        server = ProtobufInputServer(cfg.host, 0, ssl_context=ctx, peer_cert=peer)
        client = ProtobufPublisher(cfg.host, 0, mtls_config=replace(cfg, port=server.listener.getsockname()[1]))
        client.feedback = lambda raw: feedback.append(json.loads(raw)) if raw else None
        def pump():
            while not stop.wait(.001):
                assert server.pull_sample() == (None, None)
        thread = threading.Thread(target=pump)
        thread.start()

    def request(op, *, moving=False, **data):
        rid = uuid.uuid4().hex
        raw = json.dumps(dict(op=op, id=rid, **data))
        if paired:
            reply, = map(json.loads, client.send('control:forward' if moving else 'IDLE', catalog_edit=raw))
        else:
            client.push_sample([json.dumps(dict(task='arm_reach', source_id='test', sequence=1,
                phase='update', active=['forward'] if moving else [], signal='atomic', protocol_version=1, command='catalog',
                request_id=rid, primitive=dict(kind='catalog', target=raw)))])
            until = time.monotonic()+2
            while not feedback and time.monotonic() < until:
                client.poll_feedback()
                time.sleep(.002)
            reply = feedback.pop()
        assert reply['id'] == rid
        return reply

    try:
        old = request('get')['revision']
        sock = client.sock
        action = dict(id='test', name='test', steps=[dict(kind='control_command', command='gripper_open')])
        saved = request('put', revision=old, action=action, alias='action:test-new')
        assert catalog.load(path)['actions'] == [action]
        if paired:
            assert 'action:test-new' in saved['fields']
        assert 'error' in request('delete', revision=old, key='test')
        assert 'error' in request('delete', revision=saved['revision'], key='test', moving=True)
        renamed = request('alias', revision=saved['revision'], key='action:test', alias='action:renamed')
        assert renamed['catalog']['bridge_fields']['action:test'] == 'action:renamed'
        assert request('delete', revision=renamed['revision'], key='test')['catalog']['actions'] == []
        assert client.sock is sock
    finally:
        stop.set()
        if not paired:
            thread.join()
        client.close()
        server.close_stream()
