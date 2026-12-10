# Signal sources

`keyboard/keyboard_lsl.py` publishes task-specific control events on Lab Streaming Layer
(LSL). Install the controller and image dependencies with
`uv sync --extra lsl --extra visual`, then run:

```bash
env -u PYTHONPATH uv run ctrlsignal-keyboard \
  --task quadrotor_hover --fence-radius 2
```

The optional `--fence-radius r` sets the maximum editable flight volume to
`[-r,r] x [-r,r] x [0,2r]` (default `r=2 m`). Use the same value on the
simulation or real-drone execution endpoint. The initial XY fence is
`[-0.5,0.5] x [-0.5,0.5] m`.

## LSL control protocol

The source publishes one `control_session/start` event, periodic
`control_session/alive` heartbeats, and one `control_session/stop` event on
exit. The simulator treats the first alive heartbeat as an idempotent startup
only when no session event has been received yet. Later heartbeats only prove
that the source is alive and never retrigger takeoff.

Each sample is one JSON string. `phase` is `start`, periodic `update`, or
`stop`; `active` lists all currently held signals, so simultaneous commands are
preserved. Mappings live in `bci_control_signal/keyboard/tasks/<task>.json` and use the quadrotor body
frame for forward/back/left/right commands. The simulator loads its matching
task mapping from the simulator repository's `src/bci_control_sim/tasks/<task>/`.

Multiple producers may publish the same stream type and task with distinct
`source_id` values. The receiver polls every discovered inlet per control cycle,
returns all available events together, and preserves the source ID on every
internal payload. Each endpoint owns an independent motion lease: `active` is a
complete snapshot for that endpoint only, replaces its previous snapshot, and
renews that lease for 0.30 seconds. `active=[]` or an explicit `stop` clears the
endpoint immediately. The simulator combines only endpoints whose own `alive`
heartbeat and motion lease are both fresh; traffic from one endpoint never
renews another endpoint. A source may prepare a session with `start`, but its
takeoff/reset and continuous motion are inactive until that same source has sent
`alive`. Lifecycle `alive` proves the endpoint is running but does not by itself
renew a motion lease. If an alive JSON object also contains an explicit
`active` field, that field remains a complete snapshot and renews only the same
endpoint's motion lease.

New publishers attach a monotonically increasing `sequence` within each LSL
outlet. Receivers reject duplicate or out-of-order sequence numbers from that
same `source_id`; publishers without this field remain supported. Emergency
`land` is idempotent and bypasses sequence rejection, so a delayed or repeated
E packet cannot be blocked by ordering protection. All lease
ages use the receiver's monotonic clock, not the sender's wall-clock
`timestamp`.

When every known endpoint misses `alive` for 1.50 seconds, the simulator clears
motion and opens a 20-second manual-control countdown. If it is not acknowledged,
the simulator starts a protective landing. The 0.30-second motion lease has
already requested zero velocity before this second-stage response. These defaults live in both
quadrotor task configurations as `lifecycle.signal_timeout` and
`lifecycle.link_timeout`; they must satisfy
`0 < signal_timeout < link_timeout` and must remain synchronized with the real
drone bridge.

`Q` and `E` are task-specific lifecycle/posture commands. For
`quadrotor_hover` and `quadrotor_uwb`, `Q` emits one instantaneous `takeoff` event, `E` emits
`land`, and `R` emits one instantaneous full-system `reset` event; an airborne
simulator also opens a 20-second low-battery countdown when battery reaches
the 15% cutoff, followed by protective landing on timeout. The low-battery dialog's
manual-control button is disabled and does not seize focus, so the controller remains
operable during the countdown; localization and fence failures retain the acknowledgement
gate before accepting manual control. Their key
hold duration is ignored. For `arm_reach`, holding `Q` lowers the flange-normal pitch target and holding `E` raises
it. The arm accepts a pitch update only when the constrained IK solver finds a
joint-limited, safety-gap-preserving solution; rejected updates leave the
previous target unchanged.

