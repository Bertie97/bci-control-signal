"""Qt arm console; commands use the existing arm lease and action runner."""

import copy
import json
import math
import uuid
from time import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QCheckBox,
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QLineEdit,
    QListWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QPushButton,
    QSlider,
    QScrollArea,
    QSizePolicy,
    QWidget,
    QVBoxLayout,
)

from bci_control_signal.actions import catalog, i18n
from bci_control_signal.actions.runner import ActionRunner
from bci_control_signal.qt_ui import ASSETS, Plot, RoundedComboBox, Window, application, group

from .arm_telemetry import TelemetrySource
from .arm_modes import CONTROL_MODE_NAMES, TOOL_MAPPING, THIRD_POSITION_MAPPING, THIRD_ORIENTATION_MAPPING, TOOL_HINTS, THIRD_HINTS
from ..fence import store as fence_store
from ..fence.geometry import revision
from .arm_workspace import WorkspaceSource, draw_section
from .language import LanguageState
from .physical_keys import PhysicalKeyGuard, X11Keys
from .qt_traces import Traces
from .state import SignalState


GRIPPER = {'gripper_open', 'gripper_close', 'gripper_cycle'}


def manual_key_policy(mode, key, mapping, active):
    """Return (accept key, allow library binding, release previous motion)."""
    active = set(active) - GRIPPER
    if mapping.get(key, {}).get('signal') in GRIPPER:
        return True, False, False
    if mode in (1, 2):
        if mode == 1 or key in mapping:
            return key in mapping, mode == 2, bool(active and mapping.get(key, {}).get('signal') not in active)
    wrist = {'j7_ccw', 'j7_cw'}
    wrist_key = key in ('f', 'g') and key in mapping
    release = (wrist_key and bool(set(active) - wrist)) or (
        key in mapping and not wrist_key and bool(wrist.intersection(active))
    )
    return True, key not in ('r', 't', 'f', 'g'), release


