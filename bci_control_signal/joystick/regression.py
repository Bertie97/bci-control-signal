"""Signed, normalized arm-space commands. Positive axes: forward, left, up."""
from ..spatial_input import velocity
from .gamepad_widget import GAMEPAD_FIELDS

AXES = ('dx', 'dy', 'dz', 'dtheta', 'dphi', 'droll')
MOTION_SPEED_SCALE = .5
BUTTONS = tuple(k for k in GAMEPAD_FIELDS if '_stick_' not in k and k not in ('idle', 'y', 'a'))
LABELS = AXES + BUTTONS + ('pad_present',)


class DroneRegression:
    labels = ('dx', 'dy', 'dz', 'idle', 'takeoff', 'land', 'yaw_left', 'yaw_right', 'pad_present')

    def sample(self, raw, pose, deadzone):
        def axis(pos, neg):
            value = raw.get(pos, 0.) - raw.get(neg, 0.)
            return value if abs(value) > deadzone else 0.
        xyz = velocity(axis('left_stick_up', 'left_stick_down'),
                       axis('left_stick_left', 'left_stick_right'),
                       axis('right_stick_up', 'right_stick_down'))
        yaw = axis('right_stick_left', 'right_stick_right')
        key = ('land' if raw.get('a') else 'takeoff' if raw.get('y') else
               'yaw_left' if yaw > 0 else 'yaw_right' if yaw < 0 else 'idle')
        return dict(zip(self.labels[:3], xyz), **{key: 1.})


class GamepadRegression:
    def __init__(self):
        self.neutral = None

    def sample(self, raw, pose, deadzone):
        if pose is None:
            self.neutral = None
        elif self.neutral is None:
            self.neutral = pose.inverted()

        def axis(positive, negative):
            value = raw.get(positive, 0.) - raw.get(negative, 0.)
            return value if abs(value) > deadzone else 0.

        pitch = axis('right_stick_down', 'right_stick_up')
        yaw = axis('right_stick_left', 'right_stick_right')
        z = (raw.get('y', 0.) - raw.get('a', 0.)
             if raw.get('y') or raw.get('a') else .4 * pitch)
        translation = velocity(axis('left_stick_up', 'left_stick_down'),
                               axis('left_stick_left', 'left_stick_right'), z)
        roll = 0.
        rotation = velocity(pitch, yaw)
        if not (pitch or yaw) and pose is not None:
            angles = (self.neutral * pose).toEulerAngles()

            def tilt(degrees):
                # A small neutral band absorbs IMU noise; full command at 45 degrees.
                amount = min(1., max(0., (abs(degrees) - 3.) / 42.))
                return amount if degrees >= 0 else -amount

            pitch, yaw, roll = tilt(angles.x()), tilt(angles.y()), tilt(angles.z())
            rotation = tuple(v * MOTION_SPEED_SCALE for v in velocity(pitch, yaw))
            roll *= MOTION_SPEED_SCALE
        values = dict(zip(AXES, translation + rotation + (roll,), strict=True))
        values.update((key, raw[key]) for key in BUTTONS if raw.get(key))
        return values