The simulator publishes a second LSL stream of type `RoboMasterTTState` at 10
Hz. Its payload is the semicolon-delimited RoboMaster TT SDK 3.0 state string,
including mission-pad `x/y/z`, attitude, velocity, height, battery, barometer,
motor time, and acceleration fields. The control window parses this stream to
move the drone marker and draw the live battery gauge; stale telemetry is shown
in gray after one second.

For `quadrotor_hover`, the active simulator or real-drone runtime also publishes
`BCIControlVisualStream`. Camera normalization, map projection, causal keyframe
admission, and stitching remain on the execution endpoint. It returns compressed
camera/map results plus fused, rejected, and coverage counters. The normal XY
layout and unified `--3d` layout both show these results in a fixed right-hand
workspace. Packets are accepted only when their `runtime_id` matches the current
`BCIControlRuntime`; an interrupted stream retains its last image and shows an
explicit disconnected state.

Each runtime heartbeat also names its execution `endpoint_id`. The control
window selects a real endpoint over a simulation endpoint when both are live,
then accepts `RoboMasterTTState`, `BCIControlFenceEstimate`, and
`BCIControlSafety` only from that same endpoint. With only the simulator bridge
running, its complete return stream remains available.

Grounded Q uses every currently live runtime as one synchronized takeoff group.
The controller broadcasts one `takeoff_prepare`, waits for each runtime's
independent request ID and nonce, asks for one operator confirmation, then signs
and broadcasts one authorization per challenge. The controller private key and
execution-side public key may be shared across the group; the resulting
signatures cannot be reused because each signature covers one endpoint's unique
challenge. If any endpoint reports a failed preflight, no endpoint receives an
authorization for that Q transaction.
If an expected runtime heartbeat disappears while preflight is pending, the
controller cancels the transaction and reports the interrupted endpoint count
instead of waiting indefinitely.

The simulator and real bridge also publish `BCIControlFenceEstimate`. Its
`position` field is the execution-side estimate used for fence decisions,
`visual_position` is shown as the visual result, and `mission_pad_position` is
the only source for the hover controller's actual-position marker. The latter
remains independent when visual localization owns the fence. `BCIControlRuntime`
uses a per-process `runtime_id` and sequence heartbeat so the control window can
detect a restart. On an ID change the window resets its integral and uses the
heartbeat battery and position. The display reverses only the Mission Pad
marker display's X axis as a field-view calibration. It does not modify visual XY, which already
follows the real bridge's camera-to-body convention.

The fence canvas accepts drag-box selection only; a click does not modify the
fence or drone position. The separate lower/upper altitude sliders publish
`z_min` and `z_max` in metres. `quadrotor_hover` uses returned ToF height where
appropriate; `quadrotor_uwb` uses the execution-side Kalman-filtered UWB XYZ
estimate and shows its update count, rate, multilateration residual, and rejected
innovation count. The raw multilateration result remains in the fence-estimate
protocol for recording and diagnostics.
The simulator uses mission-pad ID 1 with the scene
origin as its reference so the TT-compatible packet can carry XY position.
Releasing a drag or altitude slider publishes an immediate `control_session/update`;
periodic alive packets also repeat the current fence for recovery. A fence containing
the returned drone position is purple and active. A fence excluding the drone
is red and rejected by the simulator, which retains the previous valid fence.

## Arm reach 速度

`--task arm_reach` 窗口提供 0–100% 速度滑块，默认20%。
100% = 100 mm/s、0.5 rad/s，20% = 20 mm/s、0.1 rad/s；0%停止。
`BCI Arm Control` 消息统一携带 `speed_percent`，仿真与实机接收端线性映射。

### 实机机械臂包络截面

arm 键盘窗口从 `bci-arm-realman`（dry-run 也可）接收 `BCIArmWorkspace` 回传流，
绘制 RM75/RM65 的旋转对称位置包络竖直截面：横轴 ±r、纵轴基座 z，单位米。
灰色为原始数值包络，蓝色为 safe_gap 内缩后整个格均可通过的区域；保留内孔和凹边界。
用间隙滑块替代原来的固定圆拖动，接收端尚未采用新值时显示等待提示。
启动接收端后会计算包络，计算期间窗口显示等待；失联或多个回传来源时清除区域。
计算区域不代表固定末端姿态可达或无碰撞空间。自定义非对称 URDF 暂不提供截面回传。

