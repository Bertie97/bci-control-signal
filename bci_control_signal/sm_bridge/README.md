# EMG to flight-control bridge

### 键盘 / 摇杆作为机械臂上游

输入主机运行 `uv run ctrlsignal-keyboard --task arm_reach` 或 `uv run ctrlsignal-joystick`。
使用摇杆时先连接串口。在 TLS 面板用「生成申请」创建 `terminal.key` 和 `terminal.csr`。
只把 CSR 交给签发方，要求保留 DNS SAN 和 serverAuth 用途。点「打开身份目录」，将签回的
`rootCA.crt` 和 `terminal.crt` 放入目录；已有身份目录也可以用 `--host-certs` 指定。
从下拉框选择本机发布地址和端口，再点击「发布到 SMbridge」。
加密私钥的口令从 `MANUAL_TLS_KEY_PASSWORD` 读取。默认监听 `0.0.0.0:15215`，可用
`--listen-host` 和 `--listen-port` 修改。同机同时运行多个输入源时须使用不同端口。

「等待 SMbridge 接入」表示输入端已准备好，但尚无客户端连接；「客户端已接入」不代表机械臂已连接。
在 SMbridge 的上游 TLS 设置中填写输入主机地址（同机可填 `127.0.0.1`，跨机填写输入电脑的局域网地址）、端口和与服务端证书匹配的服务名，
使用受信任的客户端证书。启动桥接后，输入字段来自分类流，输出字段由下游在 `sm-pair/3`
握手中声明，不需要选择预设。摇杆上、下、左、右和中键分别发布 `up/down/left/right/click`，
无输入发布 `idle`。同名动作自动匹配，不匹配的输入不触发动作。旧接收端需更新并重启。

默认机械臂五路图由桥保存模式。短按从 `idle_1` 切至 `idle_2`（再次短按切回），长按激活夹爪并在释放后回到原组。恢复或切换后须回中。姿态组左右分别保持动作库中的 `action:j7_sweep`、`action:flange_sweep`；退出摆动态即停止。摆动端点和波形在动作库编辑。缺少下游动作时不退回裸方向。
关闭图、阈值置零或选直接映射时，任何输入绑定多个状态都会阻断整份透传配置；单帧的候选输入并列也输出停止。五路直连兼容仍由接收端提供。`control:` 是独立手动指令，
`action:` 是用户编排动作；它们与五路绑定共用同一个下游发现目录。

**完整键盘控制**独立于分类流。`--communication smbridge` 打开原 RM75 控制台，
在「mTLS 设置」里生成证书申请、打开身份文件夹和发布。SMbridge 的 TLS 设置勾选
「完整键盘指令转发」，机械臂接收端使用常规 `--communication tls`，而非 `paired`。
桥接端原样转发键盘的 Protobuf 控制帧；遥测、控制来源和安全联锁仍由原控制台处理。
摇杆继续使用分类映射。键盘短按 ⇄ 循环切换控制组，长按 650 ms 显示隐藏关节点动。

The GUI connects configurable `BCIClassificationResult` LSL or keyboard inputs to
the standard `BCIControlSignal` output protocol. The default inputs are `idle`,
`forward`, `yaw_left`, and `yaw_right`; the default enabled outputs are `forward`,
`yaw_left`, and `yaw_right`. Output signal names are selected from the current input
signal list. Their protocol actions and default values come from the protocol JSON
selected at the top-right of the output panel.

Start in Chinese:

```bash
uv run sm-bridge --lang ch
```

Start in English:

```bash
uv run sm-bridge --lang en
```

The GUI is enabled by default. Use `--no-gui` for the headless bridge and `--config`
to load a saved JSON configuration.

For paired arm output, both Check and Start read the downstream pairing reply.
When TLS negotiates ALPN `sm-pair/1`, the server sends `0x00` and a 16-byte
session on success, or `0x01`, a two-byte big-endian byte count, and a UTF-8
reason (at most 4096 bytes) on rejection. Without ALPN, peers use the original
16-byte session reply; a legacy server that closes cannot supply a reason.
Failures before TLS completes are reported using the local TLS error.

