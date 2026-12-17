from bci_control_signal.joystick.dualsense import controls


def test_home_tap_survives_same_poll_release(monkeypatch):
    import os
    import struct
    from bci_control_signal.joystick.dualsense import HOME, Node

    node = Node.__new__(Node)
    node.fd, node.key_map, node.keys = 1, [HOME], {}
    events = [b''.join(struct.pack('=IhBB', 1, value, 1, 0) for value in (1, 0))]

    def read(fd, count):
        if events:
            return events.pop()
        raise BlockingIOError

    monkeypatch.setattr(os, 'read', read)
    assert node.poll() and not node.keys[HOME]
    assert not node.poll()


def test_rest_and_deadzone():
    assert controls({0: 258, 2: -32767, 5: -32767}, {}, .25) == {}


def test_simultaneous_inputs():
    assert controls({1: -32767, 3: 32767, 5: 32767, 16: -32767},
                    {304: 1, 305: 0, 0x224: 1, 0x225: 1}, .25) == {
        'a': 1., 'm1': 1., 'm2': 1., 'left_stick_up': 1.,
        'right_stick_right': 1., 'r2': 1., 'dpad_left': 1.,
    }
