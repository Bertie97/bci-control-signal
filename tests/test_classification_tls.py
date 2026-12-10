import asyncio
import ssl
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import trustme

from bci_control_signal.sm_bridge.classification import decode_distribution, pack_vector
from bci_control_signal.sm_bridge.peripheral_v1_pb2 import Envelope
from bci_control_signal.sm_bridge.tls_runtime import bridge, default_tls_config
from bci_control_signal.terminal_bindings import terminal_client as kit

LABELS = 'idle|open_palm|fist|thumb|index_pinch|middle_pinch|ring_pinch|little_pinch'


def frame(values, classes, n=1, weights=False, **metadata):
    return pack_vector(values, dict(classes=classes, **metadata), session=b'x'*16,
                       sequence=n, timestamp_us=time.time_ns()//1000, destination=13, weights=weights)


def test_glove_descriptor_and_generic_weights():
    data = frame([0,0,1,0,0,0,0,0], LABELS, channel_count=8, channel_format='float32',
                 nominal_srate=50, window_ms='200', window_hop_ms='20', feature_layout_id='a',
                 source_id='emg_drone_probability:001', model_version='2')
    stream = Envelope.FromString(data).decoder.classification.stream
    assert list(stream.classes) == LABELS.split('|') and stream.window_ms == 200
    assert stream.extra['feature_layout_id'] == 'a'
    assert decode_distribution(data,13)[2]['fist'] == 1
    assert decode_distribution(frame([2,6], ['y','x'], weights=True),13)[2] == {'y':.25,'x':.75}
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
    qr = tmp_path/'arm.png'
    inlet = PairedInlet('127.0.0.1',0,qr,'arm_reach')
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
                for n in range(2,24):
                    await send(n,'fist|idle',[1,0]); await asyncio.sleep(.02)
                await asyncio.sleep(.35)
            finally:
                finished.set(); writer.close()
        srv=await asyncio.start_server(hub,'127.0.0.1',0,ssl=ctx)
        args=SimpleNamespace(certs=tmp_path,host='127.0.0.1',port=srv.sockets[0].getsockname()[1],
                             server_name='localhost',qr=qr,mapping=None)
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
