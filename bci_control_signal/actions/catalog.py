"""Versioned, data-only action definitions; UI units are mm and degrees."""

import copy
import json
import math
import os
from pathlib import Path

DEFAULT_PATH = Path(
    os.environ.get("BCI_ARM_ACTION_LIBRARY", str(Path(__file__).with_name("library.json")))
)


def number(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("数值必须是有限数字")
    return float(value)


def validate_step(step):
    if not isinstance(step, dict):
        raise ValueError("指令格式无效")
    if step.get("execution", "after") not in ("after", "with_previous"):
        raise ValueError("执行模式须为之后或同时")
    kind, mode = step.get("kind"), step.get("mode")
    target = step.get("target")
    if target not in ["end", *[f"J{i}" for i in range(1, 8)]]:
        raise ValueError("请选择 J1–J7 或末端")
    if kind == "joint_angle":
        if target == "end" or mode not in ("set", "increase", "decrease"):
            raise ValueError("关节角指令的对象/操作无效")
        value = number(step.get("value_deg"))
        if mode != "set" and value < 0:
            raise ValueError("增加/减少的数值应为非负数")
        if abs(value) > 720:
            raise ValueError("角度数值超出允许范围")
    elif kind == "pose":
        if mode not in ("absolute", "relative"):
            raise ValueError("空间位姿操作无效")
        pose = step.get("pose_mm_deg")
        if not isinstance(pose, list) or len(pose) != 6:
            raise ValueError("需要 XYZ + Rx/Ry/Rz 六个数值")
        values = [number(v) for v in pose]
        if any(abs(v) > 5000 for v in values[:3]) or any(abs(v) > 360 for v in values[3:]):
            raise ValueError("位姿数值超出允许范围")
    else:
        raise ValueError("未知原子指令")
    if step.get("wrist_deg") is not None:
        if kind != "pose" or target != "end":
            raise ValueError("腕部角度仅用于末端空间位姿")
        if abs(number(step["wrist_deg"])) > 720:
            raise ValueError("腕部角度超出允许范围")
    for name, low, high, default in [
        ("speed_mm_s", 1, 100, 20),
        ("angular_speed_deg_s", 1, 20, 10),
        ("timeout_s", 1, 300, 60),
    ]:
        if not low <= number(step.get(name, default)) <= high:
            raise ValueError(f"{name} 应在 {low}–{high} 之间")
    return copy.deepcopy(step)


def validate_catalog(data):
    if data.get("schema_version") != 1 or not isinstance(data.get("actions"), list):
        raise ValueError("动作库版本/格式无效")
    ids, keys = set(), set()
    for action in data["actions"]:
        aid = action.get("id")
        if not isinstance(aid, str) or not aid or aid in ids:
            raise ValueError("动作ID为空或重复")
        ids.add(aid)
        if not isinstance(action.get("name"), str) or not action["name"].strip():
            raise ValueError("动作名称不能为空")
        key = action.get("key", "").lower()
        if key and (len(key) != 1 or not key.isascii() or not key.isalnum() or key in keys):
            raise ValueError("快捷键须为不重复的单个英文字母或数字")
        if key in "wasdqertfg" and key:
            raise ValueError("W/A/S/D/Q/E/R/T/F/G 已由手动控制使用")
        keys.add(key)
        if not isinstance(action.get("steps"), list) or not 1 <= len(action["steps"]) <= 100:
            raise ValueError("每个动作需要1–100条原子指令")
        execution_groups(action["steps"])
    return copy.deepcopy(data)


def load(path=DEFAULT_PATH):
    path = Path(path)
    if not path.exists():
        return {"schema_version": 1, "actions": []}
    return validate_catalog(json.loads(path.read_text()))


def save(data, path=DEFAULT_PATH):
    data = validate_catalog(data)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(temp, path)


def execution_groups(steps):
    """Consecutive with_previous items belong to the same synchronized group."""
    groups = []
    for raw in steps:
        step = validate_step(raw)
        if step.get("execution", "after") == "with_previous":
            if not groups:
                raise ValueError("第一条指令不能设为同时")
            groups[-1].append(step)
        else:
            groups.append([step])
    for group in groups:
        # Obvious contradictions are rejected before any request is published;
        # mixed absolute/relative constraints need the receiver's measured start.
        seen = {}
        for step in group:
            if step["kind"] == "joint_angle":
                key = (step["target"], "joint")
                mode = "set" if step["mode"] == "set" else "relative"
                value = step["value_deg"] * (-1 if step["mode"] == "decrease" else 1)
                if key in seen and seen[key][0] == mode and seen[key][1] != value:
                    raise ValueError("同时指令矛盾：同一关节要求不同角度")
                seen[key] = (mode, value)
    return groups
