from math import sqrt

import pytest
from bci_control_signal.joystick.gyro_plot import Attitude


def test_calibration_requires_uninterrupted_rest_and_removes_yaw_bias():
    pose = Attitude()
    pose.start_calibration()
    for i in range(66):
        pose.update((0, 320 if i == 30 else 56, 0), (0, 8192, 0), i / 40)
    assert pose.calibration is not None
    for i in range(66, 300):
        pose.update((0, 56, 0), (0, 8192, 0), i / 40)
    assert pose.calibration is None
    assert pose.bias.y() == pytest.approx(3.5)
    assert pose.relative_rotation.toEulerAngles().length() < .01


def test_zero_keeps_gravity_alignment_and_tracks_relative_turns():
    from PySide6.QtGui import QQuaternion

    pose = Attitude()
    acc = (4096, 6800, -2000)
    pose.update((0, 0, 0), acc, 0)
    pose.zero()
    for i in range(1, 51):
        pose.update((0, 0, 0), acc, i / 50)
    assert pose.relative_rotation.toEulerAngles().length() < .01
    pose.rotation *= QQuaternion.fromEulerAngles(15, -24, 8)
    angles = pose.relative_rotation.toEulerAngles()
    assert (angles.x(), angles.y(), angles.z()) == pytest.approx((15, -24, 8), abs=.01)
    pose.zero()
    assert pose.relative_rotation.toEulerAngles().length() < .01


@pytest.mark.parametrize('axis,held_gravity', [
    (0, (0, sqrt(.75), -.5)),
    (1, (0, 1, 0)),
    (2, (.5, sqrt(.75), 0)),
])
def test_positive_turn_then_hold(axis, held_gravity):
    pose = Attitude()
    pose.update((0, 0, 0), (0, 8192, 0), 0)
    gyro = [0, 0, 0]
    gyro[axis] = 30 * 16
    for i in range(1, 51):
        pose.update(gyro, (0, 0, 0), i / 50)
    acc = tuple(round(g * 8192) for g in held_gravity)
    for i in range(51, 151):
        pose.update((0, 0, 0), acc, i / 50)
    expected = [0, 0, 0]
    expected[axis] = 30
    angles = pose.rotation.toEulerAngles()
    assert (angles.x(), angles.y(), angles.z()) == pytest.approx(expected, abs=.05)
