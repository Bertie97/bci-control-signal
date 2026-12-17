"""Command-line DataHub client. Decoder output is for observation only."""

import argparse
import asyncio
import getpass
import socket
import ssl
import struct
import sys
import uuid
from contextlib import suppress
from pathlib import Path

from google.protobuf.message import DecodeError

from .clock_sync import Clock, ClockResponder
from . import client_authorization_pb2 as auth, connection_pb2 as conn
from . import data_message_pb2 as dm, decoder_pb2 as dec, effector_pb2 as eff, node_pb2 as node


ROLES = {"exoskeleton": (node.NODE_EXOSKELETON, 15214), "robotarm": (node.NODE_ROBOTARM, 15215)}
MAX_FRAME = 16 * 1024 * 1024


def enum_name(enum, value):
    try:
        return enum.Name(value)
    except ValueError:
        return str(value)


async def read_message(reader):
    size, = struct.unpack("<I", await reader.readexactly(4))
    if size > MAX_FRAME:
        raise ValueError(f"Frame too large: {size} bytes")
    return dm.DataMessage.FromString(await reader.readexactly(size))


async def send_message(writer, message):
    data = message.SerializeToString()
    if len(data) > MAX_FRAME:
        raise ValueError("Outbound frame too large")
    writer.write(struct.pack("<I", len(data)) + data)
    await writer.drain()


def envelope(clock, role, destination, kind):
    wall, _, epoch = clock.capture()
    return dm.DataMessage(timestamp=wall, source_clock_epoch=epoch, send_from=role,
                          send_to=[destination], type=kind)


async def renew_observer_lease(writer, clock, role):
    """Request headless bench outputs while both Console and Decoder are online."""
    session_id = uuid.uuid4().bytes
    sequence = 0
    while True:
        sequence += 1
        message = envelope(clock, role, node.NODE_DECODER, dm.MSG_DECODER)
        message.decoder.type = dec.DEC_INPUT_LEASE
        lease = message.decoder.input_lease
        lease.session = session_id
        lease.sequence = sequence
        lease.display = False
        await send_message(writer, message)
        await asyncio.sleep(0.1)


def observe_decoder(message):
    decoder = message.decoder
    if decoder.type == dec.DEC_EFFECTOR_STATUS and decoder.HasField("effector_status"):
        status = decoder.effector_status
        print(f"DEC_EFFECTOR_STATUS {enum_name(eff.Effector, status.type)} seq={status.output_sequence}",
              end=" ")
        if status.type == eff.EFF_GAMEPADLITE:
            print(f"edges={status.gamepadlite:#x} held={status.gamepad_down:#x}")
        else:
            print()
    else:
        print(f"MSG_DECODER {enum_name(dec.DecMsgType, decoder.type)}")


