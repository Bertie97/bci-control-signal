# 分类流与五路控制联调

输入沿用 Terminal Kit 的 TLS 客户端身份、DataHub 授权和帧格式：四字节小端长度，随后是 DataMessage；时间戳为 Unix 微秒。分类器发送给 NODE_ROBOTARM，来源为 NODE_DECODER。`MSG_DECODER` 中的 `classification` (100) 与下游 `arm_five` (101) 是本项目扩展，不是 Kit 已发布的分类字段。旧 LSL 手套发布器不会自动变成 TLS 发布器。

生产者调用 `bci_control_signal.sm_bridge.classification.pack_vector`，传入完整向量、当前模型元数据、每次启动随机的 16 字节 session、递增序号、采样时间戳与 destination=13。返回值是序列化消息体，不含长度头。时钟需同步。默认概率必须非负、有限且总和为一；权重模式传 `weights=True`，允许未归一化的非负值，但不能全零。

`classes` 可以是有序标签列表或手套的 `|` 分隔串。如果同时传 `channels`（含 `label`、`unit` 的字典列表），顺序必须一致。`source_id`、采样率、窗口、步长、运行和模型版本按流提供；`feature_layout_id`、`window_overlap`、输入通道等可选字段保存在 `stream.extra`。每帧附当前描述，模型或标签顺序改变时重新初始化平滑器与状态机。

手套示例：`emg_glove_gesture_probability` / `BCIClassificationResult`，来源 `emg_drone_probability:<run_id>`。一次观测为 50 Hz、200 ms 窗口、20 ms 步长；这些值不是协议常量。类别依次为 `idle|open_palm|fist|thumb|index_pinch|middle_pinch|ring_pinch|little_pinch`。不按索引绑定动作；操作员在 Qt 的输入配置中为目标信号填写来源标签，或在 CLI `--mapping` 中显式提供“类别 → 大写指令”的 JSON 对象。未映射类别无动作。

## 本机 dry-run

1. 在 SM Bridge 的 TLS 设置中生成**独立的下游身份**。只将生成的 `terminal.csr`（也可命名为 .req）交给 arm，私钥与口令留在 SM。
2. arm 安装 `.[realman,pairing]`，运行 `bci-arm-realman --communication paired --protocol-host 127.0.0.1 --sm-csr terminal.csr --sm-cert-dir exchange`，不传 `--execute`。默认端口 18765。跨机使用可达地址。目录中无客户端证书时签发，已有匹配证书时复用，不覆盖无效或不匹配证书。
3. 不传 `--sm-cert-dir` 时，默认保存到 `~/.bci-control-arm/pki/issued/`，并弹窗显示 PNG；关闭弹窗后开始监听。二维码仅包含 `sm-bridge.crt` 的完整 PEM 字节。通过可信渠道将公开的 `arm-ca.crt` 交给 SM 核验服务器，勿复制其上级目录中的签发私钥。SM 在 TLS 设置中选择此 CA、SM 本地私钥、客户端 CRT 或 PNG/JPG/JPEG 图像，并分别配置上下游地址和口令。每个接收实例只接受一次授权连接；重新启动可使用原证书。不接受旧 JSON 邀请。
4. 核对类别、五路输出、松开与断流停止。位置/姿态两组共用 WASD；R 短按切换，长按操作夹爪。真实运动方向、停止距离及物理急停需现场单独验收。
