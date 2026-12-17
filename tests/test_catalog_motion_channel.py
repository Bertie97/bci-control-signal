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
