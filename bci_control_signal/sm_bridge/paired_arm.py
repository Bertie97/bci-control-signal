"""Connect using only the one-time invitation from the physical arm endpoint."""
import json
import socket
import ssl
import struct
import time

from PIL import Image
from . import peripheral_v1_pb2 as wire


def read_invitation(path):
    import zxingcpp
    with Image.open(path) as image:
        result=zxingcpp.read_barcode(image,formats=zxingcpp.BarcodeFormat.QRCode)
    if result is None: raise ValueError('No pairing QR found')
    invite=json.loads(result.text)
    if invite['profile']!='ait-arm-pair/1' or invite['expires']<=time.time(): raise ValueError('Invalid or expired invitation')
    if len(bytes.fromhex(invite['token']))!=32: raise ValueError('Invalid invitation')
    return invite


class ArmChannel:
    def __init__(self, invitation):
        if invitation['expires']<=time.time(): raise ValueError('Invitation expired')
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); ctx.minimum_version=ssl.TLSVersion.TLSv1_3
        ctx.load_verify_locations(cadata=invitation['cert'])
        raw=socket.create_connection((invitation['host'],invitation['port']),timeout=3)
        try:
            self.sock=ctx.wrap_socket(raw,server_hostname='paired-arm.local')
            self.sock.sendall(bytes.fromhex(invitation['token'])); session=bytearray()
            while len(session)<16:
                part=self.sock.recv(16-len(session))
                if not part: raise ConnectionError('Pairing rejected')
                session.extend(part)
            self.session=bytes(session); self.seq=0
        except BaseException:
            getattr(self,'sock',raw).close(); raise

    def send(self, key):
        msg=wire.Envelope(timestamp=time.time_ns()//1000,type=6,send_to=[13]); msg.decoder.type=wire.Decoder.ARM_FIVE
        self.seq+=1; cmd=msg.decoder.arm_five; cmd.channel_session=self.session; cmd.sequence=self.seq; cmd.held=wire.ArmFive.Key.Value(key.upper())
        data=msg.SerializeToString(); self.sock.sendall(struct.pack('<I',len(data))+data)

    def close(self):
        try: self.send('IDLE')
        finally: self.sock.close()
