"""Qt Material-style GUI for the serial joystick controller with live radar and axis inversion."""

from __future__ import annotations

import math
import threading
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSettings, Qt, QTimer, Signal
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
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from ..fence import store as fence_store
from ..fence.geometry import revision as fence_revision
from ..keyboard.arm_modes import TOOL_MAPPING
from ..keyboard.arm_telemetry import TelemetrySource
from ..keyboard.arm_workspace import WorkspaceSource
from ..keyboard.keyboard_lsl import ROOT as KEYBOARD_ROOT
from ..keyboard.keyboard_lsl import load_config
from ..keyboard.language import LanguageState
from ..keyboard.qt_traces import Traces
from ..qt_mtls import DownstreamMTLSFields
from ..qt_manual_source import SourceTLSPanel, publication_status
from ..spatial_input import velocity
from ..qt_ui import RoundedComboBox, Window, application, group
from .gamepad_widget import GAMEPAD_FIELDS, GamepadWidget
from .arm_gamepad import layout_fields
from .dualsense import DualSense
from .transport import GamepadArmTransport
from .gyro_plot import GyroPlot, MotionPosition, VelocityPlot
from . import regression
from .protocol import (
    JoystickCommand,
    DEFAULT_DEADZONE,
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

    virtual_input = Signal(object)

    def pointer_sample(self, event):
        radius = max(40., min(self.width(), self.height())/2 - 52.)
        x = (event.position().x()-self.width()/2)/radius
        y = (self.height()/2-event.position().y())/radius
        mag = max(1., math.hypot(x,y))
        return JoystickSample(x/mag, y/mag, math.hypot(x,y) < self._deadzone)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            sample = self.pointer_sample(event)
            self._center_press = sample.button
            if sample.button:
                self._click_timer.start(150)
            else:
                self.virtual_input.emit(sample)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            sample = self.pointer_sample(event)
            if self._center_press and sample.button:
                return
            self._center_press = False
            self._click_timer.stop()
            self.virtual_input.emit(JoystickSample(sample.x,sample.y,False))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._center_press and self._click_timer.isActive():
                self.virtual_input.emit(JoystickSample(0.,0.,True))
            self.cancel_gesture()
            self.virtual_input.emit(None)

    def cancel_gesture(self):
        self._click_timer.stop()
        self._center_press = False

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._center_press = False
        self._click_timer = QTimer(self, singleShot=True)
        self._click_timer.timeout.connect(lambda: self.virtual_input.emit(JoystickSample(0.,0.,True)))
        self.setMinimumSize(300, 300)
        self._x = 0.0
        self._y = 0.0
        self._button = False
        self._deadzone = DEFAULT_DEADZONE
        self._active_keys: tuple[str, ...] = ()
        self._invert_x = False
        self._invert_y = False
        self._swap_xy = False

    def set_state(
        self,
        *,
        x: float,
        y: float,
        button: bool,
        deadzone: float,
        active_keys: tuple[str, ...],
        invert_x: bool = False,
        invert_y: bool = False,
        swap_xy: bool = False,
    ) -> None:
        self._x = max(-1.0, min(1.0, float(x)))
        self._y = max(-1.0, min(1.0, float(y)))
        self._button = bool(button)
        self._deadzone = max(0.0, min(0.95, float(deadzone)))
        self._active_keys = active_keys
        self._invert_x = bool(invert_x)
        self._invert_y = bool(invert_y)
        self._swap_xy = bool(swap_xy)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect()
        side = min(rect.width(), rect.height())
        margin = 52.0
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

        # Direction labels
        label_font = QFont(self.font())
        label_font.setPointSize(11)
        label_font.setBold(True)
        p.setFont(label_font)
        directions = (
            ("W", QPointF(cx, cy - radius - 14)),
            ("S", QPointF(cx, cy + radius + 16)),
            ("A", QPointF(cx - radius - 24, cy)),
            ("D", QPointF(cx + radius + 24, cy)),
        )
        for key, pos in directions:
            active = key.lower() in self._active_keys
            p.setPen(QColor("#007970" if active else "#5a718c"))
            p.drawText(
                QRectF(pos.x() - 24, pos.y() - 12, 48, 24), Qt.AlignmentFlag.AlignCenter, JOYSTICK_FIELDS[key]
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
        if self._swap_xy:
            inv_tags.append("XY换")
        if self._invert_x:
            inv_tags.append("X反")
        if self._invert_y:
            inv_tags.append("Y反")
        inv_text = f" · {'/'.join(inv_tags)}" if inv_tags else ""
        btn_state = "按下" if self._button else "松开"
        badge = f"X={self._x:+.2f}  Y={self._y:+.2f}  click={btn_state}{inv_text}"
        badge_rect = QRectF(12, rect.height() - 24, rect.width() - 24, 18)
        p.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge)
        p.end()


JOYSTICK_FIELDS = {'IDLE': 'idle', 'W': 'up', 'S': 'down', 'A': 'left', 'D': 'right', 'R': 'click'}


def _action_readout(active_keys: tuple[str, ...]) -> str:
    keys = tuple(key.upper() for key in active_keys)
    actions = " + ".join(JOYSTICK_FIELDS[key] for key in keys) or "idle"
    return f"当前动作：{actions}（{' + '.join(keys)}）" if keys else '当前动作：idle'


class JoystickWindow(Window):
    """Main Qt window for serial joystick discovery, radar display, and mTLS/LSL control."""

    def __init__(self, initial_args=None):
        self.gamepad = bool(getattr(initial_args, 'gamepad', False))
        super().__init__('游戏手柄控制' if self.gamepad else '摇杆控制')
        self._virtual_sample = None
        self._home_stop = False
        self._usb = DualSense() if self.gamepad else None
        self._manual_source = None
        self._sample_at = 0.
        self._args = initial_args

        self.settings = QSettings('BCI-Control', 'Gamepad' if self.gamepad else 'Joystick')
        def option(key, default):
            if self.gamepad and key != 'deadzone':
                return default
            override = getattr(initial_args, key, None)
            return self.settings.value(key, default, type=type(default)) if override is None else override
        self._mapper = JoystickMapper(deadzone=option('deadzone', DEFAULT_DEADZONE), invert_x=option('invert_x', False),
                                      invert_y=option('invert_y', False), swap_xy=option('swap_xy', False))
        self._active_low = option('button_active_low', False)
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
        self._last_session_at = 0.0
        self._last_chart_at = 0.0

        self._source_id = f"bci-{self._task_name}-joystick-{uuid.uuid4()}"
        self._language = LanguageState("zh")
        self._fence_scene = fence_store.load()
        self._fence_rev = fence_revision(self._fence_scene)
        stream_name = str(self._task_config.get("stream_name", "BCI Arm Control"))
        self._telemetry = TelemetrySource(stream_name, self._source_id, self._task_name)
        self._workspace = WorkspaceSource(stream_name, self._source_id, self._task_name)
        trace_signals = [
            v["signal"]
            for m in (self._task_config["mappings"], TOOL_MAPPING)
            for v in m.values()
        ]
        self._trace_window = Traces(self, self._telemetry, GAMEPAD_FIELDS + regression.AXES if self.gamepad else trace_signals, "zh")

        self._tls_paths: dict[str, Path | None] = {
            "arm_ca": getattr(initial_args, "arm_ca", None),
            "arm_cert": getattr(initial_args, "arm_cert", None),
            "arm_key": getattr(initial_args, "arm_key", None),
        }

        self._build_ui()
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._refresh_ports()
        self.ensurePolished()
        content = self.body.sizeHint()
        screen = self.screen().availableGeometry()
        self.resize(min(screen.width() - 16, max(1180, content.width() + 48)),
                    min(screen.height() - 48, max(840, content.height() + 144)))
        self.on_close = self._handle_close

        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _build_ui(self) -> None:
        self.fence_btn = QPushButton("三维围栏")
        self.fence_btn.clicked.connect(self._open_fence_editor)
        self.header.addWidget(self.fence_btn)

        self.trace_btn = QPushButton("实时曲线 ↗")
        self.trace_btn.clicked.connect(self._trace_window.show)
        self.header.addWidget(self.trace_btn)

        top_row = QHBoxLayout()
        self.body.addLayout(top_row)

        # Left column: Radar + live action readout
        left_col = QVBoxLayout()
        top_row.addLayout(left_col, 1)
        radar_col = group(left_col, "双摇杆手柄" if self.gamepad else "摇杆雷达")
        self.radar = GamepadWidget() if self.gamepad else JoystickRadarWidget()
        self.radar.virtual_input.connect(self._virtual_input)
        if self.screen().availableGeometry().width() < 900:
            self.radar.setMinimumSize(240, 240)
        radar_col.addWidget(self.radar)

        self.action_badge = QLabel(_action_readout(()))
        self.action_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.action_badge.setStyleSheet('background:#eaf1f8;color:#104b53;padding:1px 6px;')
        self.action_badge.setFixedHeight(self.action_badge.fontMetrics().height() + 6)
        self.action_badge.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        radar_col.addWidget(self.action_badge)
        radar_col.addWidget(QLabel('操作日志'))
        self.action_log = QPlainTextEdit()
        self.action_log.setReadOnly(True)
        self.action_log.setMaximumBlockCount(500)
        radar_col.setStretch(0, 3)
        radar_col.addWidget(self.action_log, 2)
        self._logged_keys = None
        self._logged_publication = None
        self._logged_status = None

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
        if self.gamepad:
            serial_box.parentWidget().setTitle('手柄连接')
            for row in (port_row, baud_row):
                for i in range(row.count()):
                    row.itemAt(i).widget().hide()
            self.usb_status = QLabel()
            self.motion_status = QLabel()
            serial_box.addWidget(self.usb_status)
            motion_row = QHBoxLayout()
            self.gyro_plot = GyroPlot()
            motion_row.addWidget(self.gyro_plot)
            self.motion_position = MotionPosition()
            self.velocity_plot = VelocityPlot()
            motion_row.addWidget(self.velocity_plot)
            self.velocity_plot.hide()
            motion_row.addWidget(self.motion_status, 1)
            motion_tools = QHBoxLayout()
            self.motion_switch = QCheckBox('姿态')
            self.motion_switch.setChecked(self._usb.motion_enabled)
            self.motion_switch.toggled.connect(self._toggle_motion)
            motion_tools.addWidget(self.motion_switch)
            self.speed_switch = QCheckBox('速度')
            self.speed_switch.setToolTip('用手柄相对归零点的位移控制机械臂速度')
            self.speed_switch.toggled.connect(self._toggle_motion)
            motion_tools.addWidget(self.speed_switch)
            self.motion_algorithm = RoundedComboBox()
            for key, label in MotionPosition.ALGORITHMS:
                self.motion_algorithm.addItem(label, key)
            self.motion_algorithm.setToolTip('选择 IMU 位移估计算法；切换后会清除当前估计位移')
            self.motion_algorithm.setAccessibleName('IMU 位移估计算法')
            self.motion_algorithm.currentIndexChanged.connect(self._zero_attitude)
            motion_tools.addWidget(self.motion_algorithm)
            motion_tools.addStretch()
            self.zero_attitude_btn = QPushButton('归零')
            self.zero_attitude_btn.setToolTip('校准并归零：保持手柄静止 1.5 秒')
            self.zero_attitude_btn.setAccessibleName('姿态归零')
            self.zero_attitude_btn.setEnabled(False)
            self.zero_attitude_btn.clicked.connect(self._zero_attitude)
            motion_tools.addWidget(self.zero_attitude_btn)
            self.reconnect_btn = QPushButton()
            self.reconnect_btn.setFixedSize(40, 32)
            self.reconnect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
            self.reconnect_btn.setToolTip('刷新并重连手柄')
            self.reconnect_btn.setAccessibleName('刷新并重连手柄')
            self.reconnect_btn.clicked.connect(self._reconnect_pad)
            motion_tools.addWidget(self.reconnect_btn)
            serial_box.addLayout(motion_row)
            serial_box.addLayout(motion_tools)

        # 2. Axis Inversion & Task Config Group
        axis_box = group(right_col, "任务与速度" if self.gamepad else "轴向与任务映射")
        task_form = QFormLayout()
        if not self.gamepad:
            inv_row = QHBoxLayout()
            self.invert_x_cb = QCheckBox("反转 X 轴")
            self.invert_y_cb = QCheckBox("反转 Y 轴")
            self.swap_xy_cb = QCheckBox("交换 X/Y 轴")
            self.active_low_cb = QCheckBox("中键低电平触发")
            for box, checked in ((self.invert_x_cb, self._mapper.invert_x),
                                 (self.invert_y_cb, self._mapper.invert_y),
                                 (self.swap_xy_cb, self._mapper.swap_xy),
                                 (self.active_low_cb, self._active_low)):
                box.setChecked(checked)
                box.toggled.connect(self._on_axis_option_changed)
                inv_row.addWidget(box)
            inv_row.addStretch()
            axis_box.addLayout(inv_row)
        self.deadzone_spin = QDoubleSpinBox()
        self.deadzone_spin.setRange(0, 90)
        self.deadzone_spin.setDecimals(0)
        self.deadzone_spin.setSuffix('%')
        self.deadzone_spin.setValue(self._mapper.deadzone * 100)
        self.deadzone_spin.valueChanged.connect(self._on_deadzone_changed)
        task_form.addRow("死区阈值", self.deadzone_spin)

        self.task_combo = RoundedComboBox()
        for task in available_tasks():
            self.task_combo.addItem(task)
        if self.task_combo.findText(self._task_name) >= 0:
            self.task_combo.setCurrentText(self._task_name)
        self.task_combo.currentTextChanged.connect(self._on_task_changed)
        task_form.addRow("Task 配置", self.task_combo)
        if self.gamepad:
            self.arm_layout = RoundedComboBox()
            self.arm_layout.addItem('Y/A上下模式', 'ya')
            self.arm_layout.addItem('方向上下模式', 'dpad')
            self.arm_layout.addItem('摇杆上下控制', 'stick_z')
            self.arm_layout.setEnabled(self._task_name == 'arm_reach')
            self.arm_layout.currentIndexChanged.connect(
                lambda: self.radar.set_control_mode(self.arm_layout.currentData()))
            self.radar.set_control_mode(self.arm_layout.currentData())
            task_form.addRow('控制模式', self.arm_layout)

        from ..manual_rates import ManualRates
        self.speeds = ManualRates(linked_drag=self.gamepad)
        self.speeds.changed.connect(lambda: self._send_session('update'))
        task_form.addRow(self.speeds)

        axis_box.addLayout(task_form)

        # 3. Output Transport Group (mTLS Arm 5-way default + LSL fallback)
        tx_box = group(right_col, "控制输出")
        tx_form = QFormLayout()

        self.transport_combo = RoundedComboBox()
        self.transport_combo.addItem("SMbridge 输入流（mTLS）", "smbridge")
        self.transport_combo.addItem("机械臂 mTLS（--communication tls）", "tls")
        if not self.gamepad:
            self.transport_combo.addItem("机械臂配对 mTLS（--communication paired）", "paired")
            self.transport_combo.addItem("Task LSL 控制流", "lsl")
        default_tx = getattr(self._args, "transport", "smbridge")
        tx_idx = self.transport_combo.findData(default_tx)
        if tx_idx >= 0:
            self.transport_combo.setCurrentIndex(tx_idx)
        self.transport_combo.currentIndexChanged.connect(self._update_transport_fields)
        tx_form.addRow("传输方式", self.transport_combo)

        self._downstream_mtls = None
        self.source_tls = SourceTLSPanel(self._args)
        tx_form.addRow(self.source_tls)
        self.publication_label = QLabel(publication_status(None))
        tx_form.addRow('发布状态', self.publication_label)
        self._tx_form = tx_form

        tx_box.addLayout(tx_form)

        self.tx_connect_btn = QPushButton("连接执行端")
        self.tx_connect_btn.setStyleSheet(
            "QPushButton {background:#008e85;color:white;border-color:#008e85;}"
            "QPushButton:hover {background:#007970;}"
        )
        self.tx_connect_btn.clicked.connect(self._toggle_transport)
        tx_box.addWidget(self.tx_connect_btn)

        self._update_transport_fields()
        self.status.setText('就绪：自动检测 USB 或蓝牙手柄' if self.gamepad else '就绪：请选择串口并连接摇杆')

    def _probe_transport(self, cfg, timeout):
        from ..mtls import probe_peripheral_mtls
        from ..sm_bridge.paired_arm import probe_pairing
        probe = probe_pairing if self.transport_combo.currentData() == 'paired' else probe_peripheral_mtls
        return probe(cfg, timeout)

    def _update_transport_fields(self) -> None:
        is_tls = self.transport_combo.currentData() in ("tls", "paired")
        upstream = self.transport_combo.currentData() == 'smbridge'
        self._tx_form.setRowVisible(self.publication_label, upstream)
        self._tx_form.setRowVisible(self.source_tls, upstream)
        self.speeds.setVisible(True)
        self.tx_connect_btn.setText('发布到 SMbridge' if upstream else '连接执行端')
        if is_tls and self._downstream_mtls is None:
            self._downstream_mtls = DownstreamMTLSFields(
                self, self._tx_form, en=False, probe=self._probe_transport, resize_on_change=False,
                host=getattr(self._args, 'arm_host', '127.0.0.1'), port=getattr(self._args, 'arm_port', 18765),
                key_path=self._tls_paths['arm_key'], cert_path=self._tls_paths['arm_cert'], ca_path=self._tls_paths['arm_ca'])
        if self._downstream_mtls is not None:
            self._tx_form.setRowVisible(self._downstream_mtls.summary_container, is_tls)
            if not is_tls:
                self._downstream_mtls.retry.stop()
                self._downstream_mtls.advanced_toggle.setChecked(False)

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

    def _on_deadzone_changed(self, percent: float) -> None:
        self._mapper.deadzone = percent / 100
        self.settings.setValue('deadzone', self._mapper.deadzone)

    def _on_axis_option_changed(self) -> None:
        self._mapper.invert_x = self.invert_x_cb.isChecked()
        self._mapper.invert_y = self.invert_y_cb.isChecked()
        self._mapper.swap_xy = self.swap_xy_cb.isChecked()
        self._active_low = self.active_low_cb.isChecked()
        for key in ('invert_x', 'invert_y', 'swap_xy'):
            self.settings.setValue(key, getattr(self._mapper, key))
        self.settings.setValue('button_active_low', self._active_low)

    def _send_session(self, phase: str) -> None:
        rates = self.speeds.output_values(self._telemetry.control_status)
        if isinstance(self._arm_transport, ArmProtobufMTLSTransport):
            try:
                self._arm_transport.send_session(
                    phase,
                    manual_rates=rates,
                    fence_scene=self._fence_scene,
                    fence_revision=self._fence_rev,
                )
            except Exception:
                pass
        if self._lsl_transport is not None:
            try:
                self._lsl_transport.send_session(
                    phase,
                    active=self._signal_bridge.state.active,
                    manual_rates=rates,
                    fence_scene=self._fence_scene,
                    fence_revision=self._fence_rev,
                )
            except Exception:
                pass

    def _apply_fence(self, draft: dict) -> None:
        fence_store.save(draft)
        self._fence_scene = draft
        self._fence_rev = fence_revision(draft)
        self._send_session("update")
        self.status.setText("三维围栏已更新并同步")

    def _open_fence_editor(self) -> None:
        from ..fence.editor import FenceEditor

        FenceEditor(
            self,
            self._fence_scene,
            self._apply_fence,
            self._telemetry,
            self._language,
            self._workspace,
        ).exec()

    def _on_task_changed(self, task_name: str) -> None:
        if not task_name:
            return
        try:
            self._task_config = load_config(task_name)
            self._task_name = task_name
            if self.gamepad:
                self.arm_layout.setEnabled(task_name == 'arm_reach')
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
                    button_active_low=self._active_low,
                )
                if sample is not None:
                    with self._serial_lock:
                        self._latest_sample = sample
                        self._sample_at = time.monotonic()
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
        if self._manual_source or self._arm_transport is not None or self._lsl_transport is not None:
            self._disconnect_transport()
            return

        mode = self.transport_combo.currentData()
        if self.gamepad and self._home_stop:
            return
        try:
            if (self.gamepad and self._task_name == 'arm_reach' and self.arm_layout.currentData() == 'stick_z'
                    and (mode != 'smbridge' or not self.source_tls.output_mode.currentData())):
                raise ValueError('摇杆上下控制需要 SMbridge 手柄回归输出，以同时传输平移和体感姿态')
            if mode == 'smbridge':
                labels = GAMEPAD_FIELDS if self.gamepad else tuple(JOYSTICK_FIELDS.values())
                if self.source_tls.output_mode.currentData():
                    labels = regression.LABELS if self.gamepad else ('dx','dy','click')
                    if self.gamepad:
                        if self._task_name.startswith('quadrotor'):
                            self._regression = regression.DroneRegression()
                            labels = self._regression.labels
                        else:
                            self._regression = regression.GamepadRegression()
                self._manual_source = self.source_tls.start('manual-gamepad' if self.gamepad else 'manual-joystick', labels=labels)
                if not self._manual_source:
                    return
                self._manual_source.feedback_source_id = self._source_id
                self._telemetry.feedback_prefix = self._manual_source.feedback_prefix
                self.publication_label.setText(publication_status(self._manual_source))
            elif mode in ("tls", "paired"):
                ds = self._downstream_mtls.validate_and_build()
                cfg = ArmTLSConfig(
                    arm_host=ds.host,
                    arm_port=ds.port,
                    arm_ca=ds.ca_path,
                    arm_cert=ds.cert_path,
                    arm_key=ds.key_path,
                    arm_password=ds.password,
                )
                if mode == "tls":
                    if self.gamepad and self._task_name != 'arm_reach':
                        raise ValueError('机械臂直连需要 arm_reach 任务')
                    transport_type = GamepadArmTransport if self.gamepad else ArmProtobufMTLSTransport
                    self._arm_transport = transport_type(
                        cfg, task=self._task_name, source_id=self._source_id
                    )
                    self._arm_transport.send_session('update', fence_scene=self._fence_scene,
                        fence_revision=self._fence_rev, manual_rates=self.speeds.output_values(self._telemetry.control_status))
                    self.status.setText(f"已通过 Protobuf mTLS 连接机械臂：{cfg.arm_host}:{cfg.arm_port}")
                else:
                    self._arm_transport = ArmMTLSTransport(cfg, source_id=self._source_id)
                    self.status.setText(f"已通过配对 mTLS 连接机械臂：{cfg.arm_host}:{cfg.arm_port}")
            else:
                self._lsl_transport = TaskLSLTransport(self._task_config, source_id=self._source_id)
                self._send_session("update")
                self.status.setText(f"已启动 Task LSL 控制流：{self._task_name}")
        except Exception as exc:
            if self._arm_transport is not None:
                self._arm_transport.close()
                self._arm_transport = None
            title = '发布失败' if mode == 'smbridge' else '执行端连接失败'
            self._log_event(f'{title}：{exc}')
            QMessageBox.warning(self, title, str(exc))
            return

        self.tx_connect_btn.setText("停止发布" if self._manual_source else "断开执行端")
        self.transport_combo.setEnabled(False)
        if self.gamepad:
            self.arm_layout.setEnabled(False)
            self.task_combo.setEnabled(False)

    def _disconnect_transport(self) -> None:
        self._clear_alignment()
        self._trace_window.sample((), time.time())
        if self._manual_source:
            self._manual_source.close()
            self._manual_source = None
            self._telemetry.feedback_prefix = None
            self.source_tls.set_running(False)
        self._send_session("stop")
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
        if self.gamepad:
            self.arm_layout.setEnabled(self._task_name == 'arm_reach')
            self.task_combo.setEnabled(True)
        self._update_transport_fields()
        if self.transport_combo.currentData() == 'smbridge':
            self.publication_label.setText(publication_status(None))
            self.publication_label.setToolTip('')
        else:
            self.status.setText("执行端已断开")

    def _virtual_input(self, sample):
        self._virtual_sample = sample
        if sample is None:
            with self._serial_lock:
                self._latest_sample = JoystickSample(0.,0.,False)
                self._sample_at = time.monotonic()
        if hasattr(self, '_timer'):
            self._tick()

    def event(self, event):
        if event.type() in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide) and hasattr(self,'radar'):
            self.radar.cancel_gesture()
            if self._virtual_sample is not None:
                self._virtual_input(None)
        return super().event(event)

    def _log_event(self, text):
        self.action_log.appendPlainText(f'[{time.strftime("%H:%M:%S")}] {text}')

    def _log_changes(self, keys, action):
        if keys != self._logged_keys:
            self._log_event(action)
            self._logged_keys = keys
        if self.transport_combo.currentData() == 'smbridge':
            publication = (self.publication_label.text(), self.publication_label.toolTip())
            if publication != self._logged_publication:
                self._log_event(' · '.join(filter(None, publication)))
                self._logged_publication = publication
        if not self.gamepad and self.status.text() != self._logged_status:
            self._logged_status = self.status.text()
            self._log_event(self._logged_status)

    def _zero_attitude(self):
        self.motion_position = MotionPosition(self.motion_algorithm.currentData())
        self.gyro_plot.pose.start_calibration()
        self._tick()

    def _toggle_motion(self):
        attitude = self.motion_switch.isChecked()
        speed = self.speed_switch.isChecked()
        self.gyro_plot.setVisible(attitude)
        self.velocity_plot.setVisible(speed)
        self._usb.set_motion_enabled(attitude or speed)
        self._tick()

    def _reconnect_pad(self):
        self._usb.reconnect()
        self.motion_position = MotionPosition(self.motion_algorithm.currentData())
        self.gyro_plot.sample(None, None, time.monotonic())
        if hasattr(self, '_regression'):
            self._regression = type(self._regression)()
        self._tick()

    def _clear_alignment(self):
        self._align_id = None
        self._align_armed = False
        if self._manual_source:
            self._manual_source.gripper_align = None
        box = getattr(self, '_align_box', None)
        self._align_box = None
        if box:
            box.close()

    def _alignment_tick(self, physical, online):
        now = time.monotonic()
        keys = {k for k,v in physical.items() if v > .05}
        clicks = keys & {'l3','r3'}
        prev = getattr(self,'_align_clicks',set())
        self._align_clicks = clicks
        tx = self._arm_transport
        source = self._manual_source
        available = online and (isinstance(tx, GamepadArmTransport) or (source and source.connected))
        if not available or self._task_name != 'arm_reach':
            self._clear_alignment()
            return False
        rid = getattr(self,'_align_id',None)
        edge = clicks - prev
        if not rid:
            if not keys:
                self._align_armed = True
            if not getattr(self,'_align_armed',False) or not edge or len(keys)!=1:
                return False
            self._align_key = next(iter(edge))
            self._align_id = rid = uuid.uuid4().hex
            self._align_started = now
            self._align_route = self._telemetry.command_route()
            self._align_cmd = 'start'
            self._align_box = None
            self._log_event('L3：规划竖直向下' if self._align_key == 'l3' else 'R3：规划水平姿态')
        rates = self.speeds.output_values(self._telemetry.control_status)
        result = self._telemetry.atomic_snapshot(rid) or {}
        status = result.get('status')
        if status in ('failed','timed_out','cancelled','rejected','succeeded','timeout_stopping'):
            self._log_event('调姿：'+(result.get('message') or status))
            self._clear_alignment()
            return True
        if (keys - {self._align_key} or min(rates[:2]) <= 0 or now-self._align_started > 125
                or self._telemetry.command_route()!=self._align_route or (not status and now-self._align_started>1.5)
                or (status and not 0 <= time.time()-result['timestamp'] < 1.)):
            self._align_cmd = 'cancel'
        elif status and self._align_cmd == 'start':
            self._align_cmd = 'keepalive'
        message = result.get('message','')
        if self._align_cmd == 'keepalive' and message.startswith('确认调姿：'):
            if self._align_box is None:
                box = self._align_box = QMessageBox(QMessageBox.Icon.Question,'调姿偏差',
                    message+'\n接受法兰中心的这段位移？',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,self)
                box.setDefaultButton(QMessageBox.StandardButton.No)
                box.setEscapeButton(QMessageBox.StandardButton.No)
                box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
                def answered(code):
                    if self._align_id == rid:
                        self._align_cmd = 'confirm' if code == QMessageBox.StandardButton.Yes else 'cancel'
                box.finished.connect(answered)
                if self.isMinimized():
                    self.showNormal()
                box.open()
                box.raise_()
                box.activateWindow()
            elif self._align_key in edge:
                self._align_box.done(QMessageBox.StandardButton.Yes)
        mode = 'down' if self._align_key == 'l3' else 'horizontal'
        if source:
            source.gripper_align = (f'{rid}:{mode}:{self._align_cmd}',now)
        else:
            tx.align(rid, mode, self._align_cmd, rates, self._fence_rev)
        if self._align_cmd == 'cancel':
            self._log_event('调姿取消：未收到执行端回执，请检查转发和回传；使用 SMbridge 时需重启整个桥接进程'
                            if not status and now-self._align_started>1.5 else '调姿取消：操作中断、反馈过期或已拒绝偏差')
            self._clear_alignment()
        return True

    def _tick(self) -> None:
        if self._manual_source:
            self._manual_source.manual_rates = tuple(self.speeds.output_values(self._telemetry.control_status))
        if self.gamepad:
            physical = self._usb.poll(self._mapper.deadzone)
            self._home_stop = bool(physical.get('home') or (self._virtual_sample or {}).get('home'))
            if self._home_stop:
                self.motion_position = MotionPosition(self.motion_algorithm.currentData())
                self.velocity_plot.xyz = self.motion_position.command
                self.velocity_plot.update()
                if any(t is not None for t in (self._manual_source, self._arm_transport, self._lsl_transport)):
                    self._disconnect_transport()
                    self._log_event('Home 急停：手柄输出已关闭')
                return
            mode = self.arm_layout.currentData() if self._task_name == 'arm_reach' else None
            try:
                aligning = self._alignment_tick(physical, self._usb.pad is not None and self._virtual_sample is None)
            except (OSError, ValueError, RuntimeError) as exc:
                self._disconnect_transport()
                self.status.setText(f'调姿通信失败：{exc}')
                return
            commands = layout_fields(physical, mode) if mode else physical
            if isinstance(self._arm_transport, GamepadArmTransport) and not aligning:
                try:
                    self._arm_transport.update(commands, self._usb.pad is not None,
                        self.speeds.output_values(self._telemetry.control_status), self._fence_rev)
                except Exception as exc:
                    self._arm_transport.close()
                    self._arm_transport = None
                    self._disconnect_transport()
                    self.status.setText(f'机械臂发送失败，已断开：{exc}')
            fields = commands if self._virtual_sample is None else (
                layout_fields(self._virtual_sample, mode) if mode else self._virtual_sample)
            fields = fields or {'idle': 1.}
            self.radar.hardware = physical if self._virtual_sample is None else {}
            pad = self._usb.pad
            self.radar.grips = {name for key, name in ((0x224,'m1'), (0x225,'m2'))
                                if pad and key in pad.key_map}
            self.radar.update()
            self.usb_status.setText(self._usb.status)
            motion = self._usb.motion
            now = time.monotonic()
            pose = None
            if (motion and motion.last_axis_at is not None and now - motion.last_axis_at <= .25
                    and all(i in motion.axes for i in range(6))):
                acc = tuple(motion.axes[i] for i in (0, 1, 2))
                pose = self.gyro_plot.sample(tuple(motion.axes[i] for i in (3, 4, 5)),
                                             acc, now)
                if self.gyro_plot.pose.calibration is not None:
                    self.motion_status.setText('归零中，请保持手柄静止 1.5 秒')
                elif pose is None:
                    self.motion_status.setText('等待稳定的重力读数')
                else:
                    angles = pose.toEulerAngles()
                    self.motion_status.setText(f'X 上仰　{angles.x():+.1f}°\n'
                                               f'Y 左转　{angles.y():+.1f}°\n'
                                               f'Z 左倾　{angles.z():+.1f}°')
            else:
                self.gyro_plot.sample(None, None, time.monotonic())
                self.motion_status.setText('未收到体感数据' if self._usb.motion_enabled else '重力感应已关闭')
            self.zero_attitude_btn.setEnabled(pose is not None)
            if pose is not None:
                bias = self.gyro_plot.pose.bias.toTuple()
                gyro = tuple(motion.axes[i] - 16 * bias[j]
                             for j, i in enumerate((3, 4, 5)))
                self.motion_position.update(self.gyro_plot.pose.rotation, acc, now,
                                            self.gyro_plot.pose.gravity_world,
                                            gyro)
            else:
                self.motion_position = MotionPosition(self.motion_algorithm.currentData())
            command = self.motion_position.command if self.speed_switch.isChecked() else (0., 0., 0.)
            self.velocity_plot.xyz = command
            self.velocity_plot.update()
            if self.speed_switch.isChecked() and pose is not None:
                speed_text = '位移 XYZ (cm)\n' + '  '.join(f'{100*v:+.1f}' for v in self.motion_position.position.toTuple())
                self.motion_status.setText((self.motion_status.text() + '\n' if self.motion_switch.isChecked()
                                            else '') + speed_text)
            if not self.motion_switch.isChecked():
                pose = None
            if self._manual_source:
                if self._manual_source.regression:
                    if isinstance(self._regression, regression.GamepadRegression):
                        fields = self._regression.sample(fields, pose, self._mapper.deadzone,
                                                         command, stick_z=mode == 'stick_z')
                    else:
                        fields = self._regression.sample(fields, pose, self._mapper.deadzone)
                    fields['pad_present'] = float(pad is not None or self._virtual_sample is not None)
                if aligning:
                    fields = {'pad_present': 1., 'idle': 1.}
                self._manual_source.update_fields(fields)
                self.publication_label.setText(publication_status(self._manual_source))
                self.publication_label.setToolTip(self._manual_source.tls_error)
            self._trace_window.sample(fields,time.time())
            readout = ' + '.join(f'{k}: {v:.2f}' for k,v in fields.items())
            self.action_badge.setText(f'当前动作：{readout}')
            keys = frozenset(fields)
            self._log_changes(keys, '空闲' if 'idle' in fields else readout)
            self._refresh_traces(time.monotonic(),time.time())
            return
        if self._serial_error:
            err = self._serial_error
            self._serial_error = None
            self._stop_serial()
            self.status.setText(f"串口断开：{err}")

        with self._serial_lock:
            sample = self._latest_sample
            if self._manual_source and time.monotonic() - self._sample_at > .25:
                sample = JoystickSample(0., 0., False)

        cmd = self._mapper.map_sample(self._virtual_sample or sample)
        self._latest_command = cmd
        if self._manual_source:
            if self._manual_source.regression:
                dx, dy = velocity(cmd.x, cmd.y, deadzone=self._mapper.deadzone)
                fields = dict(dx=dx, dy=dy, click=float(cmd.button))
                self._manual_source.update_fields(fields)
                self._trace_window.sample(fields,time.time())
            else:
                self._manual_source.update(JOYSTICK_FIELDS[cmd.primary_action])
                self._trace_window.sample([JOYSTICK_FIELDS[cmd.primary_action]],time.time())
            self.publication_label.setText(publication_status(self._manual_source))
            self.publication_label.setToolTip(self._manual_source.tls_error)

        self.radar.set_state(
            x=cmd.x,
            y=cmd.y,
            button=cmd.button,
            deadzone=self._mapper.deadzone,
            active_keys=cmd.active_keys,
            invert_x=self._mapper.invert_x,
            invert_y=self._mapper.invert_y,
            swap_xy=self._mapper.swap_xy,
        )

        readout = _action_readout(cmd.active_keys)
        if self._manual_source and self._manual_source.regression:
            readout = f'当前速度：dx {dx:+.2f}  dy {dy:+.2f}  click {int(cmd.button)}'
        self.action_badge.setText(readout)
        self._log_changes(cmd.active_keys, readout if cmd.active_keys else '空闲')

        now = time.monotonic()
        wall_now = time.time()
        rates = self.speeds.output_values(self._telemetry.control_status)
        if self._arm_transport is not None:
            if (
                cmd.primary_action != self._last_sent_action
                or (now - self._last_tls_send_at) >= 0.05
            ):
                try:
                    if isinstance(self._arm_transport, ArmProtobufMTLSTransport):
                        self._arm_transport.send_action(
                            cmd.primary_action,
                            manual_rates=rates,
                            fence_revision=self._fence_rev,
                        )
                        self._trace_window.sample(self._arm_transport.active_signals, wall_now)
                    else:
                        self._arm_transport.send_action(cmd.primary_action, manual_rates=rates)
                        self._trace_window.sample([JOYSTICK_FIELDS[cmd.primary_action]],wall_now)
                    self._last_sent_action = cmd.primary_action
                    self._last_tls_send_at = now
                except Exception as exc:
                    self._disconnect_transport()
                    self.status.setText(f"mTLS 发送失败，已断开：{exc}")

        if self._lsl_transport is not None:
            events = self._signal_bridge.apply(cmd)
            active = self._signal_bridge.state.active
            for ev in events:
                self._lsl_transport.send_event(
                    ev, active, manual_rates=rates, fence_revision=self._fence_rev
                )
            for ev in self._signal_bridge.state.updates():
                self._lsl_transport.send_event(
                    ev, active, manual_rates=rates, fence_revision=self._fence_rev
                )
            self._trace_window.sample(active, wall_now)

        if (now - self._last_session_at) >= 0.5:
            if isinstance(self._arm_transport, ArmProtobufMTLSTransport) or self._lsl_transport is not None:
                self._send_session("alive")
            self._last_session_at = now

        self._refresh_traces(now,wall_now)

    def _refresh_traces(self,now,wall_now):
        if (now - self._last_chart_at) >= 0.1:
            if self._trace_window.isVisible():
                self._trace_window.render(wall_now)
            self._last_chart_at = now

    def _handle_close(self) -> None:
        self._timer.stop()
        if self._usb:
            self._usb.close()
        self._stop_serial()
        self._disconnect_transport()
        self._trace_window.close()
        self._workspace.close()
        self._telemetry.close()
        self.close()
        app = application()
        app.quit()


def run_gui(args=None) -> None:
    app = application()
    win = JoystickWindow(args)
    win.show()
    app.exec()

