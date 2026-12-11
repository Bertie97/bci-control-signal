"""Qt Material-style GUI for the serial joystick controller with live radar and axis inversion."""

from __future__ import annotations

import math
import threading
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..keyboard.keyboard_lsl import ROOT as KEYBOARD_ROOT
from ..keyboard.keyboard_lsl import load_config
from ..qt_ui import RoundedComboBox, Window, application, group
from .protocol import (
    JoystickCommand,
    JoystickMapper,
    JoystickSample,
    JoystickSignalBridge,
    parse_joystick_frame,
)
from .serial_port import SerialLineReader, list_serial_ports
from .transport import (
    ArmMTLSTransport,
    ArmProtobufMTLSTransport,
    ArmTLSConfig,
    TaskLSLTransport,
)


def available_tasks() -> list[str]:
    tasks_dir = KEYBOARD_ROOT / "tasks"
    if not tasks_dir.is_dir():
        return ["arm_reach"]
    names = sorted(p.stem for p in tasks_dir.glob("*.json"))
    if "arm_reach" in names:
        names.remove("arm_reach")
        names.insert(0, "arm_reach")
    return names or ["arm_reach"]


class JoystickRadarWidget(QWidget):
    """Circular radar widget displaying real-time joystick XY vector, deadzone, and R button."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(300, 300)
        self._x = 0.0
        self._y = 0.0
        self._button = False
        self._deadzone = 0.25
        self._primary_action = "IDLE"
        self._invert_x = False
        self._invert_y = False

    def set_state(
        self,
        *,
        x: float,
        y: float,
        button: bool,
        deadzone: float,
        primary_action: str,
        invert_x: bool = False,
        invert_y: bool = False,
    ) -> None:
        self._x = max(-1.0, min(1.0, float(x)))
        self._y = max(-1.0, min(1.0, float(y)))
        self._button = bool(button)
        self._deadzone = max(0.05, min(0.95, float(deadzone)))
        self._primary_action = primary_action
        self._invert_x = bool(invert_x)
        self._invert_y = bool(invert_y)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect()
        side = min(rect.width(), rect.height())
        margin = 34.0
        radius = max(40.0, (side / 2.0) - margin)
        cx = rect.width() / 2.0
        cy = rect.height() / 2.0
        center = QPointF(cx, cy)

        # Card surface background
        bg_rect = QRectF(4, 4, rect.width() - 8, rect.height() - 8)
        p.setPen(QPen(QColor("#d7e2ef"), 1.2))
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(bg_rect, 10, 10)

        # Outer radar disc
        disc_grad = QRadialGradient(center, radius)
        disc_grad.setColorAt(0.0, QColor("#f8fbff"))
        disc_grad.setColorAt(1.0, QColor("#edf4fb"))
        p.setPen(QPen(QColor("#bfd1e5"), 1.5))
        p.setBrush(disc_grad)
        p.drawEllipse(center, radius, radius)

        # Concentric rings (33%, 66%)
        p.setBrush(Qt.BrushStyle.NoBrush)
        ring_pen = QPen(QColor("#d7e2ef"), 1.0, Qt.PenStyle.DashLine)
        p.setPen(ring_pen)
        for frac in (0.33, 0.66):
            p.drawEllipse(center, radius * frac, radius * frac)

        # Deadzone ring
        dz_radius = radius * self._deadzone
        p.setPen(QPen(QColor("#8aa7c7"), 1.2, Qt.PenStyle.DotLine))
        p.setBrush(QColor(220, 236, 255, 70))
        p.drawEllipse(center, dz_radius, dz_radius)

        # Crosshair axes
        p.setPen(QPen(QColor("#c7d7e8"), 1.0))
        p.drawLine(QPointF(cx - radius, cy), QPointF(cx + radius, cy))
        p.drawLine(QPointF(cx, cy - radius), QPointF(cx, cy + radius))

        # Direction labels (W / S / A / D)
        label_font = QFont(self.font())
        label_font.setPointSize(11)
        label_font.setBold(True)
        p.setFont(label_font)
        directions = (
            ("W", QPointF(cx, cy - radius - 14)),
            ("S", QPointF(cx, cy + radius + 16)),
            ("A", QPointF(cx - radius - 16, cy + 4)),
            ("D", QPointF(cx + radius + 16, cy + 4)),
        )
        for key, pos in directions:
            active = self._primary_action == key
            p.setPen(QColor("#007970" if active else "#5a718c"))
            p.drawText(
                QRectF(pos.x() - 16, pos.y() - 12, 32, 24), Qt.AlignmentFlag.AlignCenter, key
            )

        # Center R button ring
        if self._button:
            p.setPen(QPen(QColor("#c84b31"), 2.0))
            p.setBrush(QColor(200, 75, 49, 45))
            p.drawEllipse(center, max(18.0, dz_radius * 0.7), max(18.0, dz_radius * 0.7))

        # Stick position (clamped to unit circle for visual display)
        mag = math.hypot(self._x, self._y)
        ux, uy = (self._x / mag, self._y / mag) if mag > 1.0 else (self._x, self._y)
        stick_pt = QPointF(cx + ux * radius, cy - uy * radius)

        # Vector line from center to stick
        vec_color = QColor("#c84b31") if self._button else QColor("#008e85")
        p.setPen(QPen(vec_color, 2.5))
        p.drawLine(center, stick_pt)

        # Stick knob
        p.setPen(QPen(QColor("#ffffff"), 2.0))
        p.setBrush(vec_color)
        p.drawEllipse(stick_pt, 9.0, 9.0)

        # Footer badge inside widget
        info_font = QFont(self.font())
        info_font.setPointSize(9)
        p.setFont(info_font)
        p.setPen(QColor("#4c6480"))
        inv_tags = []
        if self._invert_x:
            inv_tags.append("X反")
        if self._invert_y:
            inv_tags.append("Y反")
        inv_text = f" · {'/'.join(inv_tags)}" if inv_tags else ""
        btn_state = "按下" if self._button else "松开"
        badge = f"X={self._x:+.2f}  Y={self._y:+.2f}  R={btn_state}{inv_text}"
        badge_rect = QRectF(12, rect.height() - 24, rect.width() - 24, 18)
        p.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge)
        p.end()


class JoystickWindow(Window):
    """Main Qt window for serial joystick discovery, radar display, and mTLS/LSL control."""

    def __init__(self, initial_args=None):
        super().__init__("摇杆控制")
        self.resize(860, 620)
        self._args = initial_args

        self._mapper = JoystickMapper(
            deadzone=getattr(initial_args, "deadzone", 0.25),
            invert_x=getattr(initial_args, "invert_x", False),
            invert_y=getattr(initial_args, "invert_y", False),
        )
        self._task_name = getattr(initial_args, "task", "arm_reach")
        self._task_config = load_config(self._task_name)
        self._signal_bridge = JoystickSignalBridge(self._task_config["mappings"])

        self._serial_lock = threading.Lock()
        self._serial_stop = threading.Event()
        self._serial_thread: threading.Thread | None = None
        self._serial_error: str | None = None
        self._latest_sample = JoystickSample(0.0, 0.0, False)
        self._latest_command = JoystickCommand(0.0, 0.0, False, (), "IDLE")

        self._arm_transport: ArmProtobufMTLSTransport | ArmMTLSTransport | None = None
        self._lsl_transport: TaskLSLTransport | None = None
        self._last_sent_action = "IDLE"
        self._last_tls_send_at = 0.0

        self._tls_paths: dict[str, Path | None] = {
            "arm_ca": getattr(initial_args, "arm_ca", None),
            "arm_cert": getattr(initial_args, "arm_cert", None),
            "arm_key": getattr(initial_args, "arm_key", None),
        }

        self._build_ui()
        self._refresh_ports()
        self.on_close = self._handle_close

        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _build_ui(self) -> None:
        top_row = QHBoxLayout()
        self.body.addLayout(top_row)

        # Left column: Radar + live action readout
        radar_col = group(top_row, "摇杆雷达")
        self.radar = JoystickRadarWidget()
        radar_col.addWidget(self.radar)

        self.action_badge = QLabel("当前动作：IDLE")
        self.action_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.action_badge.setStyleSheet(
            "background:#eaf1f8;color:#104b53;border-radius:6px;padding:6px 10px;font-weight:600;"
        )
        radar_col.addWidget(self.action_badge)

        # Right column: Serial + Axis/Task + Output Transport
        right_col = QVBoxLayout()
        top_row.addLayout(right_col, 1)

        # 1. Serial Port Group
        serial_box = group(right_col, "串口连接")
        port_row = QHBoxLayout()
        self.port_combo = RoundedComboBox()
        self.port_combo.setMinimumWidth(200)
        port_row.addWidget(self.port_combo, 1)
        self.refresh_btn = QPushButton("刷新串口")
        self.refresh_btn.clicked.connect(self._refresh_ports)
        port_row.addWidget(self.refresh_btn)
        serial_box.addLayout(port_row)

        baud_row = QHBoxLayout()
        baud_row.addWidget(QLabel("波特率"))
        self.baud_combo = RoundedComboBox()
        for baud in ("9600", "115200", "57600", "38400", "460800"):
            self.baud_combo.addItem(baud)
        default_baud = str(getattr(self._args, "baud", 9600))
        if self.baud_combo.findText(default_baud) >= 0:
            self.baud_combo.setCurrentText(default_baud)
        baud_row.addWidget(self.baud_combo)

        self.serial_connect_btn = QPushButton("连接串口")
        self.serial_connect_btn.setStyleSheet(
            "QPushButton {background:#008e85;color:white;border-color:#008e85;}"
            "QPushButton:hover {background:#007970;}"
        )
        self.serial_connect_btn.clicked.connect(self._toggle_serial)
        baud_row.addWidget(self.serial_connect_btn)
        serial_box.addLayout(baud_row)

        # 2. Axis Inversion & Task Config Group
        axis_box = group(right_col, "轴向与任务映射（WSAD + 中键 R）")
        inv_row = QHBoxLayout()
        self.invert_x_cb = QCheckBox("反转 X 轴")
        self.invert_x_cb.setChecked(self._mapper.invert_x)
        self.invert_x_cb.toggled.connect(self._on_axis_option_changed)
        inv_row.addWidget(self.invert_x_cb)

        self.invert_y_cb = QCheckBox("反转 Y 轴")
        self.invert_y_cb.setChecked(self._mapper.invert_y)
        self.invert_y_cb.toggled.connect(self._on_axis_option_changed)
        inv_row.addWidget(self.invert_y_cb)

        self.active_low_cb = QCheckBox("中键低电平触发")
        self.active_low_cb.setChecked(getattr(self._args, "button_active_low", False))
        inv_row.addWidget(self.active_low_cb)
        inv_row.addStretch()
        axis_box.addLayout(inv_row)

        task_form = QFormLayout()
        self.deadzone_spin = QDoubleSpinBox()
        self.deadzone_spin.setRange(0.05, 0.90)
        self.deadzone_spin.setSingleStep(0.05)
        self.deadzone_spin.setValue(self._mapper.deadzone)
        self.deadzone_spin.valueChanged.connect(self._on_axis_option_changed)
        task_form.addRow("死区阈值", self.deadzone_spin)

        self.task_combo = RoundedComboBox()
        for task in available_tasks():
            self.task_combo.addItem(task)
        if self.task_combo.findText(self._task_name) >= 0:
            self.task_combo.setCurrentText(self._task_name)
        self.task_combo.currentTextChanged.connect(self._on_task_changed)
        task_form.addRow("Task 配置", self.task_combo)
        axis_box.addLayout(task_form)

        # 3. Output Transport Group (mTLS Arm 5-way default + LSL fallback)
        tx_box = group(right_col, "执行端连接（机械臂 5 路 mTLS / LSL）")
        tx_form = QFormLayout()

        self.transport_combo = RoundedComboBox()
        self.transport_combo.addItem("机械臂 mTLS（--communication tls）", "tls")
        self.transport_combo.addItem("机械臂配对 mTLS（--communication paired）", "paired")
        self.transport_combo.addItem("Task LSL 控制流", "lsl")
        default_tx = getattr(self._args, "transport", "tls")
        tx_idx = self.transport_combo.findData(default_tx)
        if tx_idx >= 0:
            self.transport_combo.setCurrentIndex(tx_idx)
        self.transport_combo.currentIndexChanged.connect(self._update_transport_fields)
        tx_form.addRow("传输方式", self.transport_combo)

        host_row = QHBoxLayout()
        self.arm_host_edit = QLineEdit(getattr(self._args, "arm_host", "127.0.0.1"))
        self.arm_port_spin = QSpinBox()
        self.arm_port_spin.setRange(1, 65535)
        self.arm_port_spin.setValue(getattr(self._args, "arm_port", 18765))
        host_row.addWidget(self.arm_host_edit, 1)
        host_row.addWidget(QLabel(":"))
        host_row.addWidget(self.arm_port_spin)
        tx_form.addRow("机械臂地址", host_row)

        self.cert_buttons: dict[str, QPushButton] = {}
        for key, label, filt in (
            ("arm_ca", "机械臂可信 CA", "CA (*.crt *.pem)"),
            ("arm_cert", "客户端证书 / 二维码", "Certificate (*.crt *.pem *.png *.jpg *.jpeg)"),
            ("arm_key", "客户端私钥", "Key (*.key *.pem)"),
        ):
            btn = QPushButton(self._tls_paths[key].name if self._tls_paths[key] else "选择文件…")
            btn.clicked.connect(
                lambda _=False, k=key, lbl=label, f=filt: self._pick_tls_file(k, lbl, f)
            )
            self.cert_buttons[key] = btn
            tx_form.addRow(label, btn)

        self.arm_password_edit = QLineEdit()
        self.arm_password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.arm_password_edit.setPlaceholderText("无口令可留空")
        tx_form.addRow("私钥口令", self.arm_password_edit)

        tx_box.addLayout(tx_form)

        self.tx_connect_btn = QPushButton("连接执行端")
        self.tx_connect_btn.setStyleSheet(
            "QPushButton {background:#008e85;color:white;border-color:#008e85;}"
            "QPushButton:hover {background:#007970;}"
        )
        self.tx_connect_btn.clicked.connect(self._toggle_transport)
        tx_box.addWidget(self.tx_connect_btn)

        self._update_transport_fields()
        self.status.setText("就绪：请选择串口并连接摇杆")

    def _pick_tls_file(self, key: str, label: str, file_filter: str) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, label, filter=file_filter)
        if chosen:
            path = Path(chosen)
            self._tls_paths[key] = path
            self.cert_buttons[key].setText(path.name)
            self.cert_buttons[key].setToolTip(str(path))

    def _update_transport_fields(self) -> None:
        is_tls = self.transport_combo.currentData() in ("tls", "paired")
        self.arm_host_edit.setEnabled(is_tls)
        self.arm_port_spin.setEnabled(is_tls)
        self.arm_password_edit.setEnabled(is_tls)
        for btn in self.cert_buttons.values():
            btn.setEnabled(is_tls)

    def _refresh_ports(self) -> None:
        current = self.port_combo.currentData()
        self.port_combo.clear()
        ports = list_serial_ports()
        if not ports:
            self.port_combo.addItem("未检测到串口", "")
            return
        for info in ports:
            self.port_combo.addItem(info.label, info.device)
        preferred = getattr(self._args, "port", None) or current
        if preferred:
            for idx in range(self.port_combo.count()):
                if self.port_combo.itemData(idx) == preferred:
                    self.port_combo.setCurrentIndex(idx)
                    break

    def _on_axis_option_changed(self) -> None:
        self._mapper.invert_x = self.invert_x_cb.isChecked()
        self._mapper.invert_y = self.invert_y_cb.isChecked()
        self._mapper.deadzone = self.deadzone_spin.value()

    def _on_task_changed(self, task_name: str) -> None:
        if not task_name:
            return
        try:
            self._task_config = load_config(task_name)
            self._task_name = task_name
            self._signal_bridge = JoystickSignalBridge(self._task_config["mappings"])
            self.status.setText(f"已切换任务配置：{task_name}")
        except Exception as exc:
            QMessageBox.warning(self, "任务配置加载失败", str(exc))

    def _toggle_serial(self) -> None:
        if self._serial_thread is not None and self._serial_thread.is_alive():
            self._stop_serial()
            return
        device = self.port_combo.currentData()
        if not device:
            QMessageBox.warning(
                self, "未选择串口", "未检测到可用串口，请插入摇杆后点击“刷新串口”。"
            )
            return
        baud = int(self.baud_combo.currentText())
        try:
            reader = SerialLineReader(device, baudrate=baud, timeout=0.05)
        except Exception as exc:
            QMessageBox.warning(self, "串口打开失败", f"无法打开 {device}：{exc}")
            return

        self._serial_stop.clear()
        self._serial_error = None
        self._serial_thread = threading.Thread(
            target=self._serial_loop,
            args=(reader,),
            daemon=True,
        )
        self._serial_thread.start()
        self.serial_connect_btn.setText("断开串口")
        self.status.setText(f"已连接串口：{device} ({baud} bps)")

    def _serial_loop(self, reader: SerialLineReader) -> None:
        try:
            while not self._serial_stop.is_set():
                frame = reader.read_frame()
                if not frame:
                    continue
                sample = parse_joystick_frame(
                    frame,
                    button_active_low=self.active_low_cb.isChecked(),
                )
                if sample is not None:
                    with self._serial_lock:
                        self._latest_sample = sample
        except Exception as exc:
            self._serial_error = str(exc)
        finally:
            reader.close()

    def _stop_serial(self) -> None:
        self._serial_stop.set()
        if self._serial_thread is not None:
            self._serial_thread.join(timeout=0.5)
            self._serial_thread = None
        with self._serial_lock:
            self._latest_sample = JoystickSample(0.0, 0.0, False)
        self.serial_connect_btn.setText("连接串口")
        self.status.setText("串口已断开")

    def _toggle_transport(self) -> None:
        if self._arm_transport is not None or self._lsl_transport is not None:
            self._disconnect_transport()
            return

        mode = self.transport_combo.currentData()
        try:
            if mode in ("tls", "paired"):
                cfg = ArmTLSConfig(
                    arm_host=self.arm_host_edit.text().strip(),
                    arm_port=self.arm_port_spin.value(),
                    arm_ca=self._tls_paths["arm_ca"],
                    arm_cert=self._tls_paths["arm_cert"],
                    arm_key=self._tls_paths["arm_key"],
                    arm_password=self.arm_password_edit.text(),
                )
                if mode == "tls":
                    self._arm_transport = ArmProtobufMTLSTransport(cfg, task=self._task_name)
                    self.status.setText(f"已通过 Protobuf mTLS 连接机械臂：{cfg.arm_host}:{cfg.arm_port}")
                else:
                    self._arm_transport = ArmMTLSTransport(cfg)
                    self.status.setText(f"已通过配对 mTLS 连接机械臂：{cfg.arm_host}:{cfg.arm_port}")
            else:
                self._lsl_transport = TaskLSLTransport(self._task_config)
                self.status.setText(f"已启动 Task LSL 控制流：{self._task_name}")
        except Exception as exc:
            QMessageBox.warning(self, "执行端连接失败", str(exc))
            return

        self.tx_connect_btn.setText("断开执行端")
        self.transport_combo.setEnabled(False)

    def _disconnect_transport(self) -> None:
        if self._arm_transport is not None:
            try:
                self._arm_transport.close()
            except Exception:
                pass
            self._arm_transport = None
        if self._lsl_transport is not None:
            for ev in self._signal_bridge.release_all():
                try:
                    self._lsl_transport.send_event(ev, ())
                except Exception:
                    pass
            self._lsl_transport.close()
            self._lsl_transport = None
        self.tx_connect_btn.setText("连接执行端")
        self.transport_combo.setEnabled(True)
        self.status.setText("执行端已断开")

    def _tick(self) -> None:
        if self._serial_error:
            err = self._serial_error
            self._serial_error = None
            self._stop_serial()
            self.status.setText(f"串口断开：{err}")

        with self._serial_lock:
            sample = self._latest_sample

        cmd = self._mapper.map_sample(sample)
        self._latest_command = cmd

        self.radar.set_state(
            x=cmd.x,
            y=cmd.y,
            button=cmd.button,
            deadzone=self._mapper.deadzone,
            primary_action=cmd.primary_action,
            invert_x=self._mapper.invert_x,
            invert_y=self._mapper.invert_y,
        )

        keys_text = " + ".join(k.upper() for k in cmd.active_keys) if cmd.active_keys else "IDLE"
        self.action_badge.setText(f"当前动作：{cmd.primary_action}   |   按键：{keys_text}")

        now = time.monotonic()
        if self._arm_transport is not None:
            if (
                cmd.primary_action != self._last_sent_action
                or (now - self._last_tls_send_at) >= 0.05
            ):
                try:
                    self._arm_transport.send_action(cmd.primary_action)
                    self._last_sent_action = cmd.primary_action
                    self._last_tls_send_at = now
                except Exception as exc:
                    self._disconnect_transport()
                    self.status.setText(f"mTLS 发送失败，已断开：{exc}")

        if self._lsl_transport is not None:
            events = self._signal_bridge.apply(cmd)
            active = self._signal_bridge.state.active
            for ev in events:
                self._lsl_transport.send_event(ev, active)
            for ev in self._signal_bridge.state.updates():
                self._lsl_transport.send_event(ev, active)

    def _handle_close(self) -> None:
        self._timer.stop()
        self._stop_serial()
        self._disconnect_transport()
        self.close()
        app = application()
        app.quit()


def run_gui(args=None) -> None:
    app = application()
    win = JoystickWindow(args)
    win.show()
    app.exec()
