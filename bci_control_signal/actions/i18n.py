"""Presentation strings; saved action IDs and primitive values are language-neutral."""

import re

EDITOR_GUIDE = (
    "基座坐标系 · XYZ：毫米 · Rx/Ry/Rz：XYZ欧拉角（度）。\n"
    "关节位姿指运动后子连杆坐标系；“获取当前”使用实测关节角正解，末端使用实测法兰位姿。\n"
    "相对位移在步骤开始时计算一次；相对旋转按基座轴组合。\n"
    "流程按下触发，松键不取消；Esc/停止取消。"
)

TEXT = {
    "衔接": "Timing",
    "之后": "After",
    "同时": "Together",
    "腕部 °": "Wrist °",
    "同时：与上一项同组起步；有冲突整组拒绝":
        "Together starts with previous; conflicts reject the group",
    "第一条指令不能设为同时": "The first step cannot use Together",
    "执行模式须为之后或同时": "Timing must be After or Together",
    "同时指令矛盾：同一关节要求不同角度": "Conflicting simultaneous joint targets",
    "腕部角度仅用于末端空间位姿": "Wrist angle is only available for end-effector poses",
    "腕部角度超出允许范围": "Wrist angle is outside the allowed range",
    "W/A/S/D/Q/E/R/T/F/G 已由手动控制使用": "W/A/S/D/Q/E/R/T/F/G are reserved for manual control",

    "正余弦往返已关闭": "Harmonic motion switched off",
    "速度为0，往返已取消": "Zero speed; harmonic motion cancelled",
    "接收端未就绪或存在报警": "Receiver not ready or alarm active",
    "往返起点过于接近关节限位或奇异点":
        "oscillation start too close to joint limit or singularity",
    "没有安全往返范围：工作空间、关节限位或奇异点约束":
        "no safe oscillation range: workspace, joint limit or singularity",
    "往返运动已停止：接近奇异点": "oscillation stopped near singularity",
    "往返运动已停止：超出关节限位余量": "oscillation joint limit margin violated",

    "动作库": "Action library",
    "夹爪": "Gripper",
    "机械臂 · 动作库": "Arm · Action library",
    "停止 / 取消流程 (Esc)": "Stop / Cancel (Esc)",
    "执行当前流程": "Run workflow",
    "我的动作": "My actions",
    "选择动作，编辑执行顺序": "Select and edit a sequence",
    "新建动作": "New action",
    "删除选中动作": "Delete action",
    "名称": "Name",
    "快捷键（可留空）": "Hotkey (optional)",
    "保存动作库": "Save library",
    "顺序": "Step",
    "对象": "Target",
    "操作": "Operation",
    "目标 / 变化量": "Goal / Change",
    "上移": "Move up",
    "下移": "Move down",
    "删除指令": "Delete step",
    "指令编辑": "Step editor",
    "类型": "Type",
    "关节角度": "Joint angle",
    "空间位姿": "Spatial pose",
    "变更为": "Set to",
    "增加": "Increase",
    "减少": "Decrease",
    "直线移动到": "Move linearly to",
    "相对位移": "Relative move",
    "末端": "End effector",
    "机械臂整体": "Whole arm",
    "运行速度上限": "Runtime speed limits",
    "角度 °": "Angle °",
    "获取当前": "Get current",
    "重置": "Reset",
    "线速度上限 mm/s": "Speed mm/s",
    "角速度上限 °/s": "Angular °/s",
    "超时 s": "Timeout s",
    "追加指令": "Append step",
    "更新选中指令": "Update step",
    "空闲": "Idle",
    "全部完成": "Completed",
    "已取消": "Cancelled",
    "操作员取消": "Cancelled by operator",
    "删除动作": "Delete action",
    "删除选中动作？": "Delete the selected action?",
    "请先选中待更新指令": "Select a step to update first",
    "已有流程执行中；请先取消": "A workflow is running; cancel it first",
    "动作没有指令": "The action has no steps",
    "步骤超时，已取消": "Step timed out; cancelled",
    "未收到原子指令确认，已取消": "No step acknowledgement; cancelled",
    "状态失联，已取消；不会自动恢复": "Telemetry lost; cancelled without auto-resume",
    "需要新版桥接的完整位姿遥测": "Full pose telemetry from the updated bridge is required",
    "动作库窗口关闭，流程已取消": "Library closed; workflow cancelled",
    EDITOR_GUIDE:
    "Base frame · XYZ: mm · Rx/Ry/Rz: XYZ Euler angles (degrees).\n"
    "Joint poses use the child-link frame. Get current uses measured FK / flange pose.\n"
    "Relative offsets are applied once at step start; rotations use base axes.\n"
    "Wrist: J7 degrees; blank leaves it unconstrained; relative mode adds an offset.\n"
    "After waits for completion or timeout stop; Together joins the previous group. Esc cancels.",
}
TEXT.update({
    "数值必须是有限数字": "Values must be finite numbers",
    "请选择 J1–J7 或末端": "Select J1–J7 or the end effector",
    "关节角指令的对象/操作无效": "Invalid joint-angle target or operation",
    "增加/减少的数值应为非负数": "Increase/decrease requires a nonnegative value",
    "角度数值超出允许范围": "Angle is outside the allowed range",
    "空间位姿操作无效": "Invalid pose operation",
    "需要 XYZ + Rx/Ry/Rz 六个数值": "Enter six values: XYZ + Rx/Ry/Rz",
    "位姿数值超出允许范围": "Pose is outside the allowed range",
    "未知原子指令": "Unknown primitive",
    "动作库版本/格式无效": "Invalid library version or format",
    "动作ID为空或重复": "Action ID is empty or duplicated",
    "动作名称不能为空": "Action name cannot be empty",
    "快捷键须为不重复的单个英文字母或数字": "Use a unique letter or digit for the hotkey",
    "W/A/S/D/Q/E/R 已由手动控制使用": "W/A/S/D/Q/E/R are reserved for manual control",
    "每个动作需要1–100条原子指令": "Each action requires 1–100 steps",
    "实测位姿无效": "Invalid measured pose",
    "末端没有单独关节角": "The end effector has no individual joint angle",
    "已有流程正在执行，请先取消": "A workflow is running; cancel it first",
    "报警未解除，不能执行流程": "Clear the controller alarm before running a workflow",
    "速度为0，请先设置非零速度": "Set a nonzero speed before running",
})
REVERSE = {value: key for key, value in TEXT.items()}


def canonical(text):
    return REVERSE.get(text, text)


def translate(text, language):
    if language == "zh":
        return canonical(text)
    if text in TEXT:
        return TEXT[text]
    if text.startswith("执行 "):
        return "Running " + text[3:]
    if text.startswith("配置保存："):
        return "Library file: " + text[5:]
    if text.startswith("无法获取当前状态："):
        return "Cannot get current state: " + translate(text.split("：", 1)[1], language)
    if text.startswith("尚未收到实测状态："):
        detail = text.split("：", 1)[1].split("；", 1)[0].split(" / ")[-1]
        return "No measured state received: " + detail + "; check the bridge connection"
    if text.startswith("实测状态已过期"):
        age = re.search(r"（(.*?)）", text)
        return "Measured state is stale" + (f" ({age[1]})" if age else "") + "; check telemetry"
    match = re.fullmatch(r"(.*?) 应在 (.*?) 之间", text)
    if match:
        return f"{match[1]} must be within {match[2]}"
    return text
