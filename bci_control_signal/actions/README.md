# 机械臂动作库

Qt 实机编辑器通过已经建立的运动 mTLS 会话向 `bci-control-arm` 请求动作目录，并发送单个动作的新增、更新、删除或字段改名指令。arm 校验版本、保存并在同一连接回执；不需要管理端口。桥接的下游动作列表来自配对会话，而不是本机 JSON。未连接或回执超时不视为保存成功。旧键盘入口和仿真流程不在此次迁移范围内。
现有 W/A/S/D、方向键、Q/E 的连续手动控制保留，手动输入会取消流程。

## 使用

重启新版 arm 桥接与 RM75 键盘。在 sim 根目录启动：

```bash
uv run python -m bci_control_signal.keyboard.keyboard_lsl --task arm_reach
```

点击主窗口顶部 **动作库 ↗**：

1. 新建动作，填写名称与可选快捷键（字母/数字；W/A/S/D/Q/E/R保留）。
2. 选原子指令类型、对象、操作和数值，点击“追加指令”。
3. 选中列表项后修改，点击“更新选中指令”；支持上移、下移、删除。
4. 保存并等待 arm 回执。配置文件位于 arm 端，可在 arm 进程中用 `BCI_ARM_ACTION_LIBRARY=/absolute/path/library.json` 指定位置。
5. “执行当前流程”执行当前已加入列表的指令；字段尚未追加/更新不会自动进入流程。
   主键盘窗口里的配置快捷键执行已保存的动作。编辑器内的输入文字不会触发运动快捷键。

**按下触发一次流程，松键不取消**；Esc/停止按钮取消，主键盘空格也可取消。
关闭动作库、关闭键盘、应用失焦、手动控制接管、报警或失联均取消；不会自动续跑。
流程不排队，执行中另一个启动请求会被拒绝。每步按实测到位和停止确认推进。
流程使用每步速度参数；主窗口速度滑块的0%仍会停止流程。

## 原子定义

| 类型 | 对象 | 操作 | 输入 |
| --- | --- | --- | --- |
| 关节角度 | J1–J7 | 变更为 / 增加 / 减少 | 度；增加、减少使用非负幅度 |
| 空间位姿 | J1–J7、末端 | 直线移动到 / 相对位移 | XYZ毫米 + Rx/Ry/Rz度 |

- 所有空间坐标均为基座坐标系；末端是零工具偏置的法兰。
- 关节空间位姿是该关节运动后子连杆坐标系，来自实测关节角的URDF正解；不是所有关节都能任意实现6D位姿。
- “获取当前”仅用于“变更为”和“直线移动到”：填写实测角度或对应6D位姿。遥测超过500ms、断流、缺字段时拒绝填入，不以目标值替代。
- 相对位移在该步骤真正开始、停止确认后取实测状态作为起点，计算一次目标。
- 相对旋转为 `R_target = R_xyz(delta) * R_start`，即基座轴XYZ欧拉组合旋转；绝对旋转为XYZ欧拉角。
- 空间路径为XYZ直线、姿态最短旋转插值。因此姿态的360°表示同一朝向，不代表绕一整圈；多圈角度变化使用关节角原子。
- 关节角原子保持其余关节的目标角度；关节空间原子允许上游关节协同实现所选坐标系位姿。
- 不可达的关节/末端直线路径在规划阶段拒绝，不自动改成绕行。原有连续手动IK脱离奇异仍保留。
- 每步有线速度、角速度上限与超时；实际速率还受关节速度/加速度限制。路径检查使用已有位置包络，不等同于环境碰撞规划。

## 库格式

```json
{
  "schema_version": 1,
  "actions": [{
    "id": "lift_then_joint",
    "name": "抬升再调整J2",
    "key": "1",
    "steps": [
      {"kind": "pose", "target": "end", "mode": "relative",
       "pose_mm_deg": [0, 0, 10, 0, 0, 0], "speed_mm_s": 20,
       "angular_speed_deg_s": 10, "timeout_s": 60},
      {"kind": "joint_angle", "target": "J2", "mode": "increase",
       "value_deg": 5, "angular_speed_deg_s": 10, "timeout_s": 60}
    ]
  }]
}
```

启动自带库为空，不预置可误触发的运动。运行时冻结步骤副本，修改库不改变正在运行的流程。

## sim → arm 原子协议 v1

沿用任务的 `BCIControlSignal` 流，使用 `signal: atomic`、`protocol_version: 1`、
`command: start/keepalive/cancel`、`request_id: UUID`、`active: []`；start携带单个
`primitive`（上面的单条step）。每包仍含task/source_id/sequence/Unix timestamp。
单条原子的请求ID在重发时保持不变，跨步骤必须更换；keepalive约50ms一次。

arm通过现有Telemetry流发 `event: atomic_status`：request_id、status、message。
状态为 accepted/planning/running/succeeded/failed/cancelled/rejected，绑定同一control_source/task。
终态重复广播容忍单次丢包；只有succeeded推进下一步。取消ID保留墓碑，延迟start不能复活。
桥接重启后未知keepalive被拒绝，sim不自动重发已确认步骤。无心跳约250ms停止。

## 实现与验证

- `catalog.py`：版本/数值校验、原子保存；`editor.py`：UI与状态填入。
- `runner.py`：一次一个在途步骤、去重ID、串行完成/取消。
- `../keyboard/arm_telemetry.py`：实测6D姿态和原子结果接收。
- arm `atomic.py`：运动前数值规划、连续分支、位置包络检查、速度/加速度约束、20ms关节目标发送和实测完成。

完成阈值：关节角原子所有关节误差≤0.2°；空间原子所选坐标系位置误差≤1mm、
姿态误差≤1°，低变化持续200ms后请求停止并确认无运动，随后再验证目标。
这些为软件判据，不是实机精度承诺。当前验证为离线模型、模拟SDK、真实本机LSL与Tk界面，尚未实机复测。
