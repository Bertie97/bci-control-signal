import asyncio
import socket
from types import SimpleNamespace

from bci_control_signal.sm_bridge import tls_runtime as rt
from bci_control_signal.terminal_bindings import terminal_client as kit


def test_listener_answers_clock_and_each_heartbeat(monkeypatch):
    async def run():
        loop = asyncio.get_running_loop()
        accepted = loop.create_future()
        server = await asyncio.start_server(lambda r,w: accepted.set_result((r,w)), '127.0.0.1', 0)
        async def connect(*args):
            return await asyncio.open_connection('127.0.0.1', server.sockets[0].getsockname()[1])
        monkeypatch.setattr(rt, '_open_input', connect)
        with socket.socket(type=socket.SOCK_DGRAM) as reserve:
            reserve.bind(('127.0.0.1', 0))
            port = reserve.getsockname()[1]
        svc = rt.SplitSession()
        ready = asyncio.Event()
        future = svc.submit(svc.listen(SimpleNamespace(clock_port=port), '',
            lambda text: loop.call_soon_threadsafe(ready.set) if 'UDP 校时监听' in text else None))
        try:
            reader, writer = await accepted
            msg = kit.dm.DataMessage(send_from=kit.node.NODE_DATAHUB, type=kit.dm.MSG_CLIENT_AUTHORIZATION)
            a = msg.client_authorization
            a.type, a.status = kit.auth.CLIENT_AUTHORIZATION_STATUS, kit.auth.CLIENT_AUTHORIZATION_STATUS_ALLOWED
            a.key.role, a.connection_id = kit.node.NODE_ROBOTARM, bytes(range(16))
            await kit.send_message(writer, msg)
            await ready.wait()
            with socket.socket(type=socket.SOCK_DGRAM) as probe:
                probe.setblocking(False)
                role = str(a.key.role).encode()
                for n in range(5):
                    query = [f'{n:032x}'.encode(), b'2'*32, role, str(100+n).encode()]
                    await loop.sock_sendto(probe, b' '.join([b'AIT-SYSTIME/2 Q', *query]), ('127.0.0.1',port))
                    reply = (await loop.sock_recv(probe, 512)).split()
                    assert reply[:5] == [b'AIT-SYSTIME/2', b'R', *query[:3]]
                    assert reply[6] == query[3] and int(reply[8]) >= int(reply[7]) > 0
                    assert reply[10] == a.connection_id.hex().encode()
            ping = kit.dm.DataMessage(send_from=kit.node.NODE_DATAHUB, type=kit.dm.MSG_HEARTBEAT)
            ping.heartbeat.ping = True
            for _ in range(2):
                await kit.send_message(writer, ping)
                pong = await kit.read_message(reader)
                assert pong.heartbeat.pong and list(pong.send_to) == [kit.node.NODE_DATAHUB]
                assert pong.source_clock_epoch.hex().encode() == reply[5]
            writer.close(); await writer.wait_closed()
        finally:
            future.cancel(); svc.close()
            server.close(); await server.wait_closed()
    asyncio.run(asyncio.wait_for(run(), 5))
