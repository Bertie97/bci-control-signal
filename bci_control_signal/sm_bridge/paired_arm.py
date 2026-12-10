"""Authenticate the arm and present the locally held SM client identity."""
from collections.abc import Mapping
from pathlib import Path
import tempfile
from cryptography import x509
import math
import socket
import ssl
import struct
import time

from PIL import Image
from ..terminal_bindings import node_pb2 as node
from . import peripheral_v1_pb2 as wire

ARM_ACTION_NAMES = ('IDLE', 'W', 'A', 'S', 'D', 'R')


def read_certificate(path):
    path = Path(path)
    if path.suffix.lower() in {'.png', '.jpg', '.jpeg'}:
        import zxingcpp
        with Image.open(path) as image:
            codes = zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)
        if len(codes) != 1:
            raise ValueError('Expected one certificate QR code')
        pem = codes[0].bytes
    else:
        pem = path.read_bytes()
    if not pem.startswith(b'-----BEGIN CERTIFICATE-----') or pem.count(b'-----END CERTIFICATE-----') != 1 or not pem.rstrip().endswith(b'-----END CERTIFICATE-----'):
        raise ValueError('Expected a single PEM certificate')
    x509.load_pem_x509_certificate(pem)
    return pem


class ArmChannel:
    def __init__(self, args):
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); ctx.minimum_version=ssl.TLSVersion.TLSv1_3
        ctx.load_verify_locations(cafile=str(args.arm_ca))
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory)/'sm.crt'
            cert.write_bytes(read_certificate(args.arm_cert))
            ctx.load_cert_chain(cert, args.arm_key, password=lambda: args.arm_password or '')
        raw=socket.create_connection((args.arm_host,args.arm_port),timeout=3)
        try:
            self.sock=ctx.wrap_socket(raw,server_hostname='paired-arm.local')
            session=bytearray()
            while len(session)<16:
                part=self.sock.recv(16-len(session))
                if not part: raise ConnectionError('Pairing rejected')
                session.extend(part)
            self.session=bytes(session); self.seq=0
        except BaseException:
            getattr(self,'sock',raw).close(); raise

    def send(self, command):
        if isinstance(command, Mapping):
            raw = []
            for name in ARM_ACTION_NAMES:
                val = float(command.get(name, command.get(name.lower(), 0.0)))
                if not math.isfinite(val) or val < 0.0:
                    raise ValueError(f'invalid action probability for {name}: {val!r}')
                raw.append(val)
            total = sum(raw)
            probs = [v / total for v in raw] if total > 0.0 else [1.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        else:
            key = str(command).upper()
            if key not in ARM_ACTION_NAMES:
                raise ValueError(f'unsupported arm action: {command!r}')
            probs = [1.0 if name == key else 0.0 for name in ARM_ACTION_NAMES]
        msg=wire.Envelope(timestamp=time.time_ns()//1000,send_from=node.NODE_DECODER,send_to=[node.NODE_ROBOTARM],type=6)
        msg.decoder.type=wire.DEC_CONTROL_CLASSIFICATION
        self.seq+=1
        sample=msg.decoder.classification
        sample.stream_session=self.session; sample.sequence=self.seq; sample.scale=wire.Classification.PROBABILITY
        sample.action_names.extend(ARM_ACTION_NAMES)
        for label, value in zip(ARM_ACTION_NAMES, probs, strict=True):
            sample.scores.add(label=label, value=value)
        data=msg.SerializeToString(); self.sock.sendall(struct.pack('<I',len(data))+data)

    def close(self):
        try: self.send('IDLE')
        finally: self.sock.close()
