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
    assert list(stream.classes) == LABELS.split('|') and stream.window_ms == 200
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


def test_authorized_tls_to_realman_lease(tmp_path, monkeypatch):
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
    inlet = PairedInlet('127.0.0.1',0,identity/'terminal.csr','arm_reach',public,state=tmp_path/'issuer')
    cfg = default_tls_config(); cfg.mappings[1].input_value = 'fist'
    finished = None

    async def run():
        nonlocal finished
        finished = asyncio.Event(); seen = []
        async def hub(reader, writer):
            try:
                async def send(n, labels, values):
                    await kit.send_message(writer, Envelope.FromString(frame(values,labels,n)))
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
                for n in range(2,24):
                    await send(n,'fist|idle',[1,0]); await asyncio.sleep(.02)
                await asyncio.sleep(.35)
            finally:
                finished.set(); writer.close()
        srv=await asyncio.start_server(hub,'127.0.0.1',0,ssl=ctx)
        args=SimpleNamespace(certs=tmp_path,host='127.0.0.1',port=srv.sockets[0].getsockname()[1],
                             server_name='localhost',mapping=None,arm_host='127.0.0.1',arm_port=inlet.listener.getsockname()[1],
                             arm_cert=public/'sm-bridge.crt',arm_ca=public/'arm-ca.crt',arm_key=identity/'terminal.key',arm_password='local')
        lease=Lease(); stop=asyncio.Event()
        task=asyncio.create_task(bridge(args,None,stop=stop,config=cfg))
        try:
            while not finished.is_set() and not task.done():
                sample,stamp=inlet.pull_sample()
                if sample:
                    now=time.monotonic(); lease.accept(sample[0],time.time(),now)
                    seen.append(lease.current(now))
                await asyncio.sleep(.005)
            stop.set()
            try: await task
            except asyncio.IncompleteReadError: pass
            assert seen[0] == seen[-1] == () and ('tool_forward',) in seen
        finally:
            srv.close(); await srv.wait_closed()
    try: asyncio.run(asyncio.wait_for(run(),8))
    finally: inlet.close_stream()
