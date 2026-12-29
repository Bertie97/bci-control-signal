"""Digital arm intent after the physical gamepad dead zone."""


# Translate physical controls into the existing arm protocol's button slots.
LAYOUTS = {
    'ya': {},
    'dpad': {'dpad_up': 'y', 'dpad_down': 'a', 'r1': 'y', 'l1': 'a',
             'l2': 'x', 'r2': 'b',
             'y': 'r2', 'a': 'l2', 'b': None, 'x': None},
    'stick_z': {'right_stick_up': 'y', 'right_stick_down': 'a',
                'y': 'r2', 'a': 'l2', 'l2': 'x', 'r2': 'b', 'x': None, 'b': None,
                'l1': None, 'r1': None, 'dpad_up': None, 'dpad_down': None},
}


def layout_fields(raw, mode):
    mapping = LAYOUTS[mode]
    fields = {}
    for key, value in raw.items():
        target = mapping.get(key, key)
        if mode in ('dpad', 'stick_z') and key in ('l2', 'r2'):
            if value <= .05:
                continue
            value = 1.
        if target:
            fields[target] = value
    return fields


def arm_intent(fields):
    motion = []
    for a, b, positive, negative in (
        ('left_stick_up', 'left_stick_down', 'forward', 'backward'),
        ('left_stick_left', 'left_stick_right', 'left', 'right'),
        ('right_stick_left', 'right_stick_right', 'yaw_left', 'yaw_right'),
        ('right_stick_up', 'right_stick_down', 'flange_pitch_down', 'flange_pitch_up'),
    ):
        direction = bool(fields.get(a)) - bool(fields.get(b))
        if direction:
            motion.append(positive if direction > 0 else negative)
    if fields.get('y') or fields.get('a'):
        if bool(fields.get('y')) != bool(fields.get('a')):
            motion.append('ascend' if fields.get('y') else 'descend')
    if fields.get('x') or fields.get('b'):
        joint = 'j7_ccw' if fields.get('x') else 'j7_cw'
        motion = [] if motion or (fields.get('x') and fields.get('b')) else [joint]
    grips = [name for key, name in (('l1', 'gripper_to_8900'), ('r1', 'gripper_to_0'),
                                     ('l2', 'gripper_jog_open'), ('r2', 'gripper_jog_close'))
             if fields.get(key, 0) > .05]
    return tuple(motion), grips[0] if len(grips) == 1 else None