RM75 专用键盘的顶部“实时曲线”可打开末端XYZ及J1–J7实测曲线窗（启动时自动打开）。
最近15秒滚动显示，位置单位mm、关节角单位度，各轴自动缩放，100ms重绘。
数据来自配套 `bci-arm-realman --execute` 的 `BCI Arm Control Telemetry` 回传流，
绑定当前键盘source_id；不会用发送目标替代实测。移动时按实际查询频率回传，
空闲约2Hz；无实测、断流超过3秒或重复来源时显示未知并清除旧曲线。
曲线窗支持同样的运动按键；关闭曲线窗仅隐藏，可从顶部按钮重新打开，Esc退出控制。

## 可编辑串行动作库

RM75窗口顶部“动作库 ↗”打开原子指令编辑器，支持关节角设置/增减、关节坐标系或
末端6D位姿的绝对直线移动/相对位移；绝对目标提供“获取当前”。
动作库、流程与键盘绑定归属sim，arm仅执行单条原子动作并回传完成结果。
配置位于 `bci_control_signal/actions/library.json`，详细定义及停止语义见
[动作库说明](../actions/README.md)。需重启新版键盘和桥接，原子执行要求follow模式。

RM75 keyboard direction (2026-10-29 operator correction): Q/E outputs are swapped: Q sends
flange_pitch_down / flange_pitch_rate=-0.5; E sends flange_pitch_up / +0.5.
The UI describes the operator-observed tool direction (Q up, E down); protocol names
continue to refer to the flange +Z normal elevation. This changes keyboard bindings, not IK.

RM75 键盘新增 SDK / RS485 控制通道下拉框（发布状态卡右侧），通过 LSL 会话通知
`bci-arm-realman` 接收端停止、断开旧通道后切换；等待新通道确认期间不发布新动作。
串口路径由接收端 `--serial-port` 配置，默认 `/dev/ttyACM0`，460800 8N1。
R 改为夹爪合拢、T 为夹爪张开，均为按下一次触发；R不再仿真复位。
CTAG2F90-D 暂未接入，本版仅发布开合意图并提示未配置，不执行夹爪硬件动作。
修改后需要同时重启键盘和接收端。

### 全关节正余弦往返开关

RM75 控制器标题下的圆形按钮：浅色关闭、中间色预检、深色表示接收端已开始运行。
点击或聚焦后按 Enter/Space 切换；使用同一个原子请求持续续期，不生成流程队列。
关闭、空格停止、机械臂/夹爪手动接管、窗口外部失焦、关闭窗口、报警、遥测失联或速度设为 0 会取消；不会自动恢复。

轨迹以停止确认后的实测关节角为固定中心，J1/J3/… 为正弦、J2/J4/… 为余弦，
启动一个周期内用五次包络渐入。每关节最大 ±5°、周期至少 12 秒；这是固定低速模式，
非零速度百分比不放大其摆幅或频率。桥接按实际 SDK∩URDF 关节约束及速度/加速度上限检查，
预留 1° 关节限位余量，预检完整启动段和一个稳态周期（采样间隔 ≤10ms），同时检查工作空间及加权雅可比
最小奇异值 ≥0.025；必要时缩小摆幅，找不到可用范围则拒绝，不先移动到其他姿态。
运行中逐拍检查实测到候选关节角之间的限位、工作空间及奇异值（停止阈值 0.020），
跟踪误差 >3° 则停止。数值预检不是障碍物碰撞检测，也不是连续路径的数学证明。
实际摆幅/周期记录在桥接的 `oscillation_plan` 日志中。

须同时重启键盘与 `bci-arm-realman` 接收端以加载新原子指令 `joint_oscillation`。
