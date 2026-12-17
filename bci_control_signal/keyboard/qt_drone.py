import math
from html import escape
from time import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout

from bci_control_signal.qt_ui import Plot, Window
from bci_control_signal.version import VERSION_STRING


class Status(QLabel):
    def configure(self, text=None, foreground=None, background=None, font=None, **_):
        if text is not None:
            self.setText(text)
        if font:
            face = self.font()
            face.setFamily(font[0])
            face.setPointSize(font[1])
            face.setBold('bold' in font[2:])
            if face != self.font():
                self.setFont(face)
        if foreground or background:
            self.setStyleSheet(
                (f"color:{foreground};" if foreground else "")
                + (f"background:{background};" if background else "")
            )


class DroneWindow(Window):
    def __init__(self, args, language):
        super().__init__("无人机控制台")
        self.setStyleSheet(
            "QMainWindow,QWidget#workspace {background:#eef1f4;} QGroupBox {border-color:#cfd6dd;margin:0;padding:0;}"
        )
        self.language = language
        self.header.removeWidget(self.heading)
        self.header.insertWidget(0, self.heading)
        lang = QPushButton()
        lang.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lang.clicked.connect(language.toggle)
        self.header.addWidget(lang)
        task_label = QLabel()
        task_label.setStyleSheet('background:#dceff1;color:#176b70;border-radius:5px;padding:3px 10px;')
        self.header.addWidget(task_label)
        self.banner = Status("手动控制模式  ·  定位已失效  ·  GO / 自动回栏已禁用")
        self.banner.setObjectName("manualNotice")
        self.banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(
            self.styleSheet()
            + "QLabel#manualNotice {background:#b83a3a;color:white;padding:8px;font-weight:bold;}"
        )
        self.body.addWidget(self.banner)
        self.banner.hide()
        row = QHBoxLayout()
        row.setSpacing(12)
        self.body.addLayout(row)
        self.status.hide()
        self.header.setContentsMargins(0, 4, 0, 10)
        def section_layout():
            frame = QFrame()
            frame.setObjectName('dronePanel')
            frame.setStyleSheet('QFrame#dronePanel {background:white;border:1px solid #cfd6dd;border-radius:8px;}')
            row.addWidget(frame)
            layout = QVBoxLayout(frame)
            layout.setContentsMargins(12, 10, 12, 10)
            return layout

        left, right, vision = (section_layout() for _ in range(3))
        fence_title, vision_title = QLabel(), QLabel()
        for layout, title in ((left, fence_title), (vision, vision_title)):
            title.setStyleSheet('font-size:12pt;font-weight:bold;color:#17212b;')
            layout.addWidget(title)
        captions = []

        def caption(layout, zh, en):
            label = QLabel()
            label.setWordWrap(True)
            layout.addWidget(label)
            captions.append((label, zh, en))

        caption(
            left,
            "无人机坐标系 · 仅绕 Z 轴旋转 · 拖动可见棱调整围栏"
            if args.view_3d
            else "无人机坐标系 · 原点为初始位置",
            "Drone frame · Z-axis rotation · drag visible edges to adjust"
            if args.view_3d
            else "Drone frame · origin is the initial position",
        )
        self.fence = Plot(420, 420)
        left.addWidget(self.fence)
        self.drag = Status()
        left.addWidget(self.drag)
        left.addStretch()
        section = QFrame()
        section.setMinimumWidth(428)
        section.setObjectName("telemetrySection")
        section.setStyleSheet("QFrame#telemetrySection {background:#f7f8fa;border:1px solid #cfd6dd;border-radius:6px;} QLabel {background:white;}")
        right.addWidget(section)
        readings = QVBoxLayout(section)
        readings.setContentsMargins(10, 6, 10, 6)
        readings.setSpacing(0)
        self.battery = Plot(220, 42)
        readings.addWidget(self.battery, 0, Qt.AlignmentFlag.AlignHCenter)
        self.telemetry = Status(language.translate("等待无人机遥测", "Waiting for drone telemetry"))
        self.safety = Status()
        for label, height in ((self.telemetry, 36), (self.safety, 22)):
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumHeight(height)
            readings.addWidget(label)
        self.altitude = Plot(420, 112)
        right.addWidget(self.altitude)
        self.altitude.setVisible(not args.view_3d)
        caption(right, "定位状态", "Localization Status")
        self.location = QLabel()
        self.location.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.location.setMinimumHeight(6 * self.location.fontMetrics().lineSpacing())
        self.location.setWordWrap(True)
        right.addWidget(self.location)
        caption(
            right,
            (
                "拖动三维围栏可见棱调整 X/Y/Z 边界"
                if args.view_3d
                else "拖动 XY 围栏边沿或角点，以及高度围栏上下边沿"
            )
            + "\nR 重置系统　·　Escape 退出",
            (
                "Drag visible edges to adjust X/Y/Z bounds"
                if args.view_3d
                else "Drag XY edges or corners and altitude bounds"
            )
            + "\nR reset · Escape exit",
        )
        right.addStretch()
        self.images = []
        visual_row = QHBoxLayout()
        vision.addLayout(visual_row)
        for width, height, zh, en in [
            (300, 400, "拼接地图", "Stitched Map"),
            (180, 240, "相机回传", "Camera Feed"),
        ]:
            column = QVBoxLayout()
            column.setAlignment(Qt.AlignmentFlag.AlignTop)
            visual_row.addLayout(column)
            caption(column, zh, en)
            label = QLabel()
            label.setFixedSize(width, height)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet("background:#20262c")
            column.addWidget(label)
            self.images.append(label)
        self.feed = QLabel()
        self.feed.setWordWrap(True)
        self.feed.setFixedWidth(180)
        column.addWidget(self.feed)
        vision.addStretch()
        direct = getattr(args, 'communication', None) == 'smbridge'
        if direct:
            from PySide6.QtCharts import QChart, QChartView, QLineSeries
            from time import monotonic
            self.trace_start = monotonic()
            self.fence_dialog = QDialog(self)
            QVBoxLayout(self.fence_dialog).addWidget(left.parentWidget())
            self.trace_dialog = QDialog(self)
            traces = QVBoxLayout(self.trace_dialog)
            self.charts = []
            for names, unit in [(('h', 'tof'), 'cm'), (('pitch', 'roll', 'yaw'), '°')]:
                chart = QChart()
                series = {}
                for name in names:
                    line = QLineSeries()
                    line.setName(name)
                    chart.addSeries(line)
                    series[name] = line
                chart.createDefaultAxes()
                chart.axes(Qt.Orientation.Horizontal)[0].setTitleText('s')
                chart.axes(Qt.Orientation.Vertical)[0].setTitleText(unit)
                traces.addWidget(QChartView(chart))
                self.charts.append((chart, series))
            self.trace_dialog.resize(640, 480)
            fence_button, traces_button = QPushButton(), QPushButton()
            for button, dialog in ((fence_button, self.fence_dialog), (traces_button, self.trace_dialog)):
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                self.header.addWidget(button)
                button.clicked.connect(dialog.show)

        def translate(selected):
            if direct:
                for button, dialog, zh, en in ((fence_button, self.fence_dialog, '电子围栏', 'Electronic fence'),
                    (traces_button, self.trace_dialog, '实时曲线', 'Live traces')):
                    button.setText(language.translate(zh, en))
                    dialog.setWindowTitle(button.text())
            lang.setText("EN" if selected == "zh" else "中文")
            task_label.setText(language.translate('任务  ', 'Task  ') + args.task)
            title = language.translate("无人机控制台", "Drone Console")
            self.heading.setText(title)
            self.setWindowTitle(f"{title} · v{VERSION_STRING}")
            for label, zh, en in captions:
                label.setText(language.translate(zh, en))
            for layout, zh, en in [
                (
                    fence_title,
                    "三维安全围栏" if args.view_3d else "XY 安全围栏",
                    "3D Safety Fence" if args.view_3d else "XY Safety Fence",
                ),
                (
                    vision_title,
                    "三维任务视觉" if args.view_3d else "任务视觉",
                    "3D Task Vision" if args.view_3d else "Task Vision",
                ),
            ]:
                layout.setText(language.translate(zh, en))

        language.add_listener(translate)
        self.set_disconnected(had_frame=False)
        self.resize(min(1520, self.screen().availableGeometry().width() - 20), 790)

    def display_frame(self, frame):
        for label, array in zip(
            self.images,
            (
                frame.map_rgb,
                frame.camera_overlay_rgb
                if frame.camera_overlay_rgb is not None
                else frame.camera_rgb,
            ),
            strict=True,
        ):
            a = array.copy(order="C")
            image = QImage(
                a.data, a.shape[1], a.shape[0], a.strides[0], QImage.Format.Format_RGB888
            )
            ratio = label.devicePixelRatioF()
            pixmap = QPixmap.fromImage(image).scaled(
                label.size() * ratio,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            pixmap.setDevicePixelRatio(ratio)
            label.setPixmap(pixmap)
        self.feed.setText(
            f"{frame.status}\n下视帧  {frame.camera_rgb.shape[1]} × {frame.camera_rgb.shape[0]} × {frame.camera_rgb.shape[2]}\n"
            f"地图候选  {frame.fused_keyframes + frame.rejected_keyframes + frame.skipped_keyframes}\n"
            f"接受  {frame.fused_keyframes}  |  拒绝  {frame.rejected_keyframes}  |  冗余  {frame.skipped_keyframes}\n覆盖  {frame.coverage:.1%}"
        )
        self.feed.setStyleSheet("color:#166534;background:#ecfdf5;padding:8px;")

    def record_telemetry(self, sample):
        from time import monotonic
        stamp = monotonic() - self.trace_start
        for chart, series in self.charts:
            values = []
            for name, line in series.items():
                line.append(stamp, getattr(sample, name))
                while line.count() and line.at(0).x() < stamp - 30:
                    line.removePoints(0, 1)
                values.extend(p.y() for p in line.points())
            chart.axes(Qt.Orientation.Horizontal)[0].setRange(max(0, stamp - 30), max(30, stamp))
            chart.axes(Qt.Orientation.Vertical)[0].setRange(min(values)-1, max(values)+1)

    def set_disconnected(self, *, had_frame):
        self.feed.setText(
            self.language.translate(
                "视觉流中断 · 保留最后画面", "Visual stream interrupted · keeping last frame"
            )
            if had_frame
            else self.language.translate("等待执行端视觉流", "Waiting for visual stream")
        )
        self.feed.setStyleSheet(
            "color:#991b1b;background:#fee2e2;padding:8px;"
            if had_frame
            else "color:#66727f;background:#f7f8fa;padding:8px;"
        )

    def location_status(self, lines, colored_lines=None):
        colors = {
            "quality_pass": "#166534",
            "quality_partial": "#1d4ed8",
            "quality_stop": "#991b1b",
        }
        self.location.setText(
            "<br>".join(
                f'<span style="color:{colors.get((colored_lines or {}).get(i), "#243954")}">{escape(line)}</span>'
                for i, line in enumerate(lines)
            )
        )

    def confirm_exit(self):
        box = QMessageBox(self)
        box.setWindowTitle("无人机尚未降落")
        box.setText("当前遥测显示无人机仍在空中。")
        land = box.addButton("降落并退出", QMessageBox.ButtonRole.AcceptRole)
        leave = box.addButton("仅退出控制", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("返回手动操控", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return (
            True if box.clickedButton() == land else False if box.clickedButton() == leave else None
        )


def askyesno(title, text, *, parent):
    return (
        QMessageBox.question(
            parent,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        == QMessageBox.StandardButton.Yes
    )


class SafetyAlert(QDialog):
    def __init__(self, parent, on_manual_control):
        super().__init__(parent)
        self.callback = on_manual_control
        self.setWindowTitle("自动控制已停止：需要手动操控")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 18)
        layout.addWidget(QLabel("系统已清零自动运动、电子围栏回栏和 GO 指令。"))
        self.reason = QLabel()
        self.reason.setTextFormat(Qt.TextFormat.PlainText)
        self.reason.setStyleSheet("color:#991b1b;")
        self.reason.setWordWrap(True)
        layout.addWidget(self.reason)
        self.count = QLabel()
        self.count.setStyleSheet("color:#b45309;font-size:13pt;font-weight:bold;")
        layout.addWidget(self.count)
        self.manual = QPushButton("进入手动操控")
        layout.addWidget(self.manual)
        self.manual.clicked.connect(self.acknowledge)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

    def request(self, event):
        if self.isVisible():
            return
        allowed = bool(event.get("allow_control_during_countdown", False))
        self.manual.setEnabled(not allowed)
        self.setModal(not allowed)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, allowed)
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, allowed)
        self.deadline = float(event.get("timestamp", time())) + float(
            event.get("countdown_seconds", 20)
        )
        reason = str(event.get("error") or event.get("reason") or "").strip().splitlines()
        self.reason.setText("报错原因：" + (reason[0][:600] if reason else "未知自动控制错误"))
        self.show()
        self.timer.start(200)
        self.poll()

    def poll(self):
        if self.isVisible():
            left = math.ceil(self.deadline - time())
            self.count.setText(f"保护性降落倒计时：{max(0, left)} 秒")
            if left <= 0:
                self.timer.stop()
                self.hide()

    def reject(self):
        pass

    def closeEvent(self, e):
        e.ignore()

    def acknowledge(self):
        if self.manual.isEnabled():
            self.timer.stop()
            self.hide()
            self.callback()