class Library(QDialog):
    def __init__(self, parent, start, runner, source, path=catalog.DEFAULT_PATH):
        super().__init__(parent)
        self.setWindowTitle("机械臂 · 动作库")
        self.language = 'zh'
        self.resize(1280, 960)
        self.setStyleSheet('''
            QDialog {background:#e7f3f4;}
            QLabel,QGroupBox,QPushButton {color:#104b53;}
            QPushButton[role="primary"] {background:#008e85;color:white;border-color:#008e85;}
            QPushButton[role="primary"]:hover {background:#007970;}
            QPushButton[role="stop"] {background:#fff5f3;color:#ae3930;border-color:#dc877e;}
            QPushButton[role="stop"]:hover {background:#ffe5e1;}
            QHeaderView::section {background:#eff6f6;color:#104b53;border:0;padding:6px;font-weight:bold;}
            QDoubleSpinBox:disabled {background:#f3f5f5;color:#859397;}
        ''')
        self.path = path
        self.data = catalog.load(path)
        self.runner, self.source = runner, source
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 10)
        header = QHBoxLayout()
        layout.addLayout(header)
        heading = QLabel('动作库')
        heading.setStyleSheet('color:#104b53;font-weight:bold;font-size:18pt;')
        header.addWidget(heading)
        logo = QLabel()
        ratio = self.devicePixelRatioF()
        pix = QPixmap(str(ASSETS/'active-intelligence-lockup.png')).scaledToHeight(round(36*ratio), Qt.TransformationMode.SmoothTransformation)
        pix.setDevicePixelRatio(ratio)
        logo.setPixmap(pix)
        header.addWidget(logo)
        self.status = QLabel()
        header.addWidget(self.status)
        header.addStretch()
        self.button(header, "执行当前流程", lambda: start(self.draft())).setProperty('role', 'primary')
        self.button(header, "停止 / 取消流程 (Esc)", lambda: runner.cancel("操作员取消")).setProperty('role', 'stop')
        row = QHBoxLayout()
        layout.addLayout(row)
        side = group(row, "我的动作")
        side.parentWidget().setFixedWidth(205)
        side.addWidget(QLabel('选择动作，编辑执行顺序'))
        self.choices = QListWidget()
        self.choices.setMaximumWidth(220)
        side.addWidget(self.choices)
        self.button(side, "新建动作", lambda: self.load_action(-1))
        self.button(side, "删除选中动作", self.delete_action)
        main = group(row, "")
        meta = QHBoxLayout()
        main.addLayout(meta)
        self.name, self.key = QLineEdit(), QLineEdit()
        self.name.setMaximumWidth(210)
        self.key.setMaximumWidth(50)
        self.key.setMaxLength(1)
        for title, field in [("名称", self.name), ("快捷键（可留空）", self.key)]:
            meta.addWidget(QLabel(title))
            meta.addWidget(field)
        meta.addStretch()
        self.button(meta, "保存动作库", self.save_action).setProperty('role', 'primary')
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(["顺序", "对象", "操作", "目标 / 变化量", "衔接", "腕部 °"])
        for i, width in enumerate((60, 120, 155)):
            self.tree.setColumnWidth(i, width)
        main.addWidget(self.tree, 1)
        controls = QHBoxLayout()
        main.addLayout(controls)
        for label, fn in [
            ("上移", lambda: self.move(-1)),
            ("下移", lambda: self.move(1)),
            ("删除指令", self.remove_step),
        ]:
            self.button(controls, label, fn)
        controls.addStretch()
        main.addWidget(QLabel('指令编辑'))
        form = QHBoxLayout()
        main.addLayout(form)
        self.kind, self.target, self.mode = RoundedComboBox(), RoundedComboBox(), RoundedComboBox()
        self.kind.addItems(["关节角度", "空间位姿"])
        for label, box in [("类型", self.kind), ("对象", self.target), ("操作", self.mode)]:
            form.addWidget(QLabel(label))
            form.addWidget(box, 1)
        self.values = []
        self.execution = RoundedComboBox()
        self.execution.addItems(['之后 / After', '同时 / With previous'])
        form.addWidget(self.execution)
        self.use_wrist = QCheckBox('J7 °')
        self.wrist = QDoubleSpinBox()
        self.wrist.setRange(-720, 720)
        form.addWidget(self.use_wrist)
        form.addWidget(self.wrist)
        self.axes = []
        values = QHBoxLayout()
        main.addLayout(values)
        for title in ("X mm", "Y mm", "Z mm", "Rx °", "Ry °", "Rz °"):
            block = QVBoxLayout()
            values.addLayout(block)
            axis = QLabel(title)
            self.axes.append(axis)
            block.addWidget(axis)
            field = QDoubleSpinBox()
            field.setRange(-5000, 5000)
            field.setDecimals(6)
            block.addWidget(field)
            self.values.append(field)
        self.limits = {}
        limits = QHBoxLayout()
        main.addLayout(limits)
        for key, title, hi, value in [
            ("speed_mm_s", "线速度上限 mm/s", 100, 20),
            ("angular_speed_deg_s", "角速度上限 °/s", 20, 10),
            ("timeout_s", "超时 s", 300, 60),
        ]:
            field = QDoubleSpinBox()
            field.setRange(1, hi)
            field.setValue(value)
            limits.addWidget(QLabel(title))
            limits.addWidget(field)
            self.limits[key] = field
        edit = QHBoxLayout()
        main.addLayout(edit)
        self.capture_button = self.button(edit, "获取当前", self.capture)
        values.addWidget(self.capture_button, 0, Qt.AlignmentFlag.AlignBottom)
        self.button(edit, "追加指令", lambda: self.store(False)).setProperty('role', 'primary')
        self.button(edit, "更新选中指令", lambda: self.store(True))
        edit.addStretch()
        guide = QLabel(i18n.EDITOR_GUIDE)
        guide.setWordWrap(True)
        main.addWidget(guide)
        self.path_label = QLabel()
        self.path_label.setWordWrap(True)
        layout.addWidget(self.path_label)
        self.kind.currentIndexChanged.connect(self.fields)
        self.mode.currentIndexChanged.connect(self.refresh_capture)
        self.tree.currentItemChanged.connect(self.select_step)
        self.choices.currentRowChanged.connect(self.load_action)
        self.fields()
        self.reload(-1)
        self.fixed_text = [(w.setText, w.text()) for cls in (QPushButton, QLabel)
                           for w in self.findChildren(cls) if w.text() in i18n.TEXT and w not in self.axes]
        self.fixed_text.extend((w.setTitle, w.title()) for w in self.findChildren(QGroupBox))
        self.set_language('zh')

    def display(self, text):
        return i18n.translate(text, self.language)

    def set_language(self, selected):
        self.language = selected
        self.setWindowTitle(self.display('机械臂 · 动作库'))
        self.path_label.setText(self.display(f'配置保存：{self.path}'))
        for setter, text in self.fixed_text:
            setter(self.display(text))
        self.tree.setHeaderLabels([self.display(s) for s in ('顺序', '对象', '操作', '目标 / 变化量', '衔接', '腕部 °')])
        for index, text in enumerate(('关节角度', '空间位姿')):
            self.kind.setItemText(index, self.display(text))
        pose = self.kind.currentIndex() == 1
        if pose:
            self.target.setItemText(self.target.findData('end'), self.display('末端'))
        self.axes[0].setText('X mm' if pose else self.display('角度 °'))
        for i in range(self.mode.count()):
            self.mode.setItemText(i, self.display(self.verbs[self.mode.itemData(i)]))
        for i, step in enumerate(self.steps):
            item = self.tree.topLevelItem(i)
            item.setText(1, self.display('末端') if step['target'] == 'end' else step['target'])
            item.setText(2, self.display(self.verbs[step['mode']]))
            item.setText(4, self.display('同时' if step.get('execution') == 'with_previous' else '之后'))
        self.refresh_capture()

    verbs = {'absolute': '直线移动到', 'relative': '相对位移', 'set': '变更为', 'increase': '增加', 'decrease': '减少'}

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if not event.isAutoRepeat():
                self.runner.cancel("操作员取消")
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self.runner.cancel("动作库窗口关闭，流程已取消")
        event.accept()

    def button(self, layout, title, fn):
        button = QPushButton(title)
        button.setAutoDefault(False)
        layout.addWidget(button)

        def invoke():
            try:
                fn()
            except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
                QMessageBox.warning(self, self.display("动作库"), self.display(str(exc)))

        button.clicked.connect(invoke)
        return button

    def refresh_capture(self):
        mode = self.mode.currentData()
        self.capture_button.setText(self.display('重置' if mode == 'relative' else '获取当前'))
        self.capture_button.setEnabled(mode in ('set', 'absolute', 'relative'))

    def fields(self):
        pose = self.kind.currentIndex() == 1
        previous = self.target.currentData()
        self.target.clear()
        for i in range(1, 8):
            self.target.addItem(f'J{i}', f'J{i}')
        if pose:
            self.target.addItem(self.display('末端'), 'end')
        self.target.setCurrentIndex(max(0, self.target.findData(previous)))
        self.mode.clear()
        for name, code in (
            [("直线移动到", "absolute"), ("相对位移", "relative")]
            if pose
            else [("变更为", "set"), ("增加", "increase"), ("减少", "decrease")]
        ):
            self.mode.addItem(self.display(name), code)
        self.axes[0].setText("X mm" if pose else self.display("角度 °"))
        for axis, field, title in zip(self.axes[1:], self.values[1:], ('Y mm', 'Z mm', 'Rx °', 'Ry °', 'Rz °')):
            axis.setText(title if pose else '')
            field.setEnabled(pose)

    def capture(self):
        mode = self.mode.currentData()
        if mode == "relative":
            values = [0] * 6
        elif mode in ("set", "absolute"):
            sample = self.source.current_state()
            name = self.target.currentData()
            index = None if name == "end" else int(name[1:]) - 1
            if mode == "set":
                values = [sample["joint_deg"][index]]
            else:
                p = sample["pose"] if index is None else sample["joint_poses"][index]
                if len(p) != 6 or not all(math.isfinite(x) for x in p):
                    raise ValueError("实测位姿无效")
                values = [x * 1000 for x in p[:3]] + [math.degrees(x) for x in p[3:]]
                if index is None:
                    joints = sample.get('joint_deg') or []
                    self.use_wrist.setChecked(len(joints) == 7)
                    if len(joints) == 7:
                        self.wrist.setValue(joints[6])
        else:
            return
        for field, value in zip(self.values, values):
            field.setValue(value)

    def store(self, replace):
        target = self.target.currentData()
        step = dict(
            target=target,
            mode=self.mode.currentData(),
            **{k: f.value() for k, f in self.limits.items()},
        )
        if self.kind.currentIndex():
            step.update(kind="pose", pose_mm_deg=[f.value() for f in self.values])
            if target == 'end' and self.use_wrist.isChecked():
                step['wrist_deg'] = self.wrist.value()
        else:
            step.update(kind="joint_angle", value_deg=self.values[0].value())
        step['execution'] = 'with_previous' if self.execution.currentIndex() else 'after'
        step = catalog.validate_step(step)
        i = self.tree.currentIndex().row() if replace else len(self.steps)
        if i < 0:
            raise ValueError("请先选中待更新指令")
        self.steps[i : i + 1] = [step]
        self.draw_steps(i)

    def draw_steps(self, selected=-1):
        self.tree.clear()
        for i, s in enumerate(self.steps):
            verb = {
                "set": "变更为",
                "increase": "增加",
                "decrease": "减少",
                "absolute": "直线移动到",
                "relative": "相对位移",
            }[s["mode"]]
            QTreeWidgetItem(
                self.tree,
                [
                    str(i + 1),
                    self.display("末端") if s["target"] == "end" else s["target"],
                    self.display(verb),
                    f"{s['value_deg']:g}°" if s['kind'] == 'joint_angle'
                    else ', '.join(f'{v:g}' for v in s['pose_mm_deg']),
                    self.display('同时' if s.get('execution') == 'with_previous' else '之后'),
                    f"{s['wrist_deg']:g}°" if s.get('wrist_deg') is not None else '',
                ],
            )
        if selected >= 0:
            self.tree.setCurrentItem(self.tree.topLevelItem(selected))

    def select_step(self, item):
        if not item:
            return
        s = self.steps[self.tree.indexOfTopLevelItem(item)]
        self.execution.setCurrentIndex(int(s.get('execution') == 'with_previous'))
        self.use_wrist.setChecked(s.get('wrist_deg') is not None)
        self.wrist.setValue(s.get('wrist_deg') or 0)
        self.kind.setCurrentIndex(int(s["kind"] == "pose"))
        self.target.setCurrentIndex(self.target.findData(s["target"]))
        self.mode.setCurrentIndex(self.mode.findData(s["mode"]))
        for f, v in zip(self.values, s.get("pose_mm_deg", [s.get("value_deg")])):
            f.setValue(v)
        for (key, field), default in zip(self.limits.items(), (20, 10, 60)):
            field.setValue(s.get(key, default))

    def move(self, delta):
        i = self.tree.currentIndex().row()
        if i >= 0 and 0 <= i + delta < len(self.steps):
            self.steps.insert(i + delta, self.steps.pop(i))
            self.draw_steps(i + delta)

    def remove_step(self):
        i = self.tree.currentIndex().row()
        if i >= 0:
            self.steps.pop(i)
            self.draw_steps()

    def load_action(self, i):
        action = self.data["actions"][i] if i >= 0 else {}
        self.selected_id = action.get("id")
        self.name.setText(action.get("name", ""))
        self.key.setText(action.get("key", ""))
        self.steps = copy.deepcopy(action.get("steps", []))
        if i < 0:
            self.choices.setCurrentRow(-1)
        self.draw_steps()

    def draft(self):
        action = dict(
            id=self.selected_id or str(uuid.uuid4()),
            name=self.name.text().strip(),
            key=self.key.text().strip().lower(),
            steps=copy.deepcopy(self.steps),
        )
        return catalog.validate_catalog({"schema_version": 1, "actions": [action]})["actions"][0]

    def save_action(self):
        action = self.draft()
        actions = [a for a in self.data["actions"] if a["id"] != action["id"]] + [action]
        candidate = dict(self.data, actions=actions)
        catalog.save(candidate, self.path)
        self.data = candidate
        self.reload(len(actions) - 1)

    def delete_action(self):
        if (
            self.selected_id
            and QMessageBox.question(self, self.display("删除动作"), self.display("删除选中动作？"))
            == QMessageBox.StandardButton.Yes
        ):
            candidate = dict(
                self.data, actions=[a for a in self.data["actions"] if a["id"] != self.selected_id]
            )
            catalog.save(candidate, self.path)
            self.data = candidate
            self.reload(-1)

    def reload(self, index):
        self.choices.blockSignals(True)
        self.choices.clear()
        self.choices.addItems(
            [a["name"] + (f"  [{a['key']}]" if a.get("key") else "") for a in self.data["actions"]]
        )
        self.choices.setCurrentRow(index)
        self.choices.blockSignals(False)
        self.load_action(index)