async def session(reader, writer, role, display_name, udp_port, bench_lease, on_decoder=None, on_status=None):
    clock = Clock()
    peer_ip = writer.get_extra_info("peername")[0]
    udp = None
    lease_task = None
    allowed = console_online = False
    try:
        while True:
            # A pending approval can spend time both queued and on screen.
            message = await asyncio.wait_for(read_message(reader), timeout=10 if allowed else 200)
            hub = message.send_from == node.NODE_DATAHUB
            if hub and message.type == dm.MSG_HEARTBEAT and message.heartbeat.ping:
                pong = envelope(clock, role, node.NODE_DATAHUB, dm.MSG_HEARTBEAT)
                pong.heartbeat.pong = True
                await send_message(writer, pong)
            elif hub and message.type == dm.MSG_CLIENT_AUTHORIZATION:
                a = message.client_authorization
                if a.type != auth.CLIENT_AUTHORIZATION_STATUS:
                    continue
                label = enum_name(auth.ClientAuthorizationStatus, a.status)
                print(label)
                if not allowed and a.status in (auth.CLIENT_AUTHORIZATION_STATUS_PENDING,
                                                auth.CLIENT_AUTHORIZATION_STATUS_DISPLAYING):
                    if on_status: on_status(label)
                    continue
                if a.status != auth.CLIENT_AUTHORIZATION_STATUS_ALLOWED:
                    raise PermissionError(f"Authorization ended: {label}, retry_after_seconds={a.retry_after_seconds}")
                if a.key.role != role:
                    raise ValueError("Authorized role differs from --role. Check the target port.")
                allowed = True
                if on_status: on_status('authorized')
                if udp_port and udp is None and a.connection_id:
                    if len(a.connection_id) != 16:
                        raise ValueError("Clock sync requires a 16-byte connection ID")
                    udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                        lambda: ClockResponder(clock, peer_ip, role, a.connection_id),
                        local_addr=("0.0.0.0", udp_port))
                    print(f"Clock responder listening on UDP {udp_port}")
                    if on_status: on_status(f'UDP 校时监听：{udp_port}')
                elif udp_port and not a.connection_id and on_status:
                    on_status('上游未提供 connection_id，跳过 UDP 校时')
            elif hub and message.type == dm.MSG_CONNECTION:
                connection = message.connection
                if connection.type == conn.CONN_DISCONNECT and connection.disconnect:
                    print("DataHub disconnected this session.")
                    return
                if allowed and connection.type == conn.CONN_IS_CONNECTED:
                    online = node.NODE_CONSOLE in connection.is_connected
                    names = [enum_name(node.Node, n) for n in connection.is_connected]
                    print("Online:", ", ".join(names))
                    if online and not console_online:
                        announce = envelope(clock, role, node.NODE_CONSOLE, dm.MSG_CONNECTION)
                        announce.connection.type = conn.CONN_DEVICE_NAME
                        announce.connection.device_name = display_name
                        await send_message(writer, announce)
                        print(f"Sent device name: {display_name}")
                    console_online = online
                    decoder_online = node.NODE_DECODER in connection.is_connected
                    if bench_lease and online and decoder_online and lease_task is None:
                        lease_task = asyncio.create_task(renew_observer_lease(writer, clock, role))
                    elif lease_task and not (online and decoder_online):
                        lease_task.cancel()
                        with suppress(asyncio.CancelledError):
                            await lease_task
                        lease_task = None
            elif (allowed and message.type == dm.MSG_DECODER and message.send_from == node.NODE_DECODER
                  and role in message.send_to and message.HasField("decoder")):
                if on_decoder is None:
                    observe_decoder(message)
                else:
                    on_decoder(message)
    finally:
        if udp:
            udp.close()
        if lease_task:
            lease_task.cancel()
            with suppress(asyncio.CancelledError):
                await lease_task


async def connect(args):
    role, default_port = ROLES[args.role]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.hostname_checks_common_name = False  # Use the server's DNS SAN.
    ctx.load_verify_locations(cafile=str(args.certs / "rootCA.crt"))
    ctx.load_cert_chain(args.certs / "terminal.crt", args.certs / "terminal.key",
                        password=lambda: getpass.getpass("Terminal key password: "))
    reader, writer = await asyncio.wait_for(asyncio.open_connection(
        args.host, args.port or default_port, family=socket.AF_INET, ssl=ctx,
        server_hostname=args.server_name, ssl_handshake_timeout=10), timeout=15)
    try:
        print(f"TLS established ({writer.get_extra_info('ssl_object').version()}). Waiting for authorization.")
        await session(reader, writer, role, args.name, args.clock_port, args.bench_lease)
    finally:
        writer.close()
        # A host that has already closed TCP may not acknowledge TLS shutdown.
        # Preserve the authorization or protocol result in that case.
        with suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), timeout=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", required=True, choices=ROLES)
    parser.add_argument("--host", required=True, help="Reachable IPv4 address or hostname")
    parser.add_argument("--server-name", required=True, help="Expected DNS SAN of the host certificate")
    parser.add_argument("--name", required=True, help="Human-readable terminal name")
    parser.add_argument("--certs", required=True, type=Path, help="Directory containing the terminal credentials")
    parser.add_argument("--port", type=int, help="Override the role's default TCP port")
    parser.add_argument("--clock-port", type=int, help="Enable UDP calibration on the configured Clients port")
    parser.add_argument("--bench-lease", action="store_true", help="Send input leases for a PseudoDecoder bench")
    args = parser.parse_args()
    for port in (args.port, args.clock_port):
        if port is not None and not 1 <= port <= 65535:
            parser.error("Port must be in 1..65535")
    try:
        asyncio.run(connect(args))
    except KeyboardInterrupt:
        pass
    except asyncio.IncompleteReadError:
        parser.exit(1, "Connection closed by peer.\n")
    except TimeoutError:
        parser.exit(1, "Connection, authorization or heartbeat timed out.\n")
    except (OSError, ValueError, DecodeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
