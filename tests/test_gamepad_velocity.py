from types import SimpleNamespace

import pytest
from PySide6.QtGui import QQuaternion, QVector3D

from bci_control_signal.joystick.gyro_plot import Attitude, MotionPosition
from bci_control_signal.joystick.regression import GamepadRegression


@pytest.mark.parametrize('angles', [(34, 0, -48), (-60, 20, 77), (0, 0, 180)])
def test_tilted_rest_stays_still_across_attitude_zero(angles):
    acc = QQuaternion.fromEulerAngles(*angles).inverted().rotatedVector(QVector3D(0, 7627, 0))
    readings = tuple(round(v) for v in acc.toTuple())
    attitude, estimator = Attitude(), MotionPosition()
    attitude.start_calibration()
    for i in range(240):
        attitude.update((0, 0, 0), readings, i / 40)
        if i == 100:
            attitude.start_calibration()
        if attitude.calibration is not None:
            continue
        assert attitude.gravity_world.length() == pytest.approx(7627, abs=1)
        estimator.update(attitude.rotation, readings, i / 40, attitude.gravity_world, (0, 0, 0))
        assert estimator.position.isNull() and estimator.command == (0., 0., 0.)
    assert attitude.calibration is None


def test_world_integration_rest_and_gap():
    pose = QQuaternion.fromEulerAngles(17, 34, -20)
    estimator = MotionPosition()

    def sample(now, linear):
        body = pose.inverted().rotatedVector((QVector3D(0, 9.80665, 0) + linear) * (8192 / 9.80665))
        estimator.update(pose, body.toTuple(), now, QVector3D(0, 8192, 0), (0, 0, 0))

    sample(0, QVector3D())
    sample(.1, QVector3D(1, 2, 3))
    sample(.15, QVector3D(1, 2, 3))
    assert estimator.position.toTuple() == pytest.approx(
        (-.0091406256, -.003046876, .00609374), abs=1e-5)
    sample(.32, QVector3D())
    assert estimator.speed.isNull() and estimator.command != (0, 0, 0)
    sample(.9, QVector3D(1, 2, 3))
    assert estimator.position.isNull() and estimator.command == (0, 0, 0)


def test_move_hold_and_return():
    estimator = MotionPosition()
    gravity = QVector3D(0, 7627, 0)
    now = 0.
    def advance(acceleration, count):
        nonlocal now
        for _ in range(count):
            now += .02
            estimator.update(QQuaternion(), (0, 7627, -acceleration * 7627 / 9.80665), now, gravity, (0, 0, 160))
    advance(0, 1)
    advance(2, 10)
    advance(-2, 10)
    advance(0, 100)
    assert estimator.position.x() == pytest.approx(.08)
    assert estimator.command == pytest.approx((.07/.24, 0, 0), abs=1e-6)
    advance(-2, 10)
    advance(2, 10)
    advance(0, 20)
    assert estimator.position.length() < 1e-4
    assert estimator.command == (0, 0, 0)


def test_segment_corrects_terminal_velocity_error():
    estimator = MotionPosition('segment')
    gravity = QVector3D(0, 8192, 0)
    # A true 8 cm rest-to-rest gesture with a 0.2 m/s² measurement error.
    for i, acceleration in enumerate([0] + [2.2]*10 + [-1.8]*10 + [0]*20):
        acc = (0, 8192, -acceleration * 8192 / 9.80665)
        estimator.update(QQuaternion(), acc, i*.02, gravity)
    assert estimator.position.x() == pytest.approx(.08, abs=1e-5)
    assert estimator.speed.isNull()


def test_independent_motion_switches(monkeypatch):
    from bci_control_signal.joystick import qt_gui as gui
    app = gui.application()
    window = gui.JoystickWindow(SimpleNamespace(gamepad=True))
    clock = [1.]
    axes = dict(enumerate((0, 8192, 0, 0, 0, 0)))
    monkeypatch.setattr(gui.time, 'monotonic', lambda: clock[0])
    def poll(deadzone):
        window._usb.motion = (SimpleNamespace(axes=axes, last_axis_at=clock[0])
                              if window._usb.motion_enabled else None)
        return {}
    monkeypatch.setattr(window._usb, 'poll', poll)
    source = SimpleNamespace(regression=True, update_fields=lambda values: outputs.update(values), tls_error='')
    outputs = {}
    monkeypatch.setattr(gui, 'publication_status', lambda source: '')
    window._manual_source = source
    window._regression = GamepadRegression()
    try:
        window.motion_algorithm.setCurrentIndex(1)
        assert window.motion_position.algorithm == 'segment'
        window.motion_algorithm.setCurrentIndex(0)
        assert window.motion_position.algorithm == 'basic_double'
        window.speed_switch.setChecked(True)
        axes.update({1: 9200, 4: 640})
        for _ in range(20):
            clock[0] += .1
            window._tick()
            assert all(outputs[k] == 0 for k in ('dx', 'dy', 'dz', 'dtheta', 'dphi', 'droll'))
        axes.update({1: 8192, 4: 0})
        for _ in range(17):
            clock[0] += .1
            window._tick()
        assert window.zero_attitude_btn.isEnabled()
        assert window.gyro_plot.pose.relative_rotation.toEulerAngles().length() < .01
        for attitude, speed in ((True, False), (True, True), (False, True), (False, False)):
            axes.update({1: 8192, 4: 0})
            window.motion_switch.setChecked(attitude)
            # Fake motion nodes have no Linux descriptor to close.
            if not attitude and not speed:
                window._usb.motion = None
            window.speed_switch.setChecked(speed)
            window._tick()
            axes.update({1: 9200, 4: 640})
            for _ in range(3):
                clock[0] += .1
                window._tick()
            assert (outputs['dz'] > 0) == speed
            assert (outputs['dphi'] > 0) == attitude
            assert window.velocity_plot.xyz[2] == outputs['dz']
            if speed:
                assert not window.velocity_plot.grab().isNull()
    finally:
        window._manual_source = window._usb.motion = None
        window.close()
