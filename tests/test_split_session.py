import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from bci_control_signal.sm_bridge import tls_runtime as rt
from bci_control_signal.sm_bridge.bridge import ActionMapping
from bci_control_signal.sm_bridge.classification import pack_vector
from bci_control_signal.sm_bridge.control_profiles import apply_profile


def test_publication_lifecycle_does_not_own_listener(monkeypatch):
    opens, commands = [], []
    class Writer:
        def close(self): pass
        async def wait_closed(self): pass

    async def connect(*args):
        opens.append(1)
        return None, Writer()

    async def session(reader, writer, role, name, udp, lease, receive, status):
        n = 0
        while True:
            n += 1
            data = pack_vector([0,1], {'classes':['idle','a']}, session=b'x'*16, sequence=n,
                               timestamp_us=time.time_ns()//1000, destination=role)
            receive(rt.Envelope.FromString(data))
            await asyncio.sleep(.01)

    class Channel:
        fields = ('IDLE','a')
        descriptions = {}
        def __init__(self, args): pass
        def send(self, cmd, **kwargs): commands.append(cmd)
        def close(self): commands.append('closed')

    monkeypatch.setattr(rt, '_open_input', connect)
    monkeypatch.setattr(rt, 'session', session)
    monkeypatch.setattr(rt, 'ArmChannel', Channel)
    svc = rt.SplitSession()
    args = SimpleNamespace(mapping=None)

    async def exercise():
        async def until(predicate):
            async with asyncio.timeout(2):
                while not predicate(): await asyncio.sleep(.01)

        cfg = rt.default_tls_config()
        stop = threading.Event()
        task = asyncio.create_task(rt.bridge(args, '', stop=stop, config=cfg, sources=svc))
        await until(lambda: commands)
        assert commands == ['IDLE'] and not opens
        stop.set(); await task
        listener = asyncio.create_task(svc.listen(args, '', lambda _: None))
        await until(svc.streams)
        stream, = svc.streams()
        svc.select(stream, [ActionMapping(k,'left',k) for k in stream.action_names])
        apply_profile(cfg, 'five')
        Channel.fields = ('IDLE', *cfg.policy_config['mode_actions'].values())
        with pytest.raises(ValueError, match='预设输入不匹配'):
            await rt.bridge(args, '', config=cfg, sources=svc)
        before = svc.preview[1]
        await until(lambda: svc.preview[1] > before)
        assert not listener.done() and len(opens) == 1 and svc.selection()[0] == stream
        stop.clear()
        task = asyncio.create_task(rt.bridge(args, '', stop=stop, config=rt.default_tls_config(), sources=svc))
        await until(lambda: svc.subscriber is not None)
        stop.set(); await task
        assert not listener.done() and commands[-1] == 'closed' and len(opens) == 1
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)

    try: svc.submit(exercise()).result(timeout=5)
    finally: svc.close()
