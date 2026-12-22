"""Read USB and Bluetooth DualSense joydev nodes without grabbing the device."""
import os
import struct
import time
from pathlib import Path


HOME = 316
BUSES = {'0003': 'USB', '0005': '蓝牙'}
KEYS = {304: 'a', 305: 'b', 307: 'y', 308: 'x', 310: 'l1', 311: 'r1',
        314: 'menu_left', 315: 'menu_right', HOME: 'home', 317: 'l3', 318: 'r3',
        0x224: 'm1', 0x225: 'm2'}


class Node:
    def __init__(self, path):
        import fcntl
        self.path = path
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            self.axis_map = fcntl.ioctl(self.fd, 0x80406a32, bytes(64))
            self.key_map = struct.unpack('=512H', fcntl.ioctl(self.fd, 0x84006a34, bytes(1024)))
        except OSError:
            os.close(self.fd)
            raise
        self.axes = {}
        self.last_axis_at = None
        self.keys = {}

    def poll(self):
        home_pressed = False
        for _ in range(8):
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                break
            if not data:
                raise OSError('Controller disconnected')
            for _, value, kind, index in struct.iter_unpack('=IhBB', data):
                if kind & 0x7f == 2:
                    self.axes[self.axis_map[index]] = value
                    self.last_axis_at = time.monotonic()
                elif kind & 0x7f == 1:
                    code = self.key_map[index]
                    self.keys[code] = value
                    if code == HOME and value:
                        home_pressed = True
        return home_pressed


def controls(axes, keys, deadzone):
    values = {KEYS[k]: 1. for k, v in keys.items() if v and k in KEYS}
    for code, prefix, neg, pos in ((0,'left_stick_','left','right'), (1,'left_stick_','up','down'),
                                   (3,'right_stick_','left','right'), (4,'right_stick_','up','down'),
                                   (16,'dpad_','left','right'), (17,'dpad_','up','down')):
        value = axes.get(code, 0) / 32767
        if abs(value) > deadzone:
            values[prefix + (neg if value < 0 else pos)] = min(1., abs(value))
    for code, name in ((2,'l2'), (5,'r2')):
        value = (axes.get(code, -32767) + 32767) / 65534
        if value > 0:
            values[name] = value
    return values


class DualSense:
    def __init__(self):
        self.pad = self.motion = None
        self.motion_enabled = True
        self.next_scan = 0.
        self.connection = None
        self.status = '等待 USB 或蓝牙 DualSense'

    def discover(self):
        devices = {}
        for js in sorted(Path('/sys/class/input').glob('js*')):
            dev = (js / 'device').resolve()
            hid = dev.parent.parent
            identity = hid.name.upper().partition('.')[0].split(':')
            if (len(identity) != 3 or identity[0] not in BUSES or identity[1] != '054C'
                    or identity[2] not in ('0CE6', '0DF2')):
                continue
            name = (dev / 'name').read_text().strip()
            role = 'motion' if name.endswith('Motion Sensors') else 'pad'
            devices.setdefault(hid, {})[role] = Path('/dev/input') / js.name
        for hid, nodes in devices.items():
            if 'pad' not in nodes or (self.pad and self.pad.path != nodes['pad']):
                continue
            if not self.pad:
                self.pad = Node(nodes['pad'])
                self.connection = BUSES[hid.name[:4]]
            if self.motion_enabled and 'motion' in nodes and not self.motion:
                self.motion = Node(nodes['motion'])
            break

    def poll(self, deadzone):
        now = time.monotonic()
        if (not self.pad or (self.motion_enabled and not self.motion)) and now >= self.next_scan:
            self.next_scan = now + 1
            try:
                self.discover()
            except OSError as exc:
                self.status = str(exc)
        if self.pad:
            home_pressed = False
            try:
                home_pressed = self.pad.poll()
                if self.motion:
                    self.motion.poll()
            except OSError:
                self.status = f'{self.connection} 手柄已断开'
                self.close()
                return {'home': 1.} if home_pressed else {}
            grips = [KEYS[k].upper() for k in (0x224, 0x225) if k in self.pad.key_map]
            self.status = f'DualSense {self.connection} · {self.pad.path.name} · ' + (' / '.join(grips) or '无独立 M1/M2 信号')
            values = controls(self.pad.axes, self.pad.keys, deadzone)
            if home_pressed:
                values['home'] = 1.
            return values
        return {}

    def set_motion_enabled(self, enabled):
        self.motion_enabled = enabled
        if not enabled and self.motion:
            os.close(self.motion.fd)
            self.motion = None
        self.next_scan = 0.

    def reconnect(self):
        self.close()
        self.next_scan = 0.
        self.status = '等待 USB 或蓝牙 DualSense'

    def close(self):
        for node in (self.pad, self.motion):
            if node:
                os.close(node.fd)
        self.pad = self.motion = None
        self.connection = None