class KeyGroups(QWidget):
    """Read-only indicators for the configured keyboard signals."""
    def __init__(self, mapping, english=False):
        super().__init__()
        layout=QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        self.keys={}
        self.labels = []
        self.active=frozenset()
        self.setStyleSheet('QLabel[keycap="true"] {background:#f0f8f8;color:#167d8d;border-radius:4px;font-weight:bold;} QLabel[held="true"] {background:#167d8d;color:white;}')
        symbols={'Up':'↑','Down':'↓','Left':'←','Right':'→'}
        for zh,en,rows in [
            ('平移','Translation',[('w','s','前进 / 后退','Forward / backward'),('a','d','向左 / 向右','Left / right'),('Up','Down','上升 / 下降','Ascend / descend')]),
            ('姿态','Orientation',[('Left','Right','偏航向左 / 向右','Yaw left / right'),('q','e','俯仰向上 / 向下','Pitch up / down')]),
            ('夹爪','Gripper',[('r','t','夹爪张开 / 合拢','Gripper open / close')]),
            ('腕部','Wrist',[('f','g','J7 逆转 / 顺转','J7 CCW / CW')]),
        ]:
            heading=QLabel(en if english else zh)
            self.labels.append((heading, zh, en))
            heading.setStyleSheet('color:#104b53;font-weight:bold;')
            layout.addWidget(heading)
            for first,second,title,translation in rows:
                row=QHBoxLayout();layout.addLayout(row)
                for key in (first,second):
                    cap=QLabel(symbols.get(key,key.upper()))
                    cap.setFixedSize(32,22)
                    cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    cap.setProperty('keycap',True)
                    cap.setProperty('held',False)
                    if key in mapping:
                        signal=mapping[key]['signal']
                        self.keys.setdefault(signal,[]).append(cap)
                        cap.setToolTip(signal)
                    else:
                        cap.setEnabled(False)
                    row.addWidget(cap)
                label = QLabel(translation if english else title)
                row.addWidget(label, 1)
                self.labels.append((label, title, translation))

    def set_language(self, selected):
        for label, zh, en in self.labels:
            label.setText(en if selected == 'en' else zh)

    def update_active(self, signals):
        current=frozenset(signals)
        for signal in current ^ self.active:
            for cap in self.keys.get(signal,()):
                cap.setProperty('held',signal in current)
                cap.style().unpolish(cap)
                cap.style().polish(cap)
                cap.update()
        self.active=current


