"""Signed, normalized arm-space commands. Positive axes: forward, left, up."""
from ..spatial_input import velocity
from .gamepad_widget import GAMEPAD_FIELDS

AXES = ('dx', 'dy', 'dz', 'dtheta', 'dphi', 'dpsi')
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

    def sample(self, raw, pose, deadzone, motion_velocity=(0., 0., 0.), *, stick_z=False):
        if pose is None:
            self.neutral = None
        elif self.neutral is None:
            self.neutral = pose.inverted()

        def axis(positive, negative):
            value = raw.get(positive, 0.) - raw.get(negative, 0.)
            return value if abs(value) > deadzone else 0.

        pitch = 0. if stick_z else axis('right_stick_down', 'right_stick_up')
        yaw = axis('right_stick_left', 'right_stick_right')
        z = axis('y', 'a') if stick_z else raw.get('y', 0.) - raw.get('a', 0.)
        manual = (axis('left_stick_up', 'left_stick_down'),
                  axis('left_stick_left', 'left_stick_right'), z)
        translation = velocity(*manual) if stick_z else velocity(*(
            stick or imu for stick, imu in zip(manual, motion_velocity, strict=True)))
        roll = 0.
        if pose is not None:
            angles = (self.neutral * pose).toEulerAngles()

            def tilt(degrees):
                # A small neutral band absorbs IMU noise; full command at 45 degrees.
                amount = min(1., max(0., (abs(degrees) - 3.) / 42.))
                return amount if degrees >= 0 else -amount

            imu_pitch, imu_yaw = velocity(tilt(angles.x()), tilt(angles.y()))
            pitch = pitch or imu_pitch * MOTION_SPEED_SCALE
            if stick_z:
                # Fade out IMU yaw as the horizontal stick approaches half travel.
                yaw += (1. - min(1., abs(yaw) / .5)) * imu_yaw * MOTION_SPEED_SCALE
            else:
                yaw = yaw or imu_yaw * MOTION_SPEED_SCALE
            roll = tilt(angles.z()) * MOTION_SPEED_SCALE
        pitch, yaw = velocity(pitch, yaw)
        values = dict(zip(AXES, translation + (pitch, roll, yaw), strict=True))
        values.update((key, raw[key]) for key in BUTTONS if raw.get(key))
        return values
