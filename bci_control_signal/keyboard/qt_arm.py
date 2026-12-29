"""Qt arm console; commands use the existing arm lease and action runner."""

import copy
import json
import math
import uuid
from time import monotonic, time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QCheckBox,
    QDoubleSpinBox,
    QFrame,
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
    QSpinBox,
    QSizePolicy,
    QWidget,
    QVBoxLayout,
)

from bci_control_signal.actions import catalog, i18n
from bci_control_signal.actions.runner import ActionRunner
from bci_control_signal.qt_ui import ASSETS, PassiveScrollArea, Plot, RoundedComboBox, Window, application, group

from .arm_telemetry import TelemetrySource
from .arm_modes import TOOL_MAPPING, THIRD_POSITION_MAPPING, THIRD_ORIENTATION_MAPPING, TOOL_HINTS, THIRD_HINTS
from ..fence import store as fence_store
from ..fence.geometry import revision
from .arm_workspace import WorkspaceSource, draw_section
from .language import LanguageState
from .physical_keys import PhysicalKeyGuard, X11Keys
from .qt_traces import Traces
from .qt_mode_button import ModeButton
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
    def __init__(self, parent, start=None, runner=None, source=None, path=None, *, rates=None):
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
        self.remote = self.revision = None
        self.data = catalog.load(path) if path is not None else {'schema_version': 1, 'actions': []}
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
        def run_saved():
            action = self.draft()
            if action not in self.data['actions']:
                raise ValueError('请先保存动作，再执行')
            start(action)
        if start and runner:
            self.button(header, "执行当前流程", run_saved).setProperty('role', 'primary')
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
        self.button(side, '管理 control: 字段', self.edit_bridge_fields)
        if rates is not None:
            from ..manual_rates import ManualRates
            side.addWidget(QLabel('运行速度上限'))
            self.runtime_rates = ManualRates()
            self.runtime_rates.link_to(rates)
            side.addWidget(self.runtime_rates)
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
        self.action_field = QLineEdit()
        self.action_field.setPlaceholderText('默认使用动作 ID')
        meta.addWidget(QLabel('桥接字段 action:'))
        meta.addWidget(self.action_field)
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
        self.kind.addItems(["关节角度", "空间位姿", "控制指令", "关节振荡", "末端 Z 高度", "夹爪目标", "持续摆动"])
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
        self.roundtrip = QCheckBox('往返运动')
        self.curve = RoundedComboBox()
        for code, labels in catalog.PROFILE_LABELS.items():
            self.curve.addItem(labels[0], code)
        motion = QHBoxLayout()
        main.addLayout(motion)
        motion.addWidget(self.roundtrip)
        motion.addWidget(self.curve)
        self.cycles = QSpinBox()
        self.cycles.setRange(0, 1000)
        self.cycles.setValue(1)
        self.cycles.setSpecialValueText('持续')
        self.period = QDoubleSpinBox()
        self.period.setRange(0, 120)
        self.period.setSingleStep(.2)
        self.period.setSpecialValueText('自动')
        for title, field in [('次数',self.cycles),('最短周期 s',self.period)]:
            motion.addWidget(QLabel(title))
            motion.addWidget(field)
        motion.addStretch()
        for key, title, hi, value in [
            ("speed_mm_s", "线速度上限 mm/s", 100, 0),
            ("angular_speed_deg_s", "角速度上限 °/s", 20, 0),
            ("timeout_s", "超时 s", 300, 60),
        ]:
            field = QDoubleSpinBox()
            field.setRange(1 if key == 'timeout_s' else 0, hi)
            if key != 'timeout_s':
                field.setSpecialValueText('无')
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
        self.mode.currentIndexChanged.connect(self.refresh_motion)
        self.roundtrip.toggled.connect(self.refresh_motion)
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
        self.path_label.setText(self.display(f'配置保存：{self.path or "机械臂（mTLS）"}'))
        for setter, text in self.fixed_text:
            setter(self.display(text))
        self.tree.setHeaderLabels([self.display(s) for s in ('顺序', '对象', '操作', '目标 / 变化量', '衔接', '腕部 °')])
        for index, text in enumerate(('关节角度', '空间位姿')):
            self.kind.setItemText(index, self.display(text))
        pose = self.kind.currentIndex() == 1
        if pose:
            self.target.setItemText(self.target.findData('end'), self.display('末端'))
        if self.kind.currentIndex() == 3:
            self.target.setItemText(0, self.display('机械臂整体'))
        if self.kind.currentIndex() == 5:
            self.target.setItemText(0,self.display('夹爪'))
        self.axes[0].setText('X mm' if pose else self.display('角度 °'))
        for i in range(self.mode.count()):
            code = self.mode.itemData(i)
            self.mode.setItemText(i, self.display(self.verbs.get(code, self.mode.itemText(i))))
        for i, step in enumerate(self.steps):
            item = self.tree.topLevelItem(i)
            item.setText(1, self.step_object(step))
            item.setText(2, self.step_label(step))
            item.setText(4, self.display('同时' if step.get('execution') == 'with_previous' else '之后'))
        self.refresh_capture()

    verbs = {'absolute': '直线移动到', 'relative': '相对位移', 'set': '变更为', 'increase': '增加', 'decrease': '减少'}

    def step_object(self, step):
        if step['kind'] == 'joint_oscillation':
            return self.display('机械臂整体')
        if step['kind'] == 'gripper_target':
            return self.display('夹爪')
        return self.display('末端') if step.get('target') == 'end' else step.get('target','')

    def step_label(self, step):
        if step['kind'] == 'sweep':
            return '相对启动角往返' if step['target'] == 'J7' else '固定中心俯仰往返'
        if step['kind'] == 'height_parameter':
            return '设置末端 Z 高度'
        if step['kind'] == 'gripper_target':
            return '夹爪合拢' if step['target'] == 'close' else '夹爪归零'
        if step['kind'] == 'control_command':
            return catalog.CONTROL_COMMAND_LABELS[step['command']][self.language == 'en']
        return self.display(self.verbs.get(step.get('mode'), '关节振荡'))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.runner is not None:
            if not event.isAutoRepeat():
                self.runner.cancel("操作员取消")
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        if self.runner is not None:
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
        self.capture_button.setEnabled(mode == 'relative' or (self.source is not None and mode in ('set','absolute','height')))

    def refresh_motion(self):
        kind = self.kind.currentIndex()
        optional = kind in (0, 1) and self.roundtrip.isChecked()
        self.cycles.setEnabled(optional)
        self.period.setEnabled(optional)
        self.curve.setEnabled(optional or kind in (3,6) or self.mode.currentData() in ('j7_sweep', 'flange_sweep'))

    def fields(self):
        pose = self.kind.currentIndex() == 1
        previous = self.target.currentData()
        self.target.clear()
        if self.kind.currentIndex() == 6:
            self.target.addItem('J7（相对启动角）','J7')
            self.target.addItem('法兰（绝对俯仰角）','end')
        elif self.kind.currentIndex() == 5:
            self.target.addItem(self.display('夹爪'),'gripper')
        elif self.kind.currentIndex() == 3:
            self.target.addItem(self.display('机械臂整体'), 'end')
        else:
            for i in range(1, 8):
                self.target.addItem(f'J{i}', f'J{i}')
        if pose:
            self.target.addItem(self.display('末端'), 'end')
        self.target.setCurrentIndex(max(0, self.target.findData(previous)))
        self.mode.clear()
        special = self.kind.currentIndex() >= 2
        self.target.setEnabled(not special or self.kind.currentIndex() == 6)
        self.roundtrip.setEnabled(not special)
        kind = self.kind.currentIndex()
        if special or getattr(self, '_motion_kind', None) == 3:
            self.roundtrip.setChecked(kind in (3,6))
            self.cycles.setValue(0 if kind in (3,6) else 1)
            self.period.setValue(0)
        self._motion_kind = kind
        self.roundtrip.setToolTip('全关节振荡固定为持续往返，周期由执行器自动确定。' if kind == 3 else '')
        if kind == 3:
            self.curve.setCurrentIndex(self.curve.findData('sine'))
        self.values[0].setEnabled(kind not in (3,5))
        self.values[0].setMinimum(-5001 if kind == 4 else -5000)
        self.values[0].setSpecialValueText('未设置' if kind == 4 else '')
        for name, code in (
            [("直线移动到", "absolute"), ("相对位移", "relative")]
            if pose
            else [("变更为", "set"), ("增加", "increase"), ("减少", "decrease")]
        ):
            self.mode.addItem(self.display(name), code)
        if special:
            self.mode.clear()
            if self.kind.currentIndex() == 2:
                for code, labels in catalog.CONTROL_COMMAND_LABELS.items():
                    self.mode.addItem(labels[self.language == 'en'], code)
                self.values[0].setValue(1)
            elif kind == 4:
                self.mode.addItem('绝对 Z（保持 XY 和姿态）','height')
                self.values[0].setValue(-5001)
            elif kind == 5:
                self.mode.addItem('合拢','close')
                self.mode.addItem('归零','zero')
            elif kind == 6:
                self.mode.addItem('持续往返','sweep')
                self.values[0].setValue(-60)
                self.values[1].setValue(15)
            else:
                self.mode.addItem('关节振荡', 'harmonic')
        self.axes[0].setText("X mm" if pose else self.display("角度 °"))
        if special:
            self.axes[0].setText({2:'持续时间 s',4:'Z mm'}.get(kind,''))
        for axis, field, title in zip(self.axes[1:], self.values[1:], ('Y mm', 'Z mm', 'Rx °', 'Ry °', 'Rz °')):
            axis.setText(title if pose else '')
            field.setEnabled(pose)
        if kind == 6:
            self.axes[0].setText('下端点 °')
            self.axes[1].setText('上端点 °')
            self.values[1].setEnabled(True)

    def capture(self):
        mode = self.mode.currentData()
        if mode == "relative":
            values = [0] * 6
        elif mode == 'height':
            sample = self.source.current_state()
            position = sample.get('pose') or sample.get('position')
            if not position or len(position)<3 or not math.isfinite(position[2]) or abs(position[2])>5:
                raise ValueError('没有有效的实测末端 Z 高度')
            values = [position[2]*1000]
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
            **{k: f.value() for k, f in self.limits.items() if f.value()},
        )
        if self.kind.currentIndex() == 6:
            step.update(kind='sweep', low_deg=self.values[0].value(), high_deg=self.values[1].value(), profile=self.curve.currentData())
            step.pop('mode')
            step.pop('speed_mm_s', None)
        elif self.kind.currentIndex() == 4:
            z = self.values[0].value()
            step.update(kind='height_parameter',target='end',height_mm=None if z == -5001 else z)
            step.pop('mode')
        elif self.kind.currentIndex() == 5:
            step = dict(kind='gripper_target',target=self.mode.currentData())
        elif self.kind.currentIndex() == 3:
            step.update(kind='joint_oscillation', target='end', mode=self.curve.currentData())
        elif self.kind.currentIndex() == 2:
            step = dict(kind='control_command', command=self.mode.currentData(),
                        duration_s=self.values[0].value(), timeout_s=self.limits['timeout_s'].value())
            if step['command'] in ('j7_sweep','flange_sweep'):
                step['profile'] = self.curve.currentData()
        elif self.kind.currentIndex() == 1:
            step.update(kind="pose", pose_mm_deg=[f.value() for f in self.values])
            if target == 'end' and self.use_wrist.isChecked():
                step['wrist_deg'] = self.wrist.value()
        else:
            step.update(kind="joint_angle", value_deg=self.values[0].value())
        step['execution'] = 'with_previous' if self.execution.currentIndex() else 'after'
        if self.kind.currentIndex() < 2 and self.roundtrip.isChecked():
            step['reciprocating'] = {'enabled':True, 'profile':self.curve.currentData(), 'cycles':self.cycles.value()}
            if self.period.value():
                step['reciprocating']['period_s'] = self.period.value()
        step = catalog.validate_step(step)
        i = self.tree.currentIndex().row() if replace else len(self.steps)
        if i < 0:
            raise ValueError("请先选中待更新指令")
        self.steps[i : i + 1] = [step]
        self.draw_steps(i)

    def draw_steps(self, selected=-1):
        self.tree.clear()
        for i, s in enumerate(self.steps):
            verb = self.step_label(s)
            QTreeWidgetItem(
                self.tree,
                [
                    str(i + 1),
                    self.step_object(s),
                    self.display(verb),
                    f"{s['value_deg']:g}°" if s['kind'] == 'joint_angle'
                    else f"{s['low_deg']:g}° ~ {s['high_deg']:g}°" if s['kind'] == 'sweep'
                    else ('未设置' if s.get('height_mm') is None else f"{s['height_mm']:g} mm") if s['kind'] == 'height_parameter'
                    else f"{s['duration_s']:g} s" if 'duration_s' in s else ', '.join(f'{v:g}' for v in s.get('pose_mm_deg', [])),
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
        self.kind.setCurrentIndex(('joint_angle','pose','control_command','joint_oscillation','height_parameter','gripper_target','sweep').index(s['kind']))
        if s['kind'] in ('joint_oscillation', 'gripper_target'):
            self.target.setCurrentIndex(0)
        else:
            self.target.setCurrentIndex(self.target.findData(s.get('target')))
        self.mode.setCurrentIndex(max(0, self.mode.findData(s.get('command',s.get('mode')))))
        config = s.get('reciprocating') or {}
        oscillating = s['kind'] in ('joint_oscillation','sweep')
        self.cycles.setValue(0 if oscillating else config.get('cycles', 1))
        self.period.setValue(config.get('period_s', 0))
        self.roundtrip.setChecked(oscillating or config.get('enabled', False))
        profile = config.get('profile', s.get('profile', s.get('mode') if oscillating else 'sine'))
        if profile == 'harmonic':
            profile = 'sine'
        self.curve.setCurrentIndex(max(0,self.curve.findData(profile)))
        for f, v in zip(self.values, s.get("pose_mm_deg", [s.get('duration_s',s.get("value_deg",1))])):
            f.setValue(v)
        if s['kind'] == 'sweep':
            self.values[0].setValue(s['low_deg'])
            self.values[1].setValue(s['high_deg'])
        elif s['kind'] == 'height_parameter':
            self.values[0].setValue(-5001 if s.get('height_mm') is None else s['height_mm'])
        elif s['kind'] == 'gripper_target':
            self.mode.setCurrentIndex(self.mode.findData(s['target']))
        for (key, field), default in zip(self.limits.items(), (0, 0, 60)):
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
        key = 'action:'+self.selected_id if self.selected_id else ''
        self.action_field.setText(self.data.get('bridge_fields',{}).get(key,key).removeprefix('action:'))
        self.name.setText(action.get("name", ""))
        self.key.setText(action.get("key", ""))
        self.steps = copy.deepcopy(action.get("steps", []))
        if i < 0:
            self.choices.setCurrentRow(-1)
            for key in ('speed_mm_s', 'angular_speed_deg_s'):
                self.limits[key].setValue(0)
        self.draw_steps(0 if self.steps else -1)

    def draft(self):
        action = dict(
            id=self.selected_id or str(uuid.uuid4()),
            name=self.name.text().strip(),
            key=self.key.text().strip().lower(),
            steps=copy.deepcopy(self.steps),
        )
        return catalog.validate_catalog({"schema_version": 1, "actions": [action]})["actions"][0]

    def fetch(self, remote):
        result = remote.request('get')
        self.remote, self.revision, self.data = remote, result['revision'], result['catalog']
        self.reload(0 if self.data['actions'] else -1)

    def persist(self, candidate, op, **kwargs):
        if self.remote is not None:
            result = self.remote.request(op, revision=self.revision, **kwargs)
            self.revision, self.data = result['revision'], result['catalog']
        elif self.path is not None:
            if catalog.load(self.path) != self.data:
                raise ValueError('动作库已被其他窗口修改，请重新打开后编辑')
            catalog.save(candidate, self.path)
            self.data = candidate
        else:
            raise ValueError('未连接机械臂动作库')

    def save_action(self):
        action = self.draft()
        actions = [a for a in self.data["actions"] if a["id"] != action["id"]] + [action]
        candidate = dict(self.data, actions=actions)
        internal = 'action:'+action['id']
        suffix = self.action_field.text().strip() or action['id']
        aliases = dict(candidate.get('bridge_fields',{}))
        if internal == 'action:'+suffix:
            aliases.pop(internal,None)
        else:
            aliases[internal] = 'action:'+suffix
        if aliases or 'bridge_fields' in candidate:
            candidate['bridge_fields'] = aliases
        self.persist(candidate, 'put', action=action, alias=aliases.get(internal))
        self.reload(len(actions) - 1)

    def edit_bridge_fields(self):
        dlg = QDialog(self)
        dlg.setWindowTitle('管理 control: 字段')
        layout = QVBoxLayout(dlg)
        choices = RoundedComboBox()
        names = catalog.bridge_field_names(self.data)
        labels = {'control:'+k:v[0] for k,v in catalog.CONTROL_COMMAND_LABELS.items()}
        for key, published in names.items():
            if key in labels:
                choices.addItem(f'{published} · {labels[key]}',key)
        layout.addWidget(choices)
        row = QHBoxLayout()
        layout.addLayout(row)
        prefix, suffix = QLabel(), QLineEdit()
        row.addWidget(prefix)
        row.addWidget(suffix)
        def select():
            key = choices.currentData()
            namespace, name = names[key].split(':',1)
            prefix.setText(namespace+':')
            suffix.setText(name)
        choices.currentIndexChanged.connect(select)
        select()
        def save():
            self.save_bridge_field(choices.currentData(),prefix.text()+suffix.text().strip())
            dlg.accept()
        self.button(layout,'保存字段',save)
        dlg.exec()

    def save_bridge_field(self, key, name):
        aliases = dict(self.data.get('bridge_fields',{}))
        if key == name:
            aliases.pop(key,None)
        else:
            aliases[key] = name
        candidate = dict(self.data,bridge_fields=aliases)
        self.persist(candidate, 'alias', key=key, alias=name)

    def delete_action(self):
        if (
            self.selected_id
            and QMessageBox.question(self, self.display("删除动作"), self.display("删除选中动作？"))
            == QMessageBox.StandardButton.Yes
        ):
            candidate = dict(
                self.data, actions=[a for a in self.data["actions"] if a["id"] != self.selected_id]
            )
            if 'bridge_fields' in candidate:
                candidate['bridge_fields'] = {k:v for k,v in candidate['bridge_fields'].items() if k != 'action:'+self.selected_id}
            self.persist(candidate, 'delete', key=self.selected_id)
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
        QVBoxLayout(self).setContentsMargins(0,0,0,0)
        self.set_scheme(mapping, english)

    def set_scheme(self, mapping, english=False, *, mode=0, hidden=False, orientation=None, bridge=False):
        if self.layout().count():
            old = self.layout().takeAt(0).widget()
            old.hide()
            old.deleteLater()
        body = QWidget()
        self.layout().addWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0,0,0,0)
        self.keys={}
        self.labels = []
        self.active=frozenset()
        self.setStyleSheet('QLabel[keycap="true"] {background:#f0f8f8;color:#167d8d;border-radius:4px;font-weight:bold;} QLabel[held="true"] {background:#167d8d;color:white;}')
        symbols={'Up':'↑','Down':'↓','Left':'←','Right':'→'}
        sections = [
            ('平移','Translation',[('w','s','前进 / 后退','Forward / backward'),('a','d','向左 / 向右','Left / right'),('Up','Down','上升 / 下降','Ascend / descend')]),
            ('姿态','Orientation',[('Left','Right','偏航向左 / 向右','Yaw left / right'),('q','e','俯仰向上 / 向下','Pitch up / down')]),
            ('夹爪','Gripper',[('r','t','夹爪张开 / 合拢','Gripper open / close')]),
            ('腕部','Wrist',[('f','g','J7 逆转 / 顺转','J7 CCW / CW')]),
        ]
        if hidden:
            sections = [('点动', 'Jog', [('Left','Right','减小 / 增大（夹爪：张开 / 合拢）','Decrease / increase (gripper: open / close)')])]
        elif mode in (1, 2):
            entries = TOOL_HINTS if mode == 1 else THIRD_HINTS
            reverse = {symbol: key for key, symbol in symbols.items()}
            rows = []
            for i, (keys, zh, en) in enumerate(entries):
                names = [reverse.get(k, k.lower()) for k in keys.split(' / ') if k]
                first, second = (names + [None, None])[:2]
                rows.append((first, second, zh, en))
            sections = ([('工具控制', 'Tool control', rows)] if mode == 1 else
                        [('位置模式', 'Position', rows[:2]), ('姿态模式', 'Orientation', rows[2:4]),
                         ('模式与夹爪', 'Mode and gripper', rows[4:])])
        for zh,en,rows in sections:
            selected = mode != 2 or en not in ('Position', 'Orientation') or (en == 'Orientation') == bool(orientation)
            section = layout
            if mode == 2 and en in ('Position', 'Orientation'):
                frame = QFrame()
                frame.setObjectName('modeSection')
                color = '#167d8d' if selected else 'transparent'
                frame.setStyleSheet(f'QFrame#modeSection {{border:2px solid {color};border-radius:7px;}}')
                layout.addWidget(frame)
                section = QVBoxLayout(frame)
                section.setContentsMargins(10, 7, 10, 7)
            heading=QLabel(en if english else zh)
            self.labels.append((heading, zh, en))
            heading.setStyleSheet('color:#104b53;font-weight:bold;')
            section.addWidget(heading)
            for first,second,title,translation in rows:
                row=QHBoxLayout();section.addLayout(row)
                for key in (first,second):
                    if key is None:
                        row.addSpacing(32)
                        continue
                    cap=QLabel(symbols.get(key,key.upper()))
                    cap.setFixedSize(32,22)
                    cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    cap.setProperty('keycap',True)
                    cap.setProperty('held',False)
                    if key in mapping and selected:
                        spec = mapping[key]
                        signal = spec['signal'] if isinstance(spec, dict) else spec
                        self.keys.setdefault(signal,[]).append(cap)
                        cap.setToolTip(signal)
                    else:
                        cap.setEnabled(False)
                    row.addWidget(cap)
                label = QLabel(translation if english else title)
                label.setEnabled(selected)
                label.setWordWrap(True)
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
    direct = protocol in ('MTLS', 'SMBRIDGE')
    source_options = {'discover': False} if direct else {}
    telemetry = TelemetrySource(config["stream_name"], source, args.task, **source_options)
    workspace = WorkspaceSource(config["stream_name"], source, args.task, **source_options)
    if direct:
        from .tls_feedback import PanelFeedback
        feedback = PanelFeedback(telemetry, workspace, source, args.task)
        if protocol == 'MTLS':
            outlet.feedback = feedback
    switch_row = QHBoxLayout()
    window.body.addLayout(switch_row)
    wave = QPushButton()
    wave.setFocusPolicy(Qt.FocusPolicy.NoFocus)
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
    mode = ModeButton(english=args.lang != 'ch')
    right_box.addLayout(mode.header_row())
    key_scroll = PassiveScrollArea()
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
    gap.setEnabled(False)
    gap.setSuffix(" mm")
    gap.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    gap.lineEdit().setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    gap.lineEdit().returnPressed.connect(window.setFocus)
    caption_label(left, "边界间隙 / Clearance (mm)", "Boundary clearance (mm)")
    gap_row = QHBoxLayout()
    left.addLayout(gap_row)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 1000)
    slider.setEnabled(False)
    slider.setValue(round(gap.value() * 10))
    slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    slider.valueChanged.connect(lambda v: gap.setValue(v / 10))
    gap.valueChanged.connect(lambda v: slider.setValue(round(v * 10)))
    gap_row.addWidget(slider)
    gap_row.addWidget(gap)
    key_groups=KeyGroups(config['mappings'],args.lang!='ch')
    right.addWidget(key_groups)
    joint_picker = RoundedComboBox()
    joint_picker.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    for name in [f"J{i}" for i in range(1, 8)] + ['夹爪']:
        joint_picker.addItem(name, name)
    right.insertWidget(1, joint_picker)
    from ..manual_rates import ManualRates
    speeds = ManualRates(args.lang != 'ch')
    transport = RoundedComboBox()
    transport.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    transport.addItems(["SDK", "RS485"])
    follow = RoundedComboBox(); follow.addItems(['MoveJ Follow','CANFD Low Follow']); follow.setFocusPolicy(Qt.FocusPolicy.NoFocus)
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
    panel.addWidget(speeds, 1)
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
    spatial_keys = {}
    spatial_axes = (('Left', 'Right'), ('Down', 'Up'))
    blocked_mode_keys = set()
    last_chart = 0.0
    motion_epoch = None
    observed_epoch = telemetry.authority_epoch

    def send(packet):
        nonlocal sequence, send_error
        packet.update(
            task=args.task, source_id=source, sequence=sequence, manual_rates=speeds.values(),
            speed_percent=min(100, speeds.values()[0]) if any(speeds.values()[:2]) else 0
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
        if name != 'control_session' and packet.get('phase') != 'stop' and packet.get('command') not in ('cancel', 'catalog'):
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
            trace_window.sample(packet['active'],time())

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

    def session(phase, *, change_gap=False):
        send(
            dict(
                signal="control_session",
                action="session",
                phase=phase,
                active=list(state.active),
                **({'safe_gap': gap.value() / 1000} if change_gap else {}),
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
        spatial_keys.clear()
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

    def change_mode():
        nonlocal orientation, hidden_mode
        stop_for_mode_change('控制模式切换')
        orientation = False
        hidden_mode = mode.hidden_controls
        state.mapping = (config['mappings'], TOOL_MAPPING, THIRD_POSITION_MAPPING)[mode.index]
        refresh_hints()
        window.setFocus()

    def refresh_hints():
        index = mode.index
        joint_picker.setVisible(hidden_mode)
        joint_picker.setItemText(7, tr('夹爪', 'Gripper'))
        selected = joint_picker.currentData()
        mapping = ({'Left': f'joint_hidden_{selected}_dec', 'Right': f'joint_hidden_{selected}_inc'}
                   if hidden_mode else state.mapping)
        key_groups.set_scheme(mapping, mode.english, mode=index, hidden=hidden_mode, orientation=orientation)
        key_groups.update_active(state.active)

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
    joint_picker.currentIndexChanged.connect(lambda _: refresh_hints())

    mode.changed.connect(change_mode)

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
        if switching or blocked or not all(speeds.values()[:2]) or runner.active:
            raise ValueError("控制通道、报警、速度或流程状态不允许启动")
        if (telemetry.control_status or {}).get('status') == 'waiting':
            raise ValueError(tr('接收端未就绪','Receiver not ready'))
        release_manual()
        runner.start_saved('joint-oscillation' if action is None else action['id'])

    library = Library(window, start, runner, telemetry, rates=speeds)
    library_button = QPushButton("动作库")
    library_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    window.header.addWidget(library_button)
    def send_library(raw):
        connected = (getattr(outlet, 'sock', None) is not None if protocol == 'MTLS' else
                     protocol == 'SMBRIDGE' and outlet.source and not outlet.source.regression)
        if not connected or state.active or runner.active or recovery_request:
            raise ValueError('请连接机械臂运动通道并释放控制输入')
        send(dict(signal='atomic', protocol_version=1, command='catalog', phase='update',
                  request_id=json.loads(raw)['id'], primitive=dict(kind='catalog', target=raw),
                  active=[], timestamp=time()))
        if send_error:
            raise ValueError(send_error)

    def open_library():
        from ..actions.remote import RemoteCatalog
        try:
            if not direct:
                raise ValueError('动作库编辑需要已连接的 mTLS 运动通道')
            library.fetch(RemoteCatalog(send_library, feedback.catalog_replies))
        except (ValueError, OSError, KeyError) as exc:
            QMessageBox.warning(window, '机械臂动作库', str(exc))
            return
        library.show()
    library_button.clicked.connect(open_library)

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
    fence_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    window.header.addWidget(fence_button)
    fence_button.clicked.connect(edit_fence)

    recover = QPushButton(tr('恢复…','Recovery…')); recover.setFocusPolicy(Qt.FocusPolicy.NoFocus); channel.addWidget(recover)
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

    def adjust(*, change_gap=False):
        draw()
        session("update", change_gap=change_gap)

    speeds.changed.connect(adjust)
    gap.valueChanged.connect(lambda _: adjust(change_gap=True))
    trace_window = Traces(window, telemetry, [v['signal'] for m in (config['mappings'], TOOL_MAPPING) for v in m.values()], 'zh' if args.lang == 'ch' else 'en')
    mtls_button = None
    if protocol == 'SMBRIDGE':
        from ..qt_manual_source import SourceTLSPanel, publication_status
        dialog = QDialog(window)
        dialog.setWindowTitle('SMbridge TLS')
        form = QVBoxLayout(dialog)
        host_panel = SourceTLSPanel(args)
        form.addWidget(host_panel)
        tls_status = QLabel(publication_status(None))
        form.addWidget(tls_status)
        publish_button = QPushButton('发布到 SMbridge')
        form.addWidget(publish_button)

        def toggle_source():
            if outlet.source is None:
                try:
                    options = {'labels': ('dx','dy')} if host_panel.output_mode.currentData() else {}
                    spatial_keys.clear()
                    outlet.source = host_panel.start(source, keyboard=True, feedback=feedback, **options)
                except (ValueError, OSError) as error:
                    QMessageBox.warning(dialog, 'TLS', str(error))
            else:
                stop('停止发布')
                session('stop')
                outlet.close()
            host_panel.set_running(outlet.source is not None)
            publish_button.setText('停止发布' if outlet.source else '发布到 SMbridge')

        publish_button.clicked.connect(toggle_source)
        tls_timer = QTimer(dialog)
        tls_status.setWordWrap(True)
        def refresh_tls_status():
            error = outlet.source.tls_error if outlet.source else ''
            tls_status.setText(publication_status(outlet.source) + ('\n' + error if error else ''))
        tls_timer.timeout.connect(refresh_tls_status)
        tls_timer.start(200)
        mtls_button = QPushButton()
        mtls_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        window.header.addWidget(mtls_button)
        mtls_button.clicked.connect(dialog.show)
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
    trace_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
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
        fence_button.setText(tr('电子围栏','Electronic fence'))
        mode.set_language(selected == 'en')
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
        if protocol == 'SMBRIDGE' and outlet.source and outlet.source.regression:
            if k in {key for pair in spatial_axes for key in pair}:
                spatial_keys[e.keycode] = k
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
        if hidden_mode:
            return
        if blocked or switching or e.keycode in held or not fence_ready():
            return
        if reader and e.keycode not in reader.down():
            return
        allowed, bindings, release_previous = manual_key_policy(mode.index, k, state.mapping, state.active)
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
            if mode.index == 2 and k == 'r':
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
        if protocol == 'SMBRIDGE' and outlet.source and outlet.source.regression:
            spatial_keys.pop(e.keycode, None)
            return
        if e.keycode in blocked_mode_keys:
            if not reader or e.keycode not in reader.down():
                blocked_mode_keys.discard(e.keycode)
            return
        if hidden_mode and e.keysym in ("Left", "Right"):
            if hidden_joint and e.keycode == hidden_joint[1]:
                stop_hidden()
            return
        if mode.index == 2 and e.keysym == 'r' and r_pressed is not None:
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
        nonlocal switching, blocked, alarm_stamp, last_alive, last_workspace, last_chart, send_error
        nonlocal recovery_deadline, prompted, observed_epoch
        now = time()
        if protocol == 'SMBRIDGE' and outlet.source and outlet.source.regression:
            from ..spatial_input import digital_velocity
            down = reader.down() if reader else spatial_keys.keys()
            dx, dy = digital_velocity({k for code,k in spatial_keys.items() if code in down}, spatial_axes)
            outlet.source.update_fields(dict(dx=dx, dy=dy))
        if protocol == 'MTLS':
            try:
                outlet.poll_feedback()
            except OSError as exc:
                send_error = str(exc)
        if direct and workspace.latest is not None and monotonic() - workspace.updated > 3:
            workspace.latest = None
            workspace.error = tr('工作空间已过期', 'Workspace stale')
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
        speeds.setEnabled(not recovery_request)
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
            gap.setEnabled(workspace.latest is not None)
            slider.setEnabled(workspace.latest is not None)
            if workspace.latest is not None and not gap.hasFocus() and not slider.isSliderDown():
                gap.blockSignals(True)
                gap.setValue(workspace.latest[3] * 1000)
                slider.setValue(round(gap.value() * 10))
                gap.blockSignals(False)
            draw()
        workspace_status.setText(workspace.error)
        speeds.refresh_limits(telemetry.control_status)
        if now - last_alive >= 0.5:
            session("alive")
            last_alive = now
        if guard:
            guard.reconcile()
            held.intersection_update(reader.down())
        if runner.oscillating and not all(speeds.values()[:2]):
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
        if direct:
            outlet.close()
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
    window.setFocus()
    app.exec()