def run(args, config, outlet):
    app = application()
    language = LanguageState('zh' if args.lang == 'ch' else 'en')
    tr = language.translate
    def caption_label(layout, zh, en):
        label = QLabel()
        label.setWordWrap(True)
        layout.addWidget(label)
        language.add_listener(lambda _: label.setText(tr(zh, en)))
    window = Window("RM75 键盘控制器" if args.lang == "ch" else "RM75 Keyboard Controller")
    window.setStyleSheet('''
        QMainWindow,QWidget#workspace {background:#e7f3f4;}
        QLabel,QGroupBox,QPushButton {color:#104b53;}
        QGroupBox {border-color:#cce2e4;}
        QGroupBox::title {color:#104b53;font-weight:bold;}
    ''')
    window.centralWidget().layout().setContentsMargins(24, 18, 24, 18)
    window.header.setContentsMargins(4, 4, 0, 8)
    window.header.setSpacing(12)
    window.status.setStyleSheet('color:#008e85;')
    window.resize(1180, 790)
    state = SignalState(config["mappings"], clock=time)
    protocol = getattr(args, 'communication', 'lsl').upper()
    scene = fence_store.load()
    fence_rev = revision(scene)
    orientation = False
    hidden_mode = False
    hidden_joint = None
    r_pressed = None
    send_error = ''
    recovery_request = None
    recovery_deadline = 0.0
    recovery_epoch = None
    prompted = None
    source = args._source_id
    telemetry = TelemetrySource(config["stream_name"], source, args.task)
    workspace = WorkspaceSource(config["stream_name"], source, args.task)
    switch_row = QHBoxLayout()
    window.body.addLayout(switch_row)
    wave = QPushButton()
    wave.setFixedSize(48,48)
    wave.setAccessibleName("全关节正余弦往返")
    switch_row.addWidget(wave)
    caption = QLabel()
    caption.setWordWrap(True)
    caption.setStyleSheet('color:#176b70;font-size:13pt;')
    switch_row.setContentsMargins(2, 8, 0, 8)
    switch_row.addWidget(caption, 1)
    def switch_state(state, force=False):
        if wave.property('motionState') == state and not force:
            return
        wave.setProperty('motionState', state)
        text, fill = {'off':('已关闭','#d0e5e6'), 'pending':('检查轨迹中','#78bcb6'), 'running':('已开启','#007a73')}[state]
        wave.setText('●' if state == 'running' else '○')
        wave.setStyleSheet(f'QPushButton {{background:{fill};color:{"#104b53" if state == "off" else "white"};border:2px solid #008e85;border-radius:24px;padding:0;font-size:20pt;}} QPushButton:focus {{border-color:#104b53;}}')
        caption.setText(f'全关节正余弦往返 · {text}（点击切换）\n摆幅 ≤ ±5° · 周期 ≥ 12 秒 · 关闭 / 空格 / 手动接管可停止')
        if language.language == 'en':
            label = {'off':'Off', 'pending':'Checking trajectory', 'running':'On'}[state]
            caption.setText(f'All-joint oscillation · {label} (click to toggle)\nAmplitude ≤ ±5° · Period ≥ 12 s · Stop with toggle, Space or manual control')
    switch_state('off')
    row = QHBoxLayout()
    window.body.addLayout(row)
    left = group(row, "末端安全间隙")
    right_box = group(row, "键盘操作")
    key_scroll = QScrollArea()
    key_scroll.setWidgetResizable(True)
    key_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    key_body = QWidget()
    key_body.setStyleSheet('background:white;')
    right = QVBoxLayout(key_body)
    right.setAlignment(Qt.AlignmentFlag.AlignTop)
    key_scroll.setWidget(key_body)
    right_box.addWidget(key_scroll)
    row.setStretch(0,1)
    row.setStretch(1,1)
    caption_label(left, "可达域截面与边界间隙", "Workspace section and boundary clearance")
    caption_label(right, "聚焦窗口后按住按键，松开停止该方向", "Focus this window; hold to move, release to stop")
    area = Plot(420, 280, background='#ffffff')
    area.setMinimumSize(240,180)
    area.setMaximumSize(16777215,16777215)
    area.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
    left.addWidget(area,1)
    workspace_status = QLabel()
    left.addWidget(workspace_status)
    gap = QDoubleSpinBox()
    gap.setRange(0, 100)
    gap.setDecimals(1)
    gap.setSingleStep(0.1)
    gap.setValue(20)
    gap.setSuffix(" mm")
    caption_label(left, "边界间隙 / Clearance (mm)", "Boundary clearance (mm)")
    gap_row = QHBoxLayout()
    left.addLayout(gap_row)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 1000)
    slider.setValue(round(gap.value() * 10))
    slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    slider.valueChanged.connect(lambda v: gap.setValue(v / 10))
    gap.valueChanged.connect(lambda v: slider.setValue(round(v * 10)))
    gap_row.addWidget(slider)
    gap_row.addWidget(gap)
    key_groups=KeyGroups(config['mappings'],args.lang!='ch')
    right.addWidget(key_groups)
    mode = RoundedComboBox()
    for names in CONTROL_MODE_NAMES:
        mode.addItem(tr(*names))
    mode.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    right.insertWidget(0,mode)
    joint_picker = RoundedComboBox()
    joint_picker.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    for name in [f"J{i}" for i in range(1, 8)] + ['夹爪']:
        joint_picker.addItem(name, name)
    hidden_button = QPushButton()
    right.insertWidget(1, joint_picker)
    right.insertWidget(2, hidden_button)
    hints = QLabel()
    hints.setWordWrap(True)
    right.addWidget(hints)
    speed = QSlider(Qt.Orientation.Horizontal)
    speed.setRange(0, 100)
    speed.setValue(20)
    speed.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    percent = QLabel()
    transport = RoundedComboBox()
    transport.addItems(["SDK", "RS485"])
    follow = RoundedComboBox(); follow.addItems(['MoveJ Follow','CANFD Low Follow'])
    caption_label(right, "夹爪速度上限 8000/s", "Maximum gripper speed: 8000/s")
    right.addWidget(percent)
    right.addWidget(speed)
    shell = window.centralWidget().layout()
    footer = group(shell, "")
    footer.parentWidget().setMinimumHeight(154)
    footer.parentWidget().setStyleSheet('QGroupBox {margin-top:0;padding:14px 26px;}')
    panel = QHBoxLayout()
    footer.addLayout(panel)
    publisher = QVBoxLayout()
    publisher.setAlignment(Qt.AlignmentFlag.AlignVCenter)
    panel.addLayout(publisher, 1)
    publisher.addWidget(window.status)
    caption_label(publisher, f"BCI Arm Control · {protocol} 发布端", f"BCI Arm Control · {protocol} publisher")
    channel = QVBoxLayout()
    channel.setAlignment(Qt.AlignmentFlag.AlignVCenter)
    panel.addLayout(channel)
    caption_label(channel, "控制通道", "Control transport")
    channel.addWidget(transport)
    channel.addWidget(follow)
    workflow = QLabel()
    workflow.setAlignment(Qt.AlignmentFlag.AlignCenter)
    shell.addWidget(workflow)
    receiver = group(shell, "")
    receiver.parentWidget().setMinimumHeight(115)
    receiver.parentWidget().setStyleSheet('QGroupBox {margin-top:0;padding:14px 26px;}')
    link = QLabel()
    link.setWordWrap(True)
    receiver.addWidget(link)
    notice = QLabel()
    notice.setWordWrap(True)
    notice.setStyleSheet('color:#a34e21;')
    receiver.addWidget(notice)
    sequence = 0
    switch_time = 0.0
    switching = False
    blocked = False
    last_alive = 0.0
    alarm_stamp = 0.0
    last_workspace = object()
    held = set()
    blocked_mode_keys = set()
    last_chart = 0.0
    motion_epoch = None
    observed_epoch = telemetry.authority_epoch

    def send(packet):
        nonlocal sequence, send_error
        packet.update(
            task=args.task, source_id=source, sequence=sequence, speed_percent=speed.value()
        )
        sequence += 1
        packet['fence_revision'] = fence_rev
        epoch, sim_target = telemetry.command_route()
        name = packet['signal']
        if name == 'atomic':
            packet['active'] = list(state.active) if epoch == motion_epoch else []
        if (name in GRIPPER or name in ('atomic', 'control_session')) and runner.active and (
                runner.authority_epoch == epoch and packet.get('command') != 'cancel' and
                not (name == 'control_session' and packet['phase'] == 'stop')):
            packet['active'].append('atomic')
        if sim_target and protocol != 'LSL' and name != 'control_session' and packet.get('phase') != 'stop' and packet.get('command') != 'cancel':
            return
        if epoch != motion_epoch and (packet.get('phase') == 'stop' or name == 'control_session'):
            packet['active'] = [s for s in packet['active'] if s == 'atomic']
        if name != 'control_session' and packet.get('phase') != 'stop' and packet.get('command') != 'cancel':
            bound = (runner.authority_epoch if name == 'atomic' else recovery_epoch
                     if name in ('ik_recovery', 'fence_return') else motion_epoch)
            if epoch != bound:
                return
        destination = outlet
        if protocol == 'LSL':
            packet['simulation_target'] = sim_target
            if sim_target:
                destination = args._simulation_outlet
            if packet['simulation_target'] and packet.get('signal') in {s['signal'] for s in state.mapping.values()}:
                packet['simulation_active'] = list(packet['active'])
        if protocol == 'MTLS' and getattr(destination, 'gate', None) is None:
            send_error = tr('mTLS 未配置，请点击“mTLS 设置”', 'mTLS not configured; click "mTLS settings"')
            return
        try:
            destination.push_sample([json.dumps(packet, separators=(",", ":"))])
        except OSError as exc:
            send_error = f'{protocol}: {exc}'
            return
        send_error = ''
        if 'active' in packet:
            trace_window.sample(state.active,time())

    def publish(event):
        send(
            dict(
                signal=event.signal,
                action=event.action,
                phase=event.phase,
                value=event.value,
                active=list(state.active),
                timestamp=event.timestamp,
            )
        )
        key_groups.update_active(state.active)

    def session(phase):
        send(
            dict(
                signal="control_session",
                action="session",
                phase=phase,
                active=list(state.active),
                safe_gap=gap.value() / 1000,
                fence_scene=scene,
                transport=transport.currentText().lower(),
                motion_mode=('follow','canfd_low')[follow.currentIndex()],
                timestamp=time(),
            )
        )

    runner = ActionRunner(lambda packet: send(dict(packet, timestamp=time())), telemetry)
    reader = X11Keys() if app.platformName() == "xcb" else None
    guard = PhysicalKeyGuard(state, publish, reader) if reader else None

    def stop(reason):
        nonlocal r_pressed, recovery_request
        stop_hidden()
        if recovery_request:
            signal, stage, token = recovery_request
            recovery_request = None
            send(dict(signal=signal, action='recovery', phase='stop', command='cancel',
                      stage=stage, token=token, active=[], timestamp=time()))
        r_pressed = None
        runner.cancel(reason)
        for event in state.release_all():
            publish(event)
        send(dict(signal="idle", phase="stop", active=[], timestamp=time()))
        held.clear()

    def fence_ready(allow_violation=False):
        if not any(z.get('enabled', True) for z in scene['zones']):
            return True
        ack = getattr(telemetry, 'fence_status', None) or {}
        return (ack.get('revision') == fence_rev and ack.get('enabled') and
                0 <= time() - ack.get('timestamp', 0) < 1 and (allow_violation or not ack.get('violation')))

    def stop_for_mode_change(reason):
        blocked_mode_keys.update(reader.down() if reader else held)
        if hidden_joint:
            blocked_mode_keys.add(hidden_joint[1])
        stop(reason)

    def change_mode(index):
        nonlocal orientation, hidden_mode
        stop_for_mode_change('控制模式切换')
        orientation = False
        hidden_mode = False
        state.mapping = (config['mappings'], TOOL_MAPPING, THIRD_POSITION_MAPPING)[index]
        refresh_hints()

    def refresh_hints():
        index = mode.currentIndex()
        key_groups.setVisible(index == 0)
        joint_picker.setVisible(hidden_mode)
        joint_picker.setItemText(7, tr('夹爪', 'Gripper'))
        rows = ([], TOOL_HINTS, THIRD_HINTS)[index]
        hidden_button.setText(tr('隐藏关节点动：开' if hidden_mode else '隐藏关节点动：关', 'Hidden joint: On' if hidden_mode else 'Hidden joint: Off'))
        hints.setText('\n'.join(f'{key}  {tr(zh,en)}' for key,zh,en in rows) +
                      ('\n' + (tr('姿态','Orientation') if orientation else tr('位置','Position')) if index == 2 else ''))

    def toggle_hidden():
        nonlocal hidden_mode
        stop_for_mode_change("hidden joint mode switch")
        hidden_mode = not hidden_mode
        refresh_hints()

    hidden_timer = QTimer(window)
    hidden_timer.setInterval(80)

    def stop_hidden():
        nonlocal hidden_joint
        hidden_timer.stop()
        if hidden_joint:
            _, _, joint = hidden_joint
            hidden_joint = None
            send(dict(signal='joint_hidden_jog', action='joint_jog', phase='stop', value=0,
                      joint=joint, active=[], timestamp=time()))

    def hidden_ready():
        # Joint-space jogs have no verified swept path through a configured fence.
        return manual_ready() and not (blocked or switching or recovery_request or recovery_candidate() or
                    any(zone.get('enabled', True) for zone in scene['zones']))

    def hidden_repeat():
        if not hidden_joint:
            return
        key, code, joint = hidden_joint
        if not hidden_ready() or (reader and code not in reader.down()):
            stop_hidden()
            return
        send(dict(signal='joint_hidden_jog', action='joint_jog', phase='start',
                  value=-1 if key == 'Left' else 1, joint=joint,
                  active=[f"joint_hidden_{joint}_{'dec' if key == 'Left' else 'inc'}"], timestamp=time()))

    hidden_timer.timeout.connect(hidden_repeat)
    joint_picker.currentIndexChanged.connect(lambda _: stop_hidden())

    hidden_button.clicked.connect(toggle_hidden)

    mode.currentIndexChanged.connect(change_mode)

    def release_manual(gripper=False, except_signal=None):
        for key, spec in state.mapping.items():
            signal = spec['signal']
            if (signal in GRIPPER) == gripper and signal != except_signal:
                event = state.key_up(key)
                if event:
                    publish(event)

    def start(action=None):
        if protocol != 'LSL' and telemetry.command_route()[1]:
            raise ValueError(tr('仿真控制需要 LSL','Simulation control requires LSL'))
        if recovery_request:
            raise ValueError(tr('恢复中','Recovery in progress'))
        if not fence_ready():
            raise ValueError(tr('等待有效围栏确认','Waiting for fence acknowledgement'))
        if switching or blocked or not speed.value() or runner.active:
            raise ValueError("控制通道、报警、速度或流程状态不允许启动")
        if (telemetry.control_status or {}).get('status') == 'waiting':
            raise ValueError(tr('接收端未就绪','Receiver not ready'))
        release_manual()
        runner.start(action) if action else runner.start_oscillation()

    library = Library(window, start, runner, telemetry)
    library_button = QPushButton("动作库")
    window.header.addWidget(library_button)
    library_button.clicked.connect(library.show)

    def apply_fence(draft):
        nonlocal scene, fence_rev
        stop('围栏变更')
        fence_store.save(draft)
        scene, fence_rev = draft, revision(draft)
        session('update')

    def edit_fence():
        from ..fence.editor import FenceEditor
        stop('打开围栏编辑器')
        FenceEditor(window, scene, apply_fence, telemetry, language, workspace).exec()

    fence_button = QPushButton()
    window.header.addWidget(fence_button)
    fence_button.clicked.connect(edit_fence)

    recover = QPushButton(tr('恢复…','Recovery…')); channel.addWidget(recover)
    def recovery_candidate():
        rec = getattr(telemetry, 'recovery_status', None) or {}
        ack = getattr(telemetry, 'fence_status', None) or {}
        if switching or blocked or not fence_ready(True) or not 0 <= time()-rec.get('timestamp',0) < 1:
            return None
        if rec.get('status') in ('planning','running'): return None
        violation = ack.get('violation') if ack.get('enabled') and ack.get('revision') == fence_rev and 0 <= time()-ack.get('timestamp',0) < 1 else None
        if violation: return ('fence_return',1,rec['token'],str(violation),fence_rev)
        if rec.get('kind','ik')=='ik' and rec.get('status') in ('available','need_stage2'):
            return ('ik_recovery',2 if rec['status']=='need_stage2' else 1,rec['token'],rec['status'],fence_rev)
        return None

    def authorize():
        nonlocal recovery_request, recovery_deadline, recovery_epoch, prompted
        choice=recovery_candidate()
        if not choice or recovery_request: return
        epoch = telemetry.authority_epoch
        prompted=choice
        stop('等待恢复授权')
        signal,stage,token,detail,_=choice
        message=tr('请确认现场安全。授权执行端以固定 10% 速度自动回栏？','Check the surroundings. Authorize automatic fence return at 10% speed?') if signal=='fence_return' else tr('授权以固定 10% 速度恢复 IK？','Authorize IK recovery at 10% speed?')
        if stage==2: message+='\n'+tr('第二阶段可能产生较大中途位移，请先隔离现场。','Stage 2 allows larger intermediate motion. Isolate the robot first.')
        if QMessageBox.question(window,'RM75',message+'\n'+detail,QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes: return
        if recovery_candidate()!=choice or telemetry.authority_epoch != epoch: return
        recovery_epoch = epoch
        recovery_request=(signal,stage,token); recovery_deadline=time()+1
        send(dict(signal=signal,action='recovery',phase='start',command='start',stage=stage,token=token,active=[],timestamp=time()))

    recover.clicked.connect(authorize)

    def toggle():
        try:
            if runner.oscillating:
                runner.cancel("操作员取消")
            else:
                start()
        except ValueError as exc:
            QMessageBox.warning(window, "RM75", str(exc))

    wave.clicked.connect(toggle)

    def change_transport():
        nonlocal switching, switch_time
        stop("控制通道切换")
        switching = True
        switch_time = time()
        session("update")

    transport.currentIndexChanged.connect(change_transport)
    follow.currentIndexChanged.connect(change_transport)

    def draw():
        draw_section(area, workspace.latest, gap.value() / 1000, language.language)

    def adjust():
        draw()
        session("update")

    speed.valueChanged.connect(adjust)
    gap.valueChanged.connect(adjust)
    trace_window = Traces(window, telemetry, [v['signal'] for m in (config['mappings'], TOOL_MAPPING) for v in m.values()], 'zh' if args.lang == 'ch' else 'en')
    mtls_button = None
    if protocol == 'MTLS':
        mtls_button = QPushButton()
        mtls_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        window.header.addWidget(mtls_button)

        def open_mtls():
            nonlocal send_error
            from .qt_tls import configure as configure_mtls
            previous = outlet.gate.config if getattr(outlet, 'gate', None) is not None else None
            cfg = configure_mtls(
                window,
                previous,
                language.language == 'en',
                default_host=getattr(args, 'protocol_host', '127.0.0.1'),
                default_port=getattr(args, 'protocol_port', None) or 18765,
            )
            if cfg is None:
                return
            try:
                outlet.configure_mtls(cfg)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(window, tr('外设 mTLS', 'Peripheral mTLS'), str(exc))
                return
            send_error = ''

        mtls_button.clicked.connect(open_mtls)

    trace_button = QPushButton('实时曲线 ↗')
    window.header.addWidget(trace_button)
    trace_button.clicked.connect(trace_window.show)
    toggle_language = QPushButton()
    toggle_language.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    window.header.addWidget(toggle_language)
    toggle_language.clicked.connect(language.toggle)
    language.add_listener(key_groups.set_language)
    language.add_listener(trace_window.set_language)
    language.add_listener(library.set_language)

    def translate(selected):
        fence_button.setText(tr('三维围栏','3D fence'))
        for i,names in enumerate(CONTROL_MODE_NAMES):
            mode.setItemText(i,tr(*names))
        refresh_hints()
        draw()
        title = tr('RM75 键盘控制器', 'RM75 Keyboard Controller')
        window.heading.setText(title)
        window.setWindowTitle(f'{title} · {window.version_label.text()}')
        toggle_language.setText(tr('EN', '中文'))
        library_button.setText(tr('动作库 ↗', 'Action library ↗'))
        trace_button.setText(tr('实时曲线 ↗', 'Live traces ↗'))
        if mtls_button is not None:
            mtls_button.setText(tr('mTLS 设置', 'mTLS settings'))
        left.parentWidget().setTitle(tr('末端安全间隙', 'End-effector clearance'))
        right_box.parentWidget().setTitle(tr('键盘操作', 'Keyboard controls'))
        switch_state(wave.property('motionState'), force=True)

    language.add_listener(translate)

    def manual_ready():
        if protocol != 'LSL' and telemetry.command_route()[1]:
            return False
        try:
            telemetry.current_state()
        except ValueError:
            return False
        control = telemetry.control_status or {}
        return control.get('status') != 'waiting'

    def press(e):
        nonlocal r_pressed, hidden_joint, motion_epoch
        k = e.keysym
        if k == "Escape":
            window.close()
            return
        if k == "space":
            stop("操作员取消")
            return
        if recovery_request:
            stop("manual input cancels recovery")
            return
        if e.keycode in blocked_mode_keys:
            return
        epoch = telemetry.authority_epoch
        if (state.active or hidden_joint) and motion_epoch != epoch:
            stop_for_mode_change('控制来源切换')
            return
        if not manual_ready():
            return
        motion_epoch = epoch
        if hidden_mode and k in ("Left", "Right"):
            if hidden_joint or not hidden_ready() or (reader and e.keycode not in reader.down()):
                return
            stop('切换至关节点动')
            hidden_joint = (k, e.keycode, joint_picker.currentData())
            hidden_timer.start()
            hidden_repeat()
            return
        if hidden_joint:
            stop_hidden()
        if blocked or switching or e.keycode in held or not fence_ready():
            return
        if reader and e.keycode not in reader.down():
            return
        allowed, bindings, release_previous = manual_key_policy(mode.currentIndex(), k, state.mapping, state.active)
        if not allowed:
            return
        action = next((a for a in library.data["actions"] if bindings and a.get("key") == k and k), None)
        signal = state.mapping.get(k, {}).get('signal')
        if release_previous:
            release_manual()
        if signal in GRIPPER:
            release_manual(gripper=True, except_signal=signal)
        if action and k not in ("r", "t"):
            held.add(e.keycode)
            try:
                start(action)
            except ValueError as exc:
                QMessageBox.warning(window, "动作库", str(exc))
        elif state.normalize_key(k) in state.mapping:
            if mode.currentIndex() == 2 and k == 'r':
                r_pressed = time()
            if signal not in GRIPPER:
                runner.cancel("手动控制接管")
            held.add(e.keycode)
            if guard:
                guard.press(k, e.keycode)
            else:
                event = state.key_down(k)
                if event:
                    publish(event)

    def release(e):
        nonlocal r_pressed, orientation
        if e.keycode in blocked_mode_keys:
            if not reader or e.keycode not in reader.down():
                blocked_mode_keys.discard(e.keycode)
            return
        if hidden_mode and e.keysym in ("Left", "Right"):
            if hidden_joint and e.keycode == hidden_joint[1]:
                stop_hidden()
            return
        if mode.currentIndex() == 2 and e.keysym == 'r' and r_pressed is not None:
            if reader and e.keycode in reader.down():
                return
            short = time() - r_pressed < 0.3
            r_pressed = None
            if short and motion_epoch == telemetry.authority_epoch and manual_ready() and fence_ready() and not blocked and not switching:
                blocked_mode_keys.update(reader.down() if reader else held)
                release_manual()
                release_manual(gripper=True)
                blocked_mode_keys.discard(e.keycode)
                orientation = not orientation
                state.mapping = THIRD_ORIENTATION_MAPPING if orientation else THIRD_POSITION_MAPPING
                for event in (state.key_down('r'),):
                    if event:
                        publish(event)
                publish(state.key_up('r'))
                refresh_hints()
        held.discard(e.keycode)
        if guard:
            guard.reconcile()
            return
        event = state.key_up(e.keysym)
        if event:
            publish(event)

    def tick():
        nonlocal switching, blocked, alarm_stamp, last_alive, last_workspace, last_chart
        nonlocal recovery_deadline, prompted, observed_epoch
        now = time()
        if observed_epoch != telemetry.authority_epoch:
            observed_epoch = telemetry.authority_epoch
            blocked, alarm_stamp, prompted = False, 0.0, None
            if telemetry.command_route()[1]:
                switching = False
        if (state.active or hidden_joint) and (motion_epoch != telemetry.authority_epoch or not manual_ready()):
            stop_for_mode_change('控制来源切换或状态不可用')
        rec=getattr(telemetry,'recovery_status',None) or {}
        if recovery_request:
            sig,stage,token=recovery_request
            fresh=recovery_epoch == telemetry.authority_epoch and 0<=now-rec.get('timestamp',0)<1 and rec.get('token')==token
            if fresh and rec.get('status') in ('planning','running') and fence_ready(True) and not blocked:
                recovery_deadline=now+1
                send(dict(signal=sig,action='recovery',phase='update',command='keepalive',stage=stage,token=token,active=[],timestamp=now))
            elif not fresh or not fence_ready(True) or now>=recovery_deadline:
                stop('恢复已停止')
        choice=recovery_candidate()
        recover.setEnabled(bool(choice and not recovery_request))
        speed.setEnabled(not recovery_request)
        if choice and choice!=prompted and not recovery_request:
            authorize()
        if not fence_ready() and (runner.active or state.active):
            stop('围栏未确认或越界')
        control = telemetry.control_status
        if control and now - control["timestamp"] < 1:
            link.setText(
                f"{control['transport'].upper()} · {control['message']}"
            )
            if (
                control["status"] == "ready"
                and control["transport"] == transport.currentText().lower()
                and control["timestamp"] > switch_time
            ):
                switching = False
        else:
            link.setText(tr("等待接收端确认", "Waiting for receiver acknowledgement"))
        detail = (control or {}).get('command_notice','')
        notice.setText(tr('最近提示：', 'Latest notice: ') + detail if detail else '')
        alarm = telemetry.alarm_snapshot()
        if alarm and alarm["timestamp"] > alarm_stamp:
            alarm_stamp = alarm["timestamp"]
            blocked = alarm["active"]
            if blocked:
                stop("控制器报警")
        workspace_frame = (id(workspace.latest),area.width(),area.height())
        if workspace_frame != last_workspace:
            last_workspace = workspace_frame
            draw()
        workspace_status.setText(workspace.error)
        percent.setText(
            f"{tr('速度', 'Speed')} {speed.value()}% · {speed.value()} mm/s · {speed.value() * 0.005:.3f} rad/s"
        )
        if now - last_alive >= 0.5:
            session("alive")
            last_alive = now
        if guard:
            guard.reconcile()
            held.intersection_update(reader.down())
        if runner.oscillating and not speed.value():
            runner.cancel("速度为0")
        runner.tick()
        result = telemetry.atomic_snapshot(runner.request_id) if runner.oscillating else None
        switch_state('running' if result and result['status']=='running' else 'pending' if runner.oscillating else 'off')
        workflow.setText(tr('动作流程：', 'Workflow: ') + library.display(runner.status))
        library.status.setText(library.display(runner.status))
        for event in state.updates():
            if not runner.active or event.signal in GRIPPER:
                publish(event)
        if now - last_chart >= 0.1:
            if trace_window.isVisible():
                trace_window.render(now)
            last_chart = now
        window.status.setText(send_error or (tr('围栏锁定','Fence locked') if not fence_ready() else
                              tr(f"发布中 · {protocol} · 序号 {sequence}", f"Publishing · {protocol} · sequence {sequence}")))

    timer = QTimer(window)
    timer.timeout.connect(tick)

    def close():
        timer.stop()
        stop("键盘关闭")
        session("stop")
        window.on_blur = None
        if reader:
            reader.close()
        workspace.close()
        telemetry.close()
        app.quit()

    window.on_press = press
    window.on_release = release
    window.on_blur = lambda: stop("窗口失焦")
    window.on_close = close
    app.focusWindowChanged.connect(
        lambda _: (
            stop("控制窗口失焦")
            if library.isActiveWindow() or trace_window.isActiveWindow()
            else None
        )
    )
    session("start")
    timer.start(max(1, int(args.interval * 1000)))
    window.show()
    app.exec()
