"""Alternative arm keyboard mappings used by the graphical surface."""
TOOL_MAPPING = {
    key: {'signal': signal, 'action': 'tool_control', 'value': 1., 'continuous': True}
    for key, signal in {
        'w': 'tool_forward', 's': 'tool_backward',
        'a': 'j6_swing_left', 'd': 'j6_swing_right',
        'Up': 'tool_ascend', 'Down': 'tool_descend',
        'Right': 'flange_sweep', 'Left': 'j7_sweep', 'r': 'gripper_cycle',
    }.items()
}
TOOL_HINTS = [
    ('W / S', '沿法兰前进 / 回撤', 'Along flange: forward / back'),
    ('A / D', '绕 J6 竖轴左摆 / 右摆', 'Swing left / right about J6'),
    ('↑ / ↓', '升降并同步伏仰', 'Rise/fall with pitch coupling'),
    ('→', '俯仰往返 −15°～90°', 'Pitch sweep −15° to 90°'),
    ('←', 'J7 以当前角度为基准 ±45° 往返', 'J7 sweep ±45° around the current angle'),
    ('R', '张开后合拢（最高8000/s）', 'Open then close (max 8000/s)'),
    ('', '松键停止，再按重新起摆', 'Release stops; press restarts'),
]

# The third scheme keeps the second scheme's tool actions, but puts both
# movement groups on WASD.  ``THIRD_POSITION_MAPPING`` is the original WASD
# group; ``THIRD_ORIENTATION_MAPPING`` is the second scheme's arrow-key group.
THIRD_POSITION_MAPPING = {
    key: dict(spec)
    for key, spec in TOOL_MAPPING.items()
    if key in ("w", "a", "s", "d", "r")
}
THIRD_ORIENTATION_MAPPING = {
    "w": dict(TOOL_MAPPING["Up"]),
    "s": dict(TOOL_MAPPING["Down"]),
    "a": dict(TOOL_MAPPING["Left"]),
    "d": dict(TOOL_MAPPING["Right"]),
    "r": dict(TOOL_MAPPING["r"]),
}

CONTROL_MODE_NAMES = (
    ("16路全自由度机械臂控制", "16-DOF Full Freedom Arm Control"),
    ("9路低自由度机械臂控制", "9-DOF Reduced Freedom Arm Control"),
    ("5路双模式机械臂控制", "5-DOF Dual-mode Arm Control"),
)

THIRD_HINTS = [
    ("W / S", "沿法兰前进 / 回撤（位置模式）", "Along flange: forward / back (position mode)"),
    ("A / D", "绕 J6 左摆 / 右摆（位置模式）", "Swing left / right about J6 (position mode)"),
    ("W / S", "升降并同步俯仰（姿态模式）", "Rise/fall with pitch coupling (orientation mode)"),
    ("A / D", "腕部往返（姿态模式）", "Wrist sweep (orientation mode)"),
    ("R", "短按切换模式；长按夹爪复位后收缩", "Short press switches mode; hold resets then closes"),
]