The input and output panels independently re-read LSL values and draw live curves.
The output plot therefore reflects samples received back from the
`BCIControlSignal` stream rather than internal bridge state. Each configured signal
has a selectable curve color. The central panel scrolls when the window is short,
while Start, Import config, Save config, and Close stay fixed at the bottom.

Configuration interactions:

- Double-click an input signal name to edit it inline. Double-click an output action name to select one of the current input signals. Adding either kind inserts a new row and immediately opens the matching editor.
- Click the colored solid/hollow status dot to enable or disable an item independently of its configuration.
- Input configuration has separate LSL and Keyboard tabs. LSL configuration lists currently visible outlets, supports resolving by `name`, `type`, or `source_id`, and stores a recognition field/value pair (the default field is `class`). Keyboard configuration captures the next key pressed in its key field.
- The default output protocol is the package resource `bci_control_signal/keyboard/tasks/quadrotor_hover.json`. A protocol file must contain non-empty `stream_name`, `stream_type`, and `mappings`; each mapping supplies a `signal`, `action`, and numeric `value`. Selecting another valid protocol changes the available protocol-action menu and refreshes defaults for matching output signals.
- Click anywhere in the Input panel to arm keyboard focus. Active configured keyboard commands share total probability `1.0` equally. Press and release use a configurable S-curve transition; during a transition, LSL probabilities are multiplied by the keyboard probability left over, so the combined probability is `keyboard + (1 - sum(keyboard)) * LSL`.
- Input and output frequencies are independently configurable in Hz inside their respective panels. Selecting a regular-rate LSL outlet initializes both frequencies from its advertised `nominal_srate`. While a keyboard key is held, the runtime log repeats the received keyboard signal at the configured input frequency and the bridge publishes at the configured output frequency. The input plot shows the bridge's final combined LSL/keyboard probabilities.
- The runtime log has its own scrollbar. New lines follow automatically only while the view is already at the bottom, so scrolling upward keeps the inspected history in place.
# 概率图与动作参数

在状态机策略中，关闭「启用概率转移图」或把 `enter_threshold` 设为 `0`，将直接按当前输入选择输出，不删除转移图。无新鲜输入时仍然回到安全态。

转移条件按输入样本的时间戳统计，不按帧计数。每行先比较 `P_source`、`P_target` 或 `P_X` 与阈值，再比较该条件在各自时间窗口内成立的时间比例。窗口为零表示只看当前样本；非零窗口必须先取得足够长的连续观测。新条件默认 `0.1 s`、覆盖率 `≥100%`。

`sm-pair/4` 返回下游动作说明，如 `{"move":{"preview":"沿工具轴移动","parameter":"速度 (mm/s)"}}`。`parameter` 可选，省略时保持原有无参动作行为。协议库显示空参数，输出行使用固定值或指定输入。信号输入的 `Classification.continuous_values` 是可选的、与 `action_names` 等长的原始数值；它不参与概率归一化。未携带时参数绑定读取该字段的概率。有参动作输出在 `classification.stream.extra["action_parameter"]` 中携带一个有限数值的十进制表示，动作选择与数值独立。执行端仅应声明自己能处理并校验的参数。旧 `sm-pair/3` 接收端只提供 ID，不会获得参数或虚构的流程说明。

## 无界面部署配置

在 TLS 面板确认连接参数，再点击“保存配置”。导出的 JSON 同时包含状态图、输入输出映射和 `tls` 连接参数，不包含密码或私钥内容。旧配置仍可加载，用命令行补齐证书路径即可。

```sh
sm-bridge-tls --config bridge.json
sm-bridge-tls --config bridge.json --arm-host 192.168.1.80 --save-config pi.json
```

`--save-config` 写出配置后直接退出，不建立连接。地址、端口、证书路径的优先级为命令行、配置文件、程序默认值。JSON 中的相对证书路径以 JSON 所在目录为基准，命令行相对路径以工作目录为基准。部署时需另行配置板上的 TLS 身份文件，启动时按提示输入两端密钥密码。
