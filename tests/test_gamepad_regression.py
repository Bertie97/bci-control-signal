import pytest
from PySide6.QtGui import QQuaternion

from bci_control_signal.joystick.regression import AXES, LABELS, GamepadRegression


def test_signed_translation_and_combined_z():
    mapper = GamepadRegression()
    sample = mapper.sample({'left_stick_up': .3, 'left_stick_right': .4,
                            'right_stick_up': .5, 'l1': 1}, None, .25)
    assert tuple(sample[k] for k in AXES) == pytest.approx((.3, -.4, -.2, -.5, 0, 0))
    assert sample['l1'] == 1
    assert not {'a','y','right_dx','left_dy'} & set(LABELS)
    for keys, z in (({'y': 1}, 1), ({'a': 1}, -1), ({'a': 1,'y': 1}, 0)):
        assert mapper.sample({'right_stick_down': .5, **keys}, None, .25)['dz'] == z


def test_attitude_handoff_and_reconnect():
    mapper = GamepadRegression()
    base = QQuaternion.fromEulerAngles(10, 20, 0)
    pose = base * QQuaternion.fromEulerAngles(-24, 0, 24)
    mapper.sample({}, base, .25)
    def axes(raw, pose):
        data = mapper.sample(raw, pose, .25)
        return data['dtheta'], data['dphi'], data['droll']
    assert axes({'right_stick_left': .24}, pose) == pytest.approx((-.25,0,.25), abs=1e-5)
    assert axes({'right_stick_right': .3}, pose) == pytest.approx((-.25,-.3,.25), abs=1e-5)
    assert axes({}, pose) == pytest.approx((-.25,0,.25), abs=1e-5)
    for sign in (1,-1):
        assert axes({}, base * QQuaternion.fromEulerAngles(0, sign*24, 0)) == pytest.approx((0,sign*.25,0), abs=1e-5)
        assert axes({}, base * QQuaternion.fromEulerAngles(0, 0, sign*24)) == pytest.approx((0,0,sign*.25), abs=1e-5)
        diagonal = sign * .5 / 2**.5
        assert axes({}, base * QQuaternion.fromEulerAngles(sign*60, sign*60, sign*60)) == pytest.approx(
            (diagonal, diagonal, sign*.5), abs=1e-5)
    assert axes({}, None) == (0,0,0)
    assert axes({}, pose) == (0,0,0)
