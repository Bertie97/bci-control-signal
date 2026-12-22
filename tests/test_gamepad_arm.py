import json
import ssl
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from bci_control_arm.protobuf_transport import ProtobufInputServer
from bci_control_arm.realman import Lease

from bci_control_signal.joystick.arm_gamepad import arm_intent, layout_fields
from bci_control_signal.joystick.transport import ArmTLSConfig, GamepadArmTransport
from bci_control_signal.mtls import ensure_local_pairing


@pytest.mark.parametrize('mode,key,motion,grip', [
    ('ya', 'y', ('ascend',), None), ('ya', 'a', ('descend',), None),
    ('ya', 'b', ('j7_cw',), None), ('dpad', 'b', (), None),
    ('dpad', 'y', (), 'gripper_jog_close'), ('dpad', 'a', (), 'gripper_jog_open'),
    ('dpad', 'r1', ('ascend',), None), ('dpad', 'l1', ('descend',), None),
])
def test_layout_face_buttons(mode, key, motion, grip):
    assert arm_intent(layout_fields({key: 1}, mode)) == (motion, grip)


@pytest.mark.parametrize('key,motion', [
    ('left_stick_up','forward'), ('left_stick_down','backward'),
    ('left_stick_left','left'), ('left_stick_right','right'),
    ('right_stick_left','yaw_left'), ('right_stick_right','yaw_right'),
    ('x','j7_ccw'), ('b','j7_cw'), ('y','ascend'), ('a','descend'),
])
def test_single_motion(key, motion):
    assert arm_intent({key: 1}) == ((motion,), None)


def test_pitch_and_conflicts():
    assert arm_intent({'right_stick_up':1})[0] == ('flange_pitch_down','descend_40')
    assert arm_intent({'right_stick_down':1})[0] == ('flange_pitch_up','ascend_40')
    assert arm_intent({'dpad_up':1, 'm1':1}) == ((), None)
    assert arm_intent({'x':1, 'left_stick_up':1, 'l1':1, 'r1':1}) == ((), None)


def test_authenticated_loopback(tmp_path):
    bundle = ensure_local_pairing(tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(bundle['server_cert_path'], bundle['server_key_path'])
    ctx.load_verify_locations(cafile=bundle['ca_path'])
    ctx.verify_mode = ssl.CERT_REQUIRED
    server = ProtobufInputServer('127.0.0.1', 0, ssl_context=ctx)
    tx = GamepadArmTransport(ArmTLSConfig('127.0.0.1',server.listener.getsockname()[1],
                             bundle['ca_path'],bundle['cert_path'],bundle['key_path']))
    def publish():
        tx.send_session('update')
        for fields, plugged in [({'a':1},True), ({},True), ({'right_stick_up':1,'r2':1},True),
                                ({},False), ({'l1':1},True), ({},True), ({'l1':1},True),
                                ({'l1':1},True), ({},True), ({'r1':1},True)]:
            tx.update(fields, plugged, (50,.25,1000), None)
        tx.send_session('stop')
    packets = []
    lease = Lease()
    try:
        with ThreadPoolExecutor(1) as worker:
            sent = worker.submit(publish)
            end = time.monotonic()+4
            while time.monotonic() < end:
                raw, _ = server.pull_sample()
                if not raw:
                    time.sleep(.001)
                    continue
                lease.accept(raw[0],time.time(),time.monotonic())
                packet = json.loads(raw[0])
                packets.append((packet['signal'],packet['phase']))
                if packet['signal'] == 'flange_pitch_down':
                    assert set(lease.actions) == {'flange_pitch_down','descend_40'}
                if packets[-1] == ('control_session','stop'):
                    break
            sent.result()
        assert packets == [('control_session','update'), ('flange_pitch_down','update'),
            ('gripper_jog_close','start'), ('gripper_jog_close','stop'), ('idle','stop'),
            ('gripper_to_8900','start'), ('gripper_to_8900','stop'), ('gripper_to_0','start'),
            ('control_session','stop')]
        assert not lease.actions and not lease.gripper_held
    finally:
        tx.close()
        server.close_stream()
