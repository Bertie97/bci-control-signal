"""Native Qt bridge console. The worker owns all LSL IO and policy state."""

import copy
from dataclasses import asdict
from datetime import datetime
import json
import math
import threading
from time import monotonic
from collections import deque
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPainterPathStroker, QPen, QPolygonF
from PySide6.QtWidgets import (
    QDialog,
    QCheckBox,
    QInputDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QSlider,
    QFileDialog,
    QHBoxLayout,
    QGridLayout,
    QTreeWidget,
    QTreeWidgetItem,
    QStyledItemDelegate,
    QStyle,
    QStyleOptionViewItem,
    QAbstractItemView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from bci_control_signal.qt_ui import ASSETS, Plot, RoundedComboBox, Window, application, group, key_name

from .bridge import (
    ActionMapping,
    OutputSignal,
    BridgeConfig,
    KeyboardProbabilityMixer,
    default_config,
    lsl_source_groups,
    run,
    state_inputs,
    ambiguous_inputs,
    passthrough,
    condition_states,
    sync_outputs,
    match_command,
)
from .monitor import LSLValueMonitor, StreamSpec
from .layout import layout_iteration, symmetric_positions
from .qt_mapping import MappingDialog
from .control_profiles import NAMES, InputMismatch, apply_profile, validate_profile, migrate_claw, migrate_gamepad_graph, migrate_drone_directions
from .bridge import LATENCY_MULTIPLIERS
from .sources import load_output_protocol, resolve_output_protocol_path

SMOOTH = {
    "classification_window": ("滑动时间窗", "Sliding window"),
    "classification_ema": ("概率 EMA（实际 dt）", "EMA (elapsed dt)"),
    "classification_ema_fixed": ("概率 EMA（固定 alpha）", "Fixed-alpha EMA"),
    "classification_latest": ("最新值保持", "Latest value"),
    "classification_passthrough": ("完全不平滑", "Passthrough"),
}
POLICY = {
    "classification_state_machine": ("状态机", "State machine"),
    "classification_hysteresis": ("高级滞回", "Advanced hysteresis"),
    "classification_hold": ("保持积分器", "Hold integrator"),
    "none": ("直接映射", "Direct mapping"),
}


def edit(parent, title, value, validate):
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.resize(560, 430)
    layout = QVBoxLayout(dlg)
    text = QPlainTextEdit(json.dumps(value, indent=2, ensure_ascii=False))
    layout.addWidget(text)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    layout.addWidget(buttons)
    result = []

    def accept():
        try:
            result.append(validate(json.loads(text.toPlainText())))
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            QMessageBox.warning(dlg, title, str(exc))
            return
        dlg.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dlg.reject)
    dlg.exec()
    return result[0] if result else None


class Graph(QWidget):
    def __init__(self, parent):
        super().__init__()
        self.console = parent
        self.setMinimumHeight(260)
        self.centers = {}
        self.drag = None
        self.regions = []
        self.selected = None
        self.current_state = ''
        self.layout_signature = None
        self.layout_timer = QTimer(self)
        self.layout_timer.setInterval(16)
        self.layout_timer.timeout.connect(self.advance_layout)

    def set_current_state(self, state):
        self.current_state = state
        self.update()

    def rearrange(self):
        self.console.config.policy_config.pop('transition_positions', None)
        self.layout_signature = None
        self.update()

    def advance_layout(self):
        if self.drag or not self.isVisible():
            self.layout_timer.stop()
            return
        c = self.console.config
        positions = {name: (p.x(), p.y()) for name, p in self.centers.items()}
        drift = max(layout_iteration(positions, list(positions), self.spring_pairs,
                    set(), self.width(), self.height(), self.anchors) for _ in range(3))
        self.layout_steps += 3
        if drift <= 0.02 or self.layout_steps >= 96:
            self.layout_timer.stop()
            xs = [x for x, y in positions.values()]
            offset = (self.width() - min(xs) - max(xs)) / 2
            positions = {n: (x + offset, y) for n, (x, y) in positions.items()}
        c.policy_config.setdefault('transition_positions', {}).update(positions)
        self.centers.update({name: QPointF(*pos) for name, pos in positions.items()})
        self.update()

    def default_rule(self, a, b):
        policy = self.console.config.policy_config
        entering = a == policy.get("safe_class", "idle")
        return {
            "time_window_s": policy.get("window_s", 0.1),
            "conditions": [
                dict(
                    join="and",
                    variable="P_target" if entering else "P_source",
                    state=b if entering else a,
                    operator="≥" if entering else "≤",
                    threshold=policy.get("enter_threshold", 0.6)
                    if entering
                    else policy.get("exit_threshold", 0.4),
                )
            ],
        }

    def edges(self):
        c = self.console.config
        edges = c.policy_config.setdefault("transitions", [])
        names = list(state_inputs(c))
        safe = c.policy_config.get("safe_class", "idle")
        if not edges and safe in names and not c.policy_config.get('graph_edited'):
            edges.extend(
                self.new_edge(a, b)
                for name in names
                if name != safe
                for a, b in [(safe, name), (name, safe)]
            )
        return edges

    def new_edge(self, a, b):
        rule = self.default_rule(a, b)
        r = rule["conditions"][0]
        return dict(
            source=a,
            target=b,
            weight=1.0,
            condition_config=rule,
            condition=f"{r['variable']} {r['operator']} {r['threshold']:g} · {rule['time_window_s']:g}s ≥ 100%",
        )

    def paintEvent(self, event):
        c = self.console.config
        names = list(state_inputs(c))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#f5f7f8"))
        w = self.width()
        h = self.height()
        self.centers.clear()
        self.regions.clear()
        if c.policy_type != 'classification_state_machine' or not names:
            self.layout_timer.stop()
            self.layout_signature = None
            self.selected = None
            return
        edges = self.edges()
        degree = dict.fromkeys(names, 0)
        for edge in edges:
            if edge['source'] in degree and edge['target'] in degree:
                degree[edge['source']] += 1
                degree[edge['target']] += 1
        ranked = sorted(names, key=lambda name: (-degree[name], name))
        saved = c.policy_config.get('transition_positions', {})
        old_frame = c.policy_config.get('transition_frame', (w,h))
        if saved and old_frame != [w,h] and isinstance(old_frame,(list,tuple)) and len(old_frame)==2:
            ow, oh = old_frame
            if isinstance(ow,(float,int)) and isinstance(oh,(float,int)) and ow>88 and oh>56:
                for name, pos in list(saved.items()):
                    if isinstance(pos,(list,tuple)) and len(pos)==2:
                        saved[name] = (44+(pos[0]-44)*(w-88)/(ow-88),28+(pos[1]-28)*(h-56)/(oh-56))
        c.policy_config['transition_frame'] = [w,h]
        anchor_key = (tuple(ranked),w,h)
        if anchor_key != getattr(self,'anchor_key',None):
            self.anchor_key = anchor_key
            self.anchors = symmetric_positions(ranked,w,h)
        self.centers.update({name:QPointF(*pos) for name,pos in self.anchors.items()})
        for name, pos in c.policy_config.get("transition_positions", {}).items():
            if name in names and isinstance(pos, (tuple, list)) and len(pos) == 2:
                self.centers[name] = QPointF(
                    max(40, min(w - 40, pos[0])), max(24, min(h - 24, pos[1]))
                )
        stroker = QPainterPathStroker()
        signature = (id(c), tuple(names), tuple((e['source'], e['target']) for e in edges))
        if signature != self.layout_signature:
            self.layout_signature = signature
            self.layout_timer.stop()
            self.spring_pairs = list(dict.fromkeys(tuple(sorted((a,b))) for a,b in signature[2] if a in degree and b in degree))
            self.layout_steps = 0
            if len(names) > 1 and not c.policy_config.get('transition_positions'):
                self.layout_timer.start()
        stroker.setWidth(12)
        directions = {(edge['source'], edge['target']) for edge in edges}
        for edge in edges:
            if edge["source"] not in names or edge["target"] not in names:
                continue
            a, b = self.centers[edge["source"]], self.centers[edge["target"]]
            dx = b.x() - a.x()
            dy = b.y() - a.y()
            d = math.hypot(dx, dy)
            if d < 1:
                continue
            curved = (edge['target'], edge['source']) in directions
            mid = (a + b) * 0.5
            if curved:
                mid += QPointF(-dy / d, dx / d) * 52
            v = b - mid
            tip = b - v * (40 / math.hypot(v.x(), v.y()))
            start_dir = mid - a
            path = QPainterPath(a + start_dir * (40 / math.hypot(start_dir.x(), start_dir.y())))
            if curved:
                path.quadTo(mid, tip)
            else:
                path.lineTo(tip)
            self.regions.append((stroker.createStroke(path), edge))
            active = edge is self.selected
            ink = QColor("#d65c5c" if active else "#167d8d")
            p.setPen(QPen(ink, 5 if active else 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            u = v / (math.hypot(v.x(), v.y()) or 1)
            side = QPointF(-u.y(), u.x())
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
            p.drawPolygon(QPolygonF([tip, tip - u * 9 + side * 4, tip - u * 9 - side * 4]))
        colors = {row.signal: row.color for row in c.outputs}
        for name in state_inputs(c):
            pos = self.centers[name]
            if name == self.current_state:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor('#132f40'), 3))
                p.drawEllipse(pos, 42, 26)
            p.setBrush(QColor(colors.get(name) or "#167d8d"))
            p.setPen(QPen(QColor("#17212b"), 3 if name == getattr(self, 'selected_node', None) else 1))
            p.drawEllipse(pos, 38, 22)
            p.setPen(QColor("white"))
            # Fit all four corners of the centered label inside the padded ellipse.
            alignment = Qt.AlignmentFlag.AlignCenter
            bounds = p.boundingRect(QRectF(), alignment, name)
            scale = 1 / max(1., math.hypot(bounds.width()/70, bounds.height()/38))
            p.save()
            p.translate(pos)
            p.scale(scale, scale)
            bounds.moveCenter(QPointF())
            p.drawText(bounds, alignment, name)
            p.restore()
        p.end()

    def node_at(self, point):
        return next(
            (
                name
                for name, p in self.centers.items()
                if (point.x() - p.x()) ** 2 + (point.y() - p.y()) ** 2 <= 42**2
            ),
            None,
        )

    def edge_at(self, point):
        return next(
            (edge for region, edge in reversed(self.regions) if region.contains(point)), None
        )

    def mousePressEvent(self, e):
        self.layout_timer.stop()
        if self.console.worker or e.button() != Qt.MouseButton.LeftButton:
            return
        node = self.node_at(e.position())
        edge = self.edge_at(e.position())
        self.selected = edge
        self.selected_node = node
        move = not bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self.drag = (
            (node, move, e.position(), self.centers[node] - e.position(), edge) if node else None
        )
        self.update()

    def mouseMoveEvent(self, e):
        if self.drag and self.drag[1] and not self.console.worker:
            pos = e.position() + self.drag[3]
            self.console.config.policy_config.setdefault("transition_positions", {})[
                self.drag[0]
            ] = [
                max(40, min(self.width() - 40, pos.x())),
                max(24, min(self.height() - 24, pos.y())),
            ]
            self.update()

    def mouseReleaseEvent(self, e):
        if (
            self.drag
            and not self.drag[1]
            and not self.console.worker
            and (self.drag[2] - e.position()).manhattanLength() > 10
        ):
            node, _, _, _, edge = self.drag
            target = self.node_at(e.position())
            edges = self.edges()
            if target and node != target:
                self.console.config.policy_config['graph_edited'] = True
                if edge and node in (edge["source"], edge["target"]):
                    key = "source" if edge["source"] == node else "target"
                    other = "source" if key == "target" else "target"
                    if edge[other] != target:
                        edge[key] = target
                elif not any(r["source"] == node and r["target"] == target for r in edges):
                    edges.append(self.new_edge(node, target))
        self.drag = None
        self.update()

    def mouseDoubleClickEvent(self, e):
        self.drag = None
        node = self.node_at(e.position())
        if node and not self.console.worker:
            self.change_node('rename', node)
            return
        edge = self.edge_at(e.position())
        if edge is None or self.console.worker:
            return
        self.edit_condition(edge)

    def change_node(self, mode, node=None):
        if self.console.worker:
            return
        cfg = self.console.config
        policy = cfg.policy_config
        states = dict(state_inputs(cfg))
        node = node or getattr(self, 'selected_node', None)
        if mode != 'add' and node not in states:
            return
        if node == policy.get('safe_class', 'idle') and mode == 'delete':
            QMessageBox.information(self, 'SMbridge', ('不能删除安全状态', 'The safe state cannot be removed')[self.console.en])
            return
        if mode != 'delete':
            name, ok = QInputDialog.getText(self, 'SMbridge', ('状态名称', 'State name')[self.console.en], text=node if mode == 'rename' else '')
            name = name.strip()
            if not ok or not name or name in states:
                return
        if mode == 'add':
            inputs = [m.signal for m in cfg.mappings]
            source = match_command(name, inputs)
            states[name] = source
            safe = policy.get('safe_class', 'idle')
            if safe in states and safe != name:
                edges = self.edges()
                policy['state_inputs'] = states
                edges.extend([self.new_edge(safe, name), self.new_edge(name, safe)])
        else:
            edges = self.edges()
            positions = policy.setdefault('transition_positions', {})
            if node in policy.get('mode_actions', {}):
                cmd = policy['mode_actions'].pop(node)
                if mode == 'rename':
                    policy['mode_actions'][name] = cmd
            if node in policy.get('mode_idles', []):
                policy['mode_idles'] = [name if s == node else s for s in policy['mode_idles'] if mode != 'delete' or s != node]
            if mode == 'delete':
                del states[node]
                positions.pop(node, None)
                edges[:] = [e for e in edges if node not in (e['source'], e['target']) and not any(r.get('state') == node for r in e.get('condition_config', {}).get('conditions', []))]
            else:
                states = {name if k == node else k: v for k, v in states.items()}
                if node == policy.get('safe_class', 'idle'):
                    policy['safe_class'] = name
                if node in positions:
                    positions[name] = positions.pop(node)
                for edge in edges:
                    for k in ('source', 'target'):
                        if edge[k] == node:
                            edge[k] = name
                    for rule in edge.get('condition_config', {}).get('conditions', []):
                        if rule.get('state') == node:
                            rule['state'] = name
                for row in cfg.outputs:
                    if row.signal == node:
                        row.signal = name
        policy['state_inputs'] = states
        policy['graph_edited'] = True
        self.selected_node = None if mode == 'delete' else name
        self.console.refresh()

    def edit_condition(self, edge):
        en = self.console.en
        dlg = QDialog(self)
        dlg.setWindowTitle(("转移条件", "Transition condition")[en])
        outer = QVBoxLayout(dlg)
        outer.addWidget(
            QLabel(("转移配置：", "Transition: ")[en] + edge["source"] + " → " + edge["target"])
        )
        grid = QGridLayout()
        evidence = QWidget()
        evidence.setLayout(grid)
        outer.addWidget(evidence)
        rule = edge.get("condition_config") or self.default_rule(edge["source"], edge["target"])
        from .evidence import OPS, condition, conditions, describe
        entries = []
        for i, title in enumerate(['', '变量', '状态', '关系', '阈值', '时间窗口 (s)', '覆盖关系', '覆盖率 (%)']):
            grid.addWidget(QLabel((title, ['', 'Variable', 'State', 'Relation', 'Threshold', 'Window (s)', 'Relation', 'Coverage (%)'][i])[en]), 0, i)

        def add(row):
            def combo(choices, value):
                box = RoundedComboBox()
                box.addItems(choices)
                box.setCurrentText(value)
                return box
            def number(value, maximum):
                box = QDoubleSpinBox()
                box.setDecimals(4)
                box.setRange(0., maximum)
                box.setValue(value)
                return box
            join = combo(['and','or'], row.get('join','and'))
            cfg = self.console.config
            pairs = state_inputs(cfg)
            kind = cfg.policy_config.get('input_kind')
            prefix = row['variable'][0] if kind == 'mixed' else 'V' if kind == 'value' else 'P'
            choices = [f'{p}_{end}' for p in ('PV' if kind == 'mixed' else prefix)
                       for end in ('target','source','X') if end == 'X' or pairs.get(edge[end])]
            desired = prefix + row['variable'][1:]
            var = combo(choices, desired if desired in choices else prefix+'_X')
            names = condition_states(cfg, edge['source'], edge['target'])
            saved = row.get('state', edge['target'])
            state = combo(names, saved if saved in names else next((n for n in names if pairs.get(n)==saved), saved))
            op = combo(list(OPS), row['operator'])
            threshold = number(row['threshold'], 1.)
            if prefix == 'V':
                threshold.setRange(-1e12, 1e12)
                threshold.setValue(row['threshold'])
            var.currentTextChanged.connect(lambda v: threshold.setRange(-1e12, 1e12) if v.startswith('V') else threshold.setRange(0., 1.))
            window = number(row['time_window_s'], 1000.)
            rel = combo(list(OPS), row['coverage_operator'])
            coverage = number(100*row['coverage'], 100.)
            widgets = (join,var,state,op,threshold,window,rel,coverage)
            for i, widget in enumerate(widgets):
                grid.addWidget(widget, len(entries)+1, i)
            entries.append(widgets)
            join.setVisible(len(entries)>1)
            var.currentTextChanged.connect(lambda v: state.setVisible(v.endswith('_X')))
            state.setVisible(var.currentText().endswith('_X'))

        for row in conditions(rule) or [condition()]:
            add(row)
        after = QCheckBox(('本状态输出一帧后', 'After one output frame')[en])
        outer.addWidget(after)
        button = QPushButton(('+ 添加条件', '+ Add condition')[en])
        outer.addWidget(button)
        button.clicked.connect(lambda: add(condition()))
        after.toggled.connect(evidence.setHidden)
        after.toggled.connect(button.setHidden)
        after.setChecked(rule.get('trigger', {}).get('kind') == 'after_output')
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        outer.addWidget(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        rows = []
        for j,v,s,o,t,w,r,c in entries:
            result = condition(v.currentText(), o.currentText(), t.value(), w.value(), r.currentText(), c.value()/100.)
            result['join'] = j.currentText()
            if v.currentText().endswith('_X'):
                result['state'] = s.currentText()
            rows.append(result)
        edge['condition_config'] = {'trigger': {'kind':'after_output'}} if after.isChecked() else {'conditions':rows}
        edge['condition'] = after.text() if after.isChecked() else describe(rows)
        self.console.config.policy_config['graph_edited'] = True
        self.update()


class SignalDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(max(32,option.fontMetrics.height()+14))
        return size

    def __init__(self, console, side, tree):
        super().__init__(tree)
        self.console, self.side = console, side

    def paint(self, painter, option, index):
        if index.column() != 0:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.features &= ~QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        opt.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        brush = index.siblingAtColumn(1).data(Qt.ItemDataRole.ForegroundRole)
        color = brush.color() if brush else QColor('#167d8d')
        checked = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked.value
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(color, 1.5))
        painter.setBrush(color if checked else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(opt.rect.center()), 5.5, 5.5)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if index.column() == 0 and event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if self.console.worker or not (index.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                return False
            role = Qt.ItemDataRole.CheckStateRole
            value = Qt.CheckState.Unchecked if index.data(role) == Qt.CheckState.Checked.value else Qt.CheckState.Checked
            return model.setData(index, value.value, role)
        return super().editorEvent(event, model, option, index)

    def createEditor(self, parent, option, index):
        if self.side or index.column() != 1 or self.console.worker:
            return None
        return super().createEditor(parent, option, index)

    def setModelData(self, editor, model, index):
        value = editor.text().strip()
        rows = self.console.config.mappings
        row = index.row()
        if not value or any(r.signal == value for i, r in enumerate(rows) if i != row):
            return
        obj = rows[row]
        cfg = self.console.config
        states = state_inputs(cfg)
        cfg.policy_config['state_inputs'] = {s: value if src == obj.signal else src for s, src in states.items()}
        for out in cfg.outputs:
            if out.value_input == obj.signal:
                out.value_input = value
        obj.input_value = obj.input_value or obj.signal
        obj.name = obj.signal = value
        model.setData(index, value)
        QTimer.singleShot(0, self.console.refresh)


def configured_output_catalog(config):
    if config.task == 'arm_five':
        return {}, {}
    try:
        _, _, catalog = load_output_protocol(config.output_protocol_path)
    except (ValueError, OSError, TypeError):
        catalog = {x.signal: (x.action, x.value) for x in config.outputs}
    return catalog, {}


class BridgeGUI(Window):
    MANUAL_STOP = '操作员点击停止'
    report = Signal(str)
    connection = Signal(str, str)
    samples = Signal(dict)
    done = Signal()
    sent = Signal(dict)
    state_changed = Signal(str)

    def __init__(self, config=None, *, lang="ch"):
        super().__init__("肌电信号到飞控信号桥接")
        self.setStyleSheet(
            "QMainWindow,QWidget#workspace {background:#edf1f4;} QGroupBox {border-color:#d5dde4;} QTreeWidget {background:#f5f7f8;color:#17212b;border:0;}"
            '''
            QScrollBar {background:#edf2f3;border:0;margin:0;}
            QScrollBar:vertical {width:10px;} QScrollBar:horizontal {height:10px;}
            QScrollBar::handle {background:#9bb3b8;border-radius:4px;}
            QScrollBar::handle:vertical {min-height:28px;} QScrollBar::handle:horizontal {min-width:28px;}
            QScrollBar::handle:hover {background:#658d95;}
            QScrollBar::add-line,QScrollBar::sub-line {height:0;width:0;}
            QScrollBar::add-page,QScrollBar::sub-page {background:transparent;}
            QHeaderView::section {background:#e9eff1;color:#405861;border:0;border-bottom:1px solid #cbd9dc;padding:3px 5px;font-weight:bold;}
            QDoubleSpinBox,QSpinBox {padding-right:22px;}
            QAbstractSpinBox::up-button,QAbstractSpinBox::down-button {subcontrol-origin:border;width:20px;background:#e9f1f2;border-left:1px solid #ccdade;}
            QAbstractSpinBox::up-button {subcontrol-position:top right;border-top-right-radius:5px;}
            QAbstractSpinBox::down-button {subcontrol-position:bottom right;border-bottom-right-radius:5px;}
            QAbstractSpinBox::up-button:hover,QAbstractSpinBox::down-button:hover {background:#cce6e6;}
            '''
            f'QAbstractSpinBox::up-arrow {{image:url("{(ASSETS / "spin-chevron-up.svg").as_posix()}");width:10px;height:7px;}}'
            f'QAbstractSpinBox::down-arrow {{image:url("{(ASSETS / "dropdown-chevron.svg").as_posix()}");width:10px;height:7px;}}'
        )
        self.config = config or default_config()
        self.descriptions = {}
        self.tls_mode=self.config.task=='arm_five'; self.tls_options=None; self.selected_upstream_stream=None; self.last_sent={}
        self.profile_settings = QSettings('BCIControl','SMbridge')
        if self.tls_mode and not (self.config.mappings or self.config.outputs or self.config.policy_config.get('graph_edited') or self.config.policy_config.get('transitions')):
            name = self.profile_settings.value('profiles/selected','input')
            self.restore_profile(name if name in NAMES else 'input')
        self.live_sources = None
        self.listener = None
        self._locked_listener = None
        self.sent.connect(lambda values: setattr(self,'last_sent',values))
        self.protocol_catalog, self.descriptions = configured_output_catalog(self.config)
        self.en = lang == "en"
        self.worker = None
        self.stop_reason = ''
        self.connection_status = ("stopped", "")
        self.input_monitor = LSLValueMonitor(
            lambda: {
                StreamSpec(*spec): rows
                for spec, rows in lsl_source_groups(self.config.mappings).items()
            },
            lambda: [x.signal for x in self.config.mappings],
            event_callback=lambda state, detail: self.report.emit(f"{state} · {detail}"),
        )
        self.monitor = LSLValueMonitor(
            lambda: {
                StreamSpec(
                    "name", self.config.output_stream_name, self.config.output_stream_type
                ): None
            },
            lambda: [x.signal for x in self.config.outputs],
            output=True,
        )
        self.mixer = KeyboardProbabilityMixer()
        self.pressed = set()
        self.lock = threading.Lock()
        self.bindings = []
        self.history = [deque(maxlen=120), deque(maxlen=120)]
        self.latest = {}
        self.resize(1120, 780)
        for widget in (self.logo, self.heading, self.version_label):
            self.header.removeWidget(widget)
        titles = QVBoxLayout()
        titles.setSpacing(4)
        self.header.insertLayout(0, titles)
        titles.addWidget(self.heading)
        self.heading.setStyleSheet("font-size:20pt;font-weight:bold;color:#17212b;")
        subtitle = QLabel()
        subtitle.setStyleSheet("color:#687580;")
        titles.addWidget(subtitle)
        self.header.setContentsMargins(8, 6, 8, 6)
        self.header.setSpacing(16)
        self.header.addWidget(self.status)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.header_start = QPushButton()
        self.header.addWidget(self.header_start)
        self.header_start.clicked.connect(lambda: self.toggle_listener() if self.tls_mode else self.start_stop())
        self.reinitialize = QPushButton('重新初始化' if not self.en else 'Reinitialize')
        self.header.addWidget(self.reinitialize)
        self.reinitialize.hide()
        self.reinitialize.clicked.connect(self.reinitialize_action)
        self.certificates = QPushButton()
        self.header.addWidget(self.certificates)
        self.certificates.clicked.connect(self.open_certificates)
        self.lang = QPushButton()
        button_width = max(104, self.certificates.fontMetrics().horizontalAdvance('TLS certificates') + 26)
        for button in (self.header_start, self.lang, self.certificates):
            button.setFixedSize(button_width, 40)
        self.header.addWidget(self.lang)
        self.lang.clicked.connect(self.toggle)
        brand = QVBoxLayout()
        brand.setSpacing(2)
        self.header.addLayout(brand)
        brand.addWidget(self.logo, 0, Qt.AlignmentFlag.AlignRight)
        brand.addWidget(self.version_label, 0, Qt.AlignmentFlag.AlignRight)
        self.bindings.append(
            (
                subtitle.setText,
                (
                    "EMG / LSL -> 固定 alpha EMA -> 状态机 -> 飞控信号",
                    "EMG / LSL -> Fixed-alpha EMA -> StateMachine -> Flight Control",
                ),
            )
        )
        row = QHBoxLayout()
        self.body.addLayout(row, 1)
        self.lists = []
        self.plots = []
        self.editables = []
        self.selection_buttons = [[], []]
        for i in range(2):
            col = group(row, "")
            heading = QHBoxLayout()
            col.addLayout(heading)
            section = QLabel()
            section.setMinimumHeight(30)
            section.setStyleSheet("font-weight:600;")
            heading.addWidget(section)
            heading.addStretch()
            if i:
                self.profiles = RoundedComboBox()
                self.profiles.setPlaceholderText('选择预设')
                self.profiles.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                self.profiles.customContextMenuRequested.connect(self.rename_profile)
                for key, title in NAMES.items():
                    self.profiles.addItem(self.profile_settings.value('profiles/name/' + key, title),key)
                view = self.profiles.view()
                view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                view.customContextMenuRequested.connect(lambda pos: self.rename_profile(pos, view.indexAt(pos).row()))
                self.profiles.activated.connect(self.choose_profile)
                self.editables.append(self.profiles)
                self.library = self.button(heading, '下游动作库', 'Downstream actions', self.show_library)
                self.protocol = QPushButton()
                self.protocol.clicked.connect(self.choose_protocol)
                heading.addWidget(self.protocol)
                self.editables.append(self.protocol)
            else:
                self.select_source = QPushButton()
                self.select_source.clicked.connect(self.choose_upstream_source)
                heading.addWidget(self.select_source)
            self.bindings.append(
                (section.setText, [("输入", "Input"), ("输出", "Output")][i])
            )
            lst = QTreeWidget()
            lst.setMinimumHeight(160)
            lst.setUniformRowHeights(True)
            lst.setRootIsDecorated(False)
            lst.setColumnCount(5 if i else 3)
            lst.setItemDelegate(SignalDelegate(self, i, lst))
            lst.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            lst.itemChanged.connect(lambda item, column, s=i: self.toggle_row(s, item, column))
            col.addWidget(lst, 1)
            self.lists.append(lst)
            if i == 0:
                lst.installEventFilter(self)
            buttons = QHBoxLayout()
            for zh, en, mode in [
                ("添加动作" if i else "添加信号", "Add action" if i else "Add signal", "add"),
                ("配置", "Configure", "edit"),
                (
                    "删除动作" if i else "删除信号",
                    "Delete action" if i else "Delete signal",
                    "delete",
                ),
            ]:
                if i and mode != 'edit':
                    continue
                self.editables.append(
                    self.button(buttons, zh, en, lambda _, s=i, m=mode: self.edit_row(s, m))
                )
                if mode != "add":
                    self.selection_buttons[i].append(self.editables[-1])
            lst.itemSelectionChanged.connect(lambda s=i: self.update_selection(s))
            lst.itemDoubleClicked.connect(
                lambda item, column, s=i: (
                    self.edit_row(s, "edit")
                    if s or column == 2
                    else self.lists[s].editItem(item, 1)
                    if column == 1 and not self.worker
                    else None
                )
            )
            label = QLabel()
            col.addWidget(label)
            self.bindings.append(
                (
                    label.setText,
                    [
                        ("输入概率", "Input Probability"),
                        ("输出 LSL 实际活动", "Actual output LSL activity"),
                    ][i],
                )
            )
            plot = Plot(420, 92, "#f5f7f8")
            plot.setMinimumWidth(160)
            plot.setMaximumWidth(16777215)
            col.addWidget(plot)
            self.plots.append(plot)
            col.addLayout(buttons)
        self.settings_dialog = QDialog(self)
        self.bindings.append((self.settings_dialog.setWindowTitle, ('桥接配置', 'Bridge settings')))
        self.settings_dialog.setStyleSheet('''
            QCheckBox { spacing: 7px; }
            QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px;
                border: 1px solid #82959a; background: white; }
            QCheckBox::indicator:hover { border-color: #167d8d; }
            QCheckBox::indicator:checked { background: #167d8d; border-color: #167d8d;
                image: url("%s"); }
            QCheckBox::indicator:disabled { border-color: #aab8ba; background: #b7c4c6; }
        ''' % (ASSETS / 'check-white.svg').as_posix())
        settings_layout = QVBoxLayout(self.settings_dialog)
        lower = QHBoxLayout()
        settings_layout.addLayout(lower, 1)
        options = group(lower, "")
        opt = QGridLayout()
        options.addLayout(opt)
        self.combos = []
        for name, choices in [("smoother_type", SMOOTH), ("policy_type", POLICY)]:
            label = QLabel()
            opt.addWidget(label,len(self.combos),0)
            self.bindings.append(
                (
                    label.setText,
                    ("分类字段平滑", "Classification smoothing")
                    if choices is SMOOTH
                    else ("分类控制策略", "Classification strategy"),
                )
            )
            box = RoundedComboBox()
            opt.addWidget(box,len(self.combos),1)
            self.combos.append(box)
            self.editables.append(box)
            box.activated.connect(lambda _, n=name, b=box: self.choose(n, b.currentData()))
        self.feedback_switch = QCheckBox()
        opt.addWidget(self.feedback_switch, len(self.combos), 0, 1, 2)
        self.bindings.append((self.feedback_switch.setText, ('向上游回传机械臂反馈', 'Forward arm feedback upstream')))
        self.editables.append(self.feedback_switch)
        self.feedback_switch.clicked.connect(self.set_upstream_feedback)
        tolerance_label = QLabel()
        self.bindings.append((tolerance_label.setText, ('发布延时容差', 'Publish latency tolerance')))
        self.tolerance_box = RoundedComboBox()
        for multiplier in LATENCY_MULTIPLIERS:
            self.tolerance_box.addItem(f'x{multiplier}', multiplier)
        row = opt.rowCount()
        opt.addWidget(tolerance_label, row, 0); opt.addWidget(self.tolerance_box, row, 1)
        self.tolerance_label = tolerance_label
        self.editables.append(self.tolerance_box)
        self.tolerance_box.activated.connect(lambda i: self.choose('latency_multiplier', self.tolerance_box.itemData(i)))
        self.typed_fields = {}
        if self.tls_mode:
            for key, names in [('classification_fields', ('分类字段', 'Classification fields')),
                               ('regression_fields', ('回归字段', 'Regression fields'))]:
                field = QLineEdit()
                field.setPlaceholderText('dx, dy, …' if key == 'regression_fields' else 'x, b, …')
                label = QLabel()
                self.bindings.append((label.setText, names))
                row = opt.rowCount()
                opt.addWidget(label, row, 0); opt.addWidget(field, row, 1)
                self.typed_fields[key] = field
                self.editables.append(field)
                field.editingFinished.connect(lambda k=key: self.set_typed_fields(k))
            self.scalar_mode = RoundedComboBox()
            for key, names in [('pass', ('透传', 'Passthrough')), ('window', ('时间窗平滑', 'Time window')),
                               ('kalman', ('卡尔曼滤波', 'Kalman filter'))]:
                self.scalar_mode.addItem(names[self.en], key)
            label = QLabel()
            self.bindings.append((label.setText, ('回归处理', 'Regression filter')))
            row = opt.rowCount()
            opt.addWidget(label, row, 0); opt.addWidget(self.scalar_mode, row, 1)
            self.editables.append(self.scalar_mode)
            self.scalar_mode.activated.connect(self.choose_scalar_filter)
        self.parameter_grid = QGridLayout()
        parameter_row = QHBoxLayout()
        options.addLayout(parameter_row)
        parameter_title = QLabel()
        parameter_row.addWidget(parameter_title, 0, Qt.AlignmentFlag.AlignTop)
        self.bindings.append((parameter_title.setText, ("可控参数", "Parameters")))
        parameter_row.addStretch()
        self.parameter_panel = QWidget()
        self.parameter_panel.setLayout(self.parameter_grid)
        self.parameter_grid.setContentsMargins(0,0,0,0)
        options.addWidget(self.parameter_panel)
        self.parameter_panel.installEventFilter(self)
        self.fields = {}
        self.editables.append(
            self.button(parameter_row, "恢复默认值", "Restore defaults", self.restore_parameters)
        )
        parameter_row.setAlignment(self.editables[-1], Qt.AlignmentFlag.AlignTop)
        options.addStretch()
        frequencies = QGridLayout()
        options.addLayout(frequencies)
        for side, name in enumerate(("input_rate_hz", "output_rate_hz")):
            field = QDoubleSpinBox()
            field.setSuffix(" Hz")
            field.setRange(0.1, 1000)
            field.setValue(getattr(self.config, name))
            field.valueChanged.connect(lambda v, n=name: setattr(self.config, n, v))
            label = QLabel()
            if side == 0:
                self.poll_rate_label = label
            self.bindings.append((label.setText, [('LSL 轮询频率','LSL polling rate'),('输出频率','Output rate')][side]))
            frequencies.addWidget(label,0,side)
            frequencies.addWidget(field,1,side)
            self.editables.append(field)
            setattr(self, name, field)
        self.graph = Graph(self)
        self.state_changed.connect(self.graph.set_current_state)
        graph_box = group(lower, "状态转移图")
        tools = QHBoxLayout()
        graph_box.addLayout(tools)
        self.graph_switch = QCheckBox()
        self.direct_warning = QLabel()
        self.body.addWidget(self.direct_warning)
        tools.addWidget(self.graph_switch)
        self.bindings.append((self.graph_switch.setText, ('启用概率转移图', 'Enable probability graph')))
        self.graph_switch.clicked.connect(lambda checked: (self.config.policy_config.update(graph_enabled=checked), self.refresh()))
        self.editables.append(self.graph_switch)
        self.button(tools, '重新排列', 'Rearrange', self.graph.rearrange)
        for mode, zh, en in [('add', '添加节点', 'Add node'), ('delete', '删除节点', 'Delete node')]:
            self.editables.append(self.button(tools, zh, en, lambda _, m=mode: self.graph.change_node(m)))
        self.graph.setToolTip(('拖动移动节点；Shift + 拖动连线', 'Drag to move; Shift-drag to connect')[self.en])
        lower.setStretch(0, 1)
        lower.setStretch(1, 2)
        self.graph.setMinimumWidth(320)
        graph_box.addWidget(self.graph)
        self.graph_box = graph_box.parentWidget()
        self.bindings.append((self.graph_box.setTitle, ("状态转移图", "State transitions")))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1500)
        self.log.setMaximumHeight(110)
        log_box = group(self.body, "运行日志")
        log_box.addWidget(self.log)
        self.bindings.append((log_box.parentWidget().setTitle, ("运行日志", "Runtime log")))
        footer = QHBoxLayout()
        self.centralWidget().layout().addLayout(footer)
        footer.addStretch()
        self.start = QPushButton()
        self.start.setStyleSheet("background:#167d8d;color:white;padding:7px 20px;")
        footer.addWidget(self.start)
        self.start.clicked.connect(self.start_stop)
        self.settings_button = self.button(footer, '桥接配置', 'Bridge settings', self.open_bridge_settings)
        settings_buttons = QHBoxLayout()
        settings_layout.addLayout(settings_buttons)
        settings_buttons.addStretch()
        settings_buttons.addWidget(self.profiles)
        self.editables.append(self.button(settings_buttons, "导入配置", "Import", lambda _checked=False: self.load()))
        self.button(settings_buttons, "保存配置", "Save", self.save)
        self.button(settings_buttons, "关闭", "Close", self.settings_dialog.close)
        self.button(footer, "关闭", "Close", self.close)
        for i in range(1, footer.count()):
            widget = footer.itemAt(i).widget()
            widget.setMinimumHeight(38)
            widget.setMinimumWidth((146, 128, 128, 128, 88)[i-1])
        self.report.connect(self.log.appendPlainText)
        self.connection.connect(self.show_connection)
        self.samples.connect(self.receive)
        self.done.connect(self.finished)
        self.on_blur = self.clear_keys
        self.on_press = lambda e: self.change_key(e.keysym, True)
        self.on_release = lambda e: self.change_key(e.keysym, False)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.redraw)
        self.timer.start(80)
        if not self.tls_mode:
            self.input_monitor.start()
            self.monitor.start()
        self.refresh()
        self.ensurePolished()
        screen = self.screen().availableGeometry()
        if screen.height() < 1000:
            from PySide6.QtWidgets import QGroupBox
            for panel in self.findChildren(QGroupBox):
                margin = 12 if panel.title() else 0
                panel.setStyleSheet(f'QGroupBox {{padding:4px;margin-top:{margin}px;}}')
                panel.layout().setContentsMargins(6, 4, 6, 4)
                panel.layout().setSpacing(3)
            self.graph.setMinimumHeight(196)
            self.log.setFixedHeight(48)
        outer = self.centralWidget().layout()
        from PySide6.QtWidgets import QScrollArea
        scroll = self.findChild(QScrollArea)
        height = outer.sizeHint().height() - scroll.sizeHint().height() + self.body.sizeHint().height() + 8
        self.resize(min(1200, screen.width()-16), min(max(800, height), screen.height()-40))
        self.settings_dialog.resize(min(1280,screen.width()-16),min(640,screen.height()-40))

    def open_bridge_settings(self):
        self.settings_dialog.showNormal()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def button(self, layout, zh, en, fn):
        b = QPushButton()
        layout.addWidget(b)
        b.clicked.connect(fn)
        self.bindings.append((b.setText, (zh, en)))
        return b

    def set_upstream_feedback(self, enabled):
        self.config.tls['upstream_feedback'] = enabled
        if self.tls_options:
            self.tls_options[0].upstream_feedback = enabled

    def open_certificates(self, checked=False, *, input_only=False):
        from .qt_tls import configure
        from .tls_settings import options_for, snapshot
        previous = self.tls_options or ((options_for(self.config.tls), '') if self.config.tls else None)
        options = configure(self, previous, self.en, include_upstream=self.tls_mode, input_only=input_only)
        if options:
            if input_only and previous:
                for key, value in vars(previous[0]).items():
                    if key.startswith('arm_') or key == 'keyboard_relay': setattr(options[0], key, value)
            self.tls_options = options
            if self.tls_mode:
                self.config.tls = snapshot(options[0])
            self.refresh()

    def apply_upstream_stream(self, stream, enabled=None):
        palette = ("#167d8d", "#d65c5c", "#d19a24", "#4776b4", "#9b6ab0", "#2e8b57", "#c26d3a", "#5c6bc0")
        mappings = []
        color_idx = 0
        stream_label = stream.source_id or stream.name or "TLS"
        for name in stream.action_names:
            if name.lower() == "idle":
                color = "#687580"
            else:
                color = palette[color_idx % len(palette)]
                color_idx += 1
            mappings.append(
                ActionMapping(
                    name=name,
                    side="left",
                    signal=name,
                    input_field="class",
                    input_value=name,
                    input_mode="lsl" if enabled is None or name in enabled else "disabled",
                    input_mode_before_disabled="lsl",
                    stream_name=stream_label,
                    stream_type="Classification",
                    stream_property="source_id" if stream.source_id else "name",
                    color=color,
                )
            )
        self.selected_upstream_stream = stream
        self.config.policy_config['input_kind'] = stream.input_kind
        if enabled is None and self.config.mappings and all(m.stream_name == stream_label for m in self.config.mappings):
            previous = {m.input_value: m for m in self.config.mappings}
            mappings = [copy.deepcopy(previous.get(m.input_value, m)) for m in mappings]
        self.config.mappings = mappings
        if stream.nominal_srate and math.isfinite(stream.nominal_srate) and stream.nominal_srate > 0:
            self.config.input_rate_hz = float(stream.nominal_srate)
        self.live_sources.select(stream, mappings)
        self.latest = {}
        self.refresh()
        self.log.appendPlainText(
            ("已选取上游数据源：", "Selected upstream data source: ")[self.en]
            + stream.display_label()
        )

    def choose_upstream_source(self):
        catalog = self.live_sources
        if catalog is None:
            return
        t = lambda zh, eng: eng if self.en else zh
        dlg = QDialog(self)
        dlg.setWindowTitle(t("选取上游数据源", "Select upstream data source"))
        dlg.setMinimumWidth(560)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            t(
                "以下为当前上游 TLS 传入的分类流，选择后将自动读取该流的状态配置：",
                "Available upstream TLS classification streams. Selecting one loads its class config:",
            ),
            dlg,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        stream_list = QListWidget(dlg)
        layout.addWidget(stream_list)
        classes = QListWidget(dlg)
        layout.addWidget(classes)
        def load_classes(current, previous):
            classes.clear()
            if not current: return
            stream = current.data(Qt.ItemDataRole.UserRole)
            enabled = {m.input_value for m in self.config.mappings if m.input_mode != 'disabled'} if stream == self.selected_upstream_stream else set(stream.action_names)
            for name in stream.action_names:
                item = QListWidgetItem(name, classes)
                item.setCheckState(Qt.CheckState.Checked if name in enabled else Qt.CheckState.Unchecked)
        stream_list.currentItemChanged.connect(load_classes)

        status_lbl = QLabel(dlg)
        status_lbl.setWordWrap(True)
        layout.addWidget(status_lbl)

        btn_row = QHBoxLayout()
        refresh_btn = QPushButton(t("刷新流列表", "Refresh streams"), dlg)
        btn_row.addWidget(refresh_btn)
        btn_row.addStretch(1)
        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            dlg,
        )
        btn_row.addWidget(box)
        layout.addLayout(btn_row)

        discovered = []

        def reload_streams():
            if catalog is not self.live_sources:
                dlg.reject()
                return
            streams = catalog.streams()
            box.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(streams))
            status_lbl.setText(t(f'已发现 {len(streams)} 个数据源', f'{len(streams)} sources found') if streams else t('等待上游发送数据…', 'Waiting for upstream data…'))
            if streams == discovered: return
            prior = stream_list.currentItem()
            selected = prior.data(Qt.ItemDataRole.UserRole) if prior else self.selected_upstream_stream
            stream_list.clear()
            discovered.clear()
            discovered.extend(streams)
            if not streams:
                status_lbl.setText(
                    t("未检测到上游分类流，请确认上游解码器已发送数据后重试。", "No upstream classification streams detected.")
                )
                return
            status_lbl.setText(
                t(f"共发现 {len(streams)} 个上游流", f"Found {len(streams)} upstream stream(s)")
            )
            for s in streams:
                item = QListWidgetItem(s.display_label())
                item.setData(Qt.ItemDataRole.UserRole, s)
                stream_list.addItem(item)
            stream_list.setCurrentRow(streams.index(selected) if selected in streams else 0)

        refresh_btn.clicked.connect(reload_streams)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        stream_list.itemDoubleClicked.connect(lambda _item: dlg.accept())
        reload_streams()
        timer = QTimer(dlg)
        timer.timeout.connect(reload_streams)
        timer.start(500)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            current = stream_list.currentItem()
            if current is not None:
                chosen = current.data(Qt.ItemDataRole.UserRole)
                enabled = {classes.item(i).text() for i in range(classes.count()) if classes.item(i).checkState() == Qt.CheckState.Checked}
                if catalog is self.live_sources and chosen in catalog.streams() and enabled:
                    self.apply_upstream_stream(chosen, enabled)
        timer.stop()

    def toggle(self):
        self.en = not self.en
        self.refresh()

    def update_selection(self, side):
        enabled = (not self.worker or (side and self.downstream_connected())) and bool(self.lists[side].selectedItems())
        for button in self.selection_buttons[side]:
            button.setEnabled(enabled)

    def remember_profile(self):
        p = self.config.policy_config
        name = p.get('profile')
        if self.tls_mode and name in NAMES:
            self.profile_settings.setValue('profiles/selected', name)
            if name != 'input' or self.config.mappings:
                snapshot = dict(policy=p,outputs=[asdict(o) for o in self.config.outputs])
                self.profile_settings.setValue('profiles/'+name,json.dumps(snapshot))

    def restore_profile(self, name):
        apply_profile(self.config,name)
        raw = self.profile_settings.value('profiles/'+name)
        if raw:
            try:
                snapshot = json.loads(raw)
                policy = snapshot['policy']
                if policy['profile'] == name:
                    self.config.outputs = [OutputSignal(**o) for o in snapshot['outputs']]
                    self.config.policy_config = policy
                    migrate_gamepad_graph(self.config)
                    migrate_drone_directions(self.config)
            except (KeyError,ValueError,TypeError):
                pass

    def choose_profile(self, index):
        name = self.profiles.itemData(index)
        if name:
            self.remember_profile()
            self.restore_profile(name)
            self.profile_settings.setValue('profiles/selected',name)
        self.refresh()

    def rename_profile(self, _position, index=None):
        index = self.profiles.currentIndex() if index is None else index
        if index < 0:
            return
        key = self.profiles.itemData(index)
        current = self.profiles.itemText(index)
        self.profiles.hidePopup()
        title, ok = QInputDialog.getText(self, '重命名预设', '显示名称', text=current)
        title = title.strip()
        if not ok or not title:
            return
        self.profile_settings.setValue('profiles/name/' + key, title)
        self.profile_settings.sync()
        self.profiles.setItemText(index, title)

    def set_typed_fields(self, key):
        field = self.typed_fields[key]
        names = list(dict.fromkeys(n.strip() for n in field.text().replace('，', ',').split(',') if n.strip()))
        other = 'regression_fields' if key == 'classification_fields' else 'classification_fields'
        overlap = set(names).intersection(self.config.policy_config.get(other, ()))
        if overlap:
            field.setText(', '.join(self.config.policy_config.get(key, ())))
            QMessageBox.warning(self, '字段冲突', ', '.join(sorted(overlap)))
            return
        self.config.policy_config[key] = names

    def choose_scalar_filter(self, index):
        self.config.policy_config['regression_filter'] = self.scalar_mode.itemData(index)
        self.rebuild_fields()

    def refresh(self):
        self.poll_rate_label.setVisible(not self.tls_mode)
        self.input_rate_hz.setVisible(not self.tls_mode)
        migrate_claw(self.config)
        profile = self.config.policy_config.get('profile','')
        self.profiles.setCurrentIndex(self.profiles.findData(profile))
        self.profiles.setVisible(self.tls_mode)
        sync_outputs(self.config, self.edit_catalog(), {d['executor_field']:k for k,d in self.descriptions.items() if 'executor_field' in d}, preview=self.tls_mode)
        if self.selected_upstream_stream is not None:
            src_name = (
                self.selected_upstream_stream.source_id
                or self.selected_upstream_stream.name
                or self.selected_upstream_stream.session_hex[:8]
            )
            self.select_source.setText(
                (f"数据源: {src_name}", f"Source: {src_name}")[self.en]
            )
            self.select_source.setToolTip(self.selected_upstream_stream.display_label())
        else:
            self.select_source.setText(("选取数据源", "Select data source")[self.en])
            self.select_source.setToolTip(
                ("列出上游 TLS 传入的分类流并自动读取状态配置", "List upstream TLS classification streams and load class config")[self.en]
            )
        self.select_source.setVisible(self.tls_mode)
        self.protocol.setText(
            ("输出协议: ", "Output protocol: ")[self.en]
            + Path(self.config.output_protocol_path).name
        )
        self.protocol.setToolTip(
            str(resolve_output_protocol_path(self.config.output_protocol_path))
        )
        for setter, labels in self.bindings:
            setter(labels[self.en])
        if self.tls_mode:
            for setter, labels in self.bindings:
                if labels[0].startswith('EMG / LSL'): setter(('分类概率 / 权重 → 状态机 → 五路机械臂','Classification → State machine → Five-key arm')[self.en])
                elif labels[0]=='输出 LSL 实际活动': setter(('输出 · 已发送（实线） / 回归处理值（虚线）','Output: sent (solid) / filtered (dashed)')[self.en])
        elif self.config.task == "pneumatic_glove":
            for setter, labels in self.bindings:
                if labels[0].startswith("EMG / LSL"):
                    setter(
                        (
                            "EMG / LSL -> 固定 alpha EMA -> 状态机 -> 气动手套",
                            "EMG / LSL -> Fixed-alpha EMA -> StateMachine -> Pneumatic Glove",
                        )[self.en]
                    )
        if self.tls_mode:
            heading = ("分类信号到机械臂桥接", "Classification to Arm Bridge")
        elif self.config.task == "pneumatic_glove":
            heading = ("肌电信号到气动手套桥接", "EMG to Pneumatic Glove Bridge")
        else:
            heading = ("肌电信号到飞控信号桥接", "EMG to Flight-Control Signal Bridge")
        self.heading.setText(heading[self.en])
        self.setWindowTitle(f"{self.heading.text()} · {self.version_label.text()}")
        self.lang.setText("中文" if self.en else "EN")
        self.certificates.setText(('TLS 证书', 'TLS certificates')[self.en])
        start_text = (("中断桥接", "Interrupt bridge") if self.worker else ("启动桥接", "Start bridge"))[self.en]
        start_style = 'background:%s;color:white;font-weight:bold;' % ('#b84a4a' if self.worker else '#126b79')
        self.start.setText(start_text)
        self.start.setStyleSheet(start_style)
        self.header_start.setText((("中断", "Interrupt") if self.worker else ("启动", "Start"))[self.en])
        if self.tls_mode:
            self.header_start.setText((('停止监听','Stop listening') if self.listener else ('启动监听','Start listening'))[self.en])
            if self.worker or self.listener is None:
                self._locked_listener = self.listener
            self.header_start.setEnabled(self.listener is None or self.listener is not self._locked_listener)
            self.start.setText((('停止发布','Stop publishing') if self.worker else ('启动发布','Start publishing'))[self.en])
        self.header_start.setStyleSheet('QPushButton {' + start_style + '} QPushButton:disabled {background:#dedede;color:#666;}')
        self.render_connection()
        for side, (lst, items) in enumerate(
            zip(self.lists, [self.config.mappings, self.config.outputs], strict=True)
        ):
            lst.blockSignals(True)
            selection = lst.currentIndex().row() if lst.selectedItems() else -1
            lst.clear()
            lst.setHeaderLabels(
                [
                    ("启用", "Enabled")[self.en],
                    *((('状态', 'State')[self.en], ('输出动作名', 'Output action')[self.en]) if side else (('信号', 'Signal')[self.en],)),
                    ("配置", "Configuration")[self.en],
                    *([('对应输入','Input source')[self.en]] if side else []),
                ]
            )
            for x in items:
                mode = getattr(x, "input_mode", "")
                if side:
                    detail = (f'{x.value_input or "—"} → {x.action} ({x.component})' if x.component else
                              self.preview_action(x.action, x) if x.action else '—')
                elif self.tls_mode and mode!='disabled':
                    detail=f'TLS · {x.stream_name or "?"} · {x.input_value or x.signal}'
                elif mode == "lsl":
                    match = f"{x.stream_property}={x.stream_name}"
                    if (x.stream_property, x.stream_name) != ("type", x.stream_type):
                        match = f"type={x.stream_type} · {match}"
                    detail = f"LSL · {match} · {x.input_field}={x.input_value}"
                elif mode == "keyboard":
                    detail = ("键盘", "Keyboard")[self.en] + f" · {x.keyboard_key}"
                else:
                    detail = ("禁用", "Disabled")[self.en]
                item = QTreeWidgetItem(lst, ["", x.signal, x.action or '—', detail] if side else ["", x.signal, detail])
                item.setToolTip(2, item.text(2))
                if side:
                    item.setToolTip(3, detail)
                    binding = RoundedComboBox()
                    if x.component:
                        binding.addItem(('未绑定','Unbound')[self.en], '')
                        axes = self.config.policy_config.get('regression_fields', ())
                        choices = [m.signal for m in self.config.mappings if (m.input_value or m.signal) in axes]
                        for name in dict.fromkeys([*(choices or axes), x.value_input]):
                            if name:
                                binding.addItem(name, name)
                        binding.setCurrentIndex(binding.findData(x.value_input))
                        binding.currentIndexChanged.connect(lambda _, r=x, b=binding: self.bind_component(r, b.currentData()))
                    else:
                        binding.addItem(('中间态','Intermediate')[self.en], '')
                        for m in self.config.mappings:
                            binding.addItem(m.signal, m.signal)
                        binding.setCurrentIndex(max(0,binding.findData(state_inputs(self.config).get(x.signal))))
                        binding.currentIndexChanged.connect(lambda _, s=x.signal, b=binding: self.bind_state(s,b.currentData()))
                    binding.setEnabled(not self.worker)
                    lst.setItemWidget(item, 4, binding)
                if not self.worker:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                if x.color:
                    item.setForeground(1, QColor(x.color))
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if (x.enabled if side else mode != "disabled")
                    else Qt.CheckState.Unchecked,
                )
                if self.worker:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            lst.resizeColumnToContents(0)
            lst.resizeColumnToContents(1)
            if side:
                lst.resizeColumnToContents(2)
                lst.resizeColumnToContents(4)
            if 0 <= selection < lst.topLevelItemCount():
                lst.setCurrentItem(lst.topLevelItem(selection))
            lst.blockSignals(False)
        for combo, choices, key in zip(
            self.combos, [SMOOTH, POLICY], ["smoother_type", "policy_type"], strict=True
        ):
            combo.clear()
            for k, v in choices.items():
                combo.addItem(v[self.en], k)
            combo.setCurrentIndex(combo.findData(getattr(self.config, key)))
        for name in ("input_rate_hz", "output_rate_hz"):
            getattr(self, name).setValue(getattr(self.config, name))
        for control in self.editables:
            control.setEnabled(not self.worker)
        self.feedback_switch.setVisible(self.tls_mode)
        self.tolerance_label.setVisible(self.tls_mode)
        self.tolerance_box.setVisible(self.tls_mode)
        self.tolerance_box.setCurrentIndex(self.tolerance_box.findData(self.config.latency_multiplier))
        for key, field in self.typed_fields.items():
            if not field.hasFocus():
                field.setText(', '.join(self.config.policy_config.get(key, ())))
        if self.tls_mode:
            self.scalar_mode.setCurrentIndex(self.scalar_mode.findData(self.config.policy_config.get('regression_filter', 'pass')))
        self.feedback_switch.setChecked(self.config.tls.get('upstream_feedback', True))
        if self.tls_mode:
            self.protocol.setEnabled(False)
            self.select_source.setEnabled(self.live_sources is not None and not self.worker)
            self.certificates.setEnabled(not self.worker)
        for side in range(2):
            self.update_selection(side)
        self.graph_box.setVisible(True)
        self.graph_switch.setChecked(self.config.policy_config.get('graph_enabled', True))
        self.update_direct_warning()
        self.graph.setEnabled(not self.worker)
        self.graph.update()
        self.rebuild_fields()
        if not self.worker:
            self.draw_grids()

    def update_direct_warning(self):
        no_mode = self.config.policy_type != 'classification_state_machine' and self.config.policy_config.get('mode_idles')
        conflicts = ambiguous_inputs(self.config) if no_mode or passthrough(self.config) or self.config.policy_type == 'none' else []
        self.direct_warning.setVisible(bool(conflicts))
        self.direct_warning.setText(('透传已阻断：输入对应多个输出状态：','Passthrough blocked: ambiguous inputs: ')[self.en] + ', '.join(conflicts))

    def bind_component(self, row, source):
        row.value_input = source
        self.refresh()

    def bind_state(self, state, source):
        self.graph.edges()
        pairs = state_inputs(self.config)
        pairs[state] = source
        self.config.policy_config['state_inputs'] = pairs
        self.config.policy_config['graph_edited'] = True
        self.update_direct_warning()
        self.graph.update()

    def parameter_keys(self):
        smooth = {
            "classification_window": ("window_s", "max_hold_s"),
            "classification_ema": ("tau_s",),
            "classification_ema_fixed": ("fixed_alpha",),
        }
        policy = {
            "classification_state_machine": (
                "enter_threshold",
                "exit_threshold",
                "window_s",
                "required_ratio",
            ),
            "classification_hysteresis": (
                "enter_threshold",
                "switch_threshold",
                "exit_threshold",
                "margin",
                "confirm_s",
                "min_dwell_s",
            ),
            "classification_hold": ("action_hold_s", "safe_between_actions_s"),
        }
        return [
            ("smoother_config", k)
            for k in (
                "keyboard_transition_s",
                *smooth.get(self.config.smoother_type, ()),
                "stale_after_s",
            )
        ] + [("policy_config", k) for k in policy.get(self.config.policy_type, ())] + [
            ('policy_config', k) for k in {'window': ('regression_window_s',),
                'kalman': ('process_noise', 'measurement_noise')}.get(
                    self.config.policy_config.get('regression_filter') if self.tls_mode else None, ())]

    def set_parameter(self, section, key, value):
        getattr(self.config, section)[key] = value
        attr = "alpha" if key == "fixed_alpha" else key
        if hasattr(self.config, attr):
            setattr(self.config, attr, value)
        if key == 'enter_threshold':
            self.update_direct_warning()

    def rebuild_fields(self):
        while self.parameter_grid.count():
            widget = self.parameter_grid.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self.fields.clear()
        defaults = default_config()
        self.parameter_cells = []
        columns = 2
        for i, (section, key) in enumerate(self.parameter_keys()):
            label = (
                ("键盘过渡 (s)", "Keyboard transition (s)")[self.en]
                if key == "keyboard_transition_s"
                else key
            )
            r, c = divmod(i, columns)
            label = {'regression_window_s': ('回归时间窗 (s)', 'Regression window (s)'),
                     'process_noise': ('过程噪声 Q', 'Process noise Q'),
                     'measurement_noise': ('测量噪声 R', 'Measurement noise R')}.get(key, (label,label))[self.en]
            heading = QLabel(label)
            self.parameter_grid.addWidget(heading, 2 * r, c)
            value = getattr(self.config, section).get(key, getattr(defaults, section)[key])
            if key == "fixed_alpha":
                control = QWidget()
                line = QHBoxLayout(control)
                line.setContentsMargins(0, 0, 0, 0)
                slider = QSlider(Qt.Orientation.Horizontal)
                slider.setAccessibleName(label)
                slider.setRange(1, 100)
                slider.setValue(round(value * 100))
                readout = QLabel(f"{value:.2f}")
                line.addWidget(slider, 1)
                line.addWidget(readout)
                slider.valueChanged.connect(lambda v: self.set_parameter("smoother_config", "fixed_alpha", v / 100))
                slider.valueChanged.connect(lambda v, out=readout: out.setText(f"{v / 100:.2f}"))
                control.setEnabled(not self.worker)
                self.fields[section, key] = slider
                self.parameter_grid.addWidget(control, 2 * r + 1, c)
                self.parameter_cells.append((heading,control))
                continue
            field = QDoubleSpinBox()
            field.setDecimals(3)
            field.setRange(0, 1000 if key.endswith("_s") else 1)
            if key in ('regression_window_s', 'measurement_noise', 'process_noise'):
                field.setRange(.001, 60.)
            field.setSingleStep(0.01)
            field.setValue(value)
            field.valueChanged.connect(lambda v, s=section, k=key: self.set_parameter(s, k, v))
            field.setEnabled(not self.worker)
            self.fields[section, key] = field
            self.parameter_grid.addWidget(field, 2 * r + 1, c)
            self.parameter_cells.append((heading,field))
        self.reflow_parameters()

    def reflow_parameters(self):
        cells = getattr(self,'parameter_cells',[])
        if not cells:
            return
        spacing = max(0,self.parameter_grid.horizontalSpacing())
        width = max(120,*(label.sizeHint().width() for label,_ in cells))
        cols = max(1,min(len(cells),(self.parameter_panel.width()+spacing)//(width+spacing)))
        for c in range(self.parameter_grid.columnCount()):
            self.parameter_grid.setColumnStretch(c,0)
        for i,(label,control) in enumerate(cells):
            r,c = divmod(i,cols)
            self.parameter_grid.addWidget(label,2*r,c)
            self.parameter_grid.addWidget(control,2*r+1,c)
            self.parameter_grid.setColumnStretch(c,1)

    def restore_parameters(self):
        defaults = default_config()
        for section in ("smoother_config", "policy_config"):
            for key, value in getattr(defaults, section).items():
                if type(value) in (int, float):
                    self.set_parameter(section, key, value)
        self.config.input_rate_hz = defaults.input_rate_hz
        self.config.output_rate_hz = defaults.output_rate_hz
        self.refresh()

    def draw_grids(self, signed=False):
        for plot in self.plots:
            plot.delete("all")
            for y, label in [(8, "1"), (41, "0" if signed else "0.5"), (74, "-1" if signed else "0")]:
                plot.create_text(23, y, text=label, anchor="e", fill="#687580")
                plot.create_line(28, y, plot.width()-8, y, fill="#dce4e6")

    def toggle_row(self, side, item, column):
        if self.worker or column != 0:
            return
        index = self.lists[side].indexOfTopLevelItem(item)
        enabled = item.checkState(0) == Qt.CheckState.Checked
        if side:
            self.config.outputs[index].enabled = enabled
        else:
            mapping = self.config.mappings[index]
            if not enabled and mapping.input_mode != "disabled":
                mapping.input_mode_before_disabled = mapping.input_mode
                mapping.input_mode = "disabled"
            elif enabled and mapping.input_mode == "disabled":
                mapping.input_mode = mapping.input_mode_before_disabled
            # Let the delegate finish using the item before rebuilding the tree.
            QTimer.singleShot(0, self.refresh)

    def choose(self, name, value):
        setattr(self.config, name, value)
        self.refresh()

    def settings(self, key):
        if self.worker:
            return

        def validate(v):
            if not isinstance(v, dict):
                raise ValueError("需要 JSON 对象")
            trial = copy.deepcopy(self.config)
            setattr(trial, key, v)
            trial.alpha = float(trial.smoother_config.get("fixed_alpha", trial.alpha))
            trial.validate()
            return v

        v = edit(self, key, getattr(self.config, key), validate)
        if v is not None:
            setattr(self.config, key, v)
            self.config.alpha = float(
                self.config.smoother_config.get("fixed_alpha", self.config.alpha)
            )
            self.refresh()

    def edit_catalog(self):
        if self.tls_mode and self.live_sources:
            return {k:(k,1.) for k in self.live_sources.fields}
        return {} if self.tls_mode else self.protocol_catalog

    def catalog_label(self, label, action):
        details = self.live_sources.descriptions if self.downstream_connected() else self.descriptions
        detail = details.get(action, {})
        title = detail.get('name')
        text = f'{title} ({action})' if title else label if action.startswith('action:') else action
        axes = detail.get('axes')
        return f"{text} ({', '.join(axes)})" if axes else text

    def edit_row(self, side, mode):
        if side and mode == 'edit':
            tree = self.lists[side]
            index = tree.indexOfTopLevelItem(tree.currentItem())
            if index >= 0 and self.config.outputs[index].component:
                if not self.worker:
                    tree.itemWidget(tree.currentItem(), 4).showPopup()
                return
        live_edit = side and mode == 'edit' and self.downstream_connected()
        if self.worker and not live_edit:
            return
        catalog = None
        if side and mode == 'edit' and self.tls_mode and not live_edit:
            try:
                client = self.arm_catalog_client()
                if client is None:
                    return
                reply = client.request('fields')
                self.descriptions = reply['fields']
                catalog = {key: (key, 1.) for key in self.descriptions}
            except (ValueError, OSError, KeyError) as exc:
                QMessageBox.warning(self, '下游输出映射', str(exc))
                return
        if side:
            if mode != 'edit':
                return
            if not self.tls_mode:
                try:
                    _, _, self.protocol_catalog = load_output_protocol(self.config.output_protocol_path)
                except (OSError, ValueError):
                    self.protocol_catalog = {}
        if live_edit:
            self.descriptions = self.live_sources.descriptions
        if catalog is None:
            catalog = self.edit_catalog()
        if side and not catalog:
            if self.tls_mode:
                self.report.emit('尚未收到下游动作目录，请先连接外设运动通道')
            return
        rows = self.config.outputs if side else self.config.mappings
        lst = self.lists[side]
        idx = lst.indexOfTopLevelItem(lst.currentItem())
        if mode != "add" and idx < 0:
            return
        if mode == "delete":
            rows.pop(idx)
            lst.clearSelection()
            self.refresh()
            return
        if mode == "add":
            used = {r.signal for r in rows}
            color = ("#167d8d", "#d65c5c", "#d19a24", "#687580", "#4776b4", "#9b6ab0")[
                len(rows) % 6
            ]
            n = len(rows) + 1
            while f"new_signal_{n}" in used:
                n += 1
            signal = f"new_signal_{n}"
            rows.append(ActionMapping(signal, "left", signal, input_value=signal, color=color))
            self.refresh()
            item = lst.topLevelItem(len(rows) - 1)
            lst.setCurrentItem(item)
            lst.editItem(item, 1)
            return
        if self.tls_mode and not side:
            row = rows[idx]
            args = (self, 'TLS Protobuf', ('分类标签', 'Class label')[self.en])
            names = self.selected_upstream_stream and self.selected_upstream_stream.action_names
            label, ok = (QInputDialog.getItem(*args, names, names.index(row.input_value) if row.input_value in names else 0, False)
                         if names else QInputDialog.getText(*args, text=row.input_value or row.signal))
            if ok and label.strip():
                row.input_value = label.strip()
                self.refresh()
            return
        dlg = MappingDialog(self, rows[idx], side, catalog, self.en)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            rows[idx] = dlg.item
            if dlg.rate:
                self.config.input_rate_hz = self.config.output_rate_hz = dlg.rate
            self.refresh()
            if live_edit:
                self.report.emit('输出映射已更新，下次启动发布时生效')

    def preview_action(self, action, row=None):
        if action in ('gripper_align:down','gripper_align:horizontal'):
            return '法兰中心固定 · ' + ('末端朝下' if action.endswith(':down') else '保持 yaw 调平')
        definition = self.descriptions.get(action, {})
        text = definition.get('preview') or action
        if row and action and self.config.policy_config.get('profile') == 'gamepad_glove':
            text = {'left': ('左手', 'Left'), 'right': ('右手', 'Right')}[row.hand][self.en] + ' · ' + text
        parameter = definition.get('parameter')
        if parameter:
            value = ('□' if row is None else f'输入[{row.value_input}]' if row.value_input else f'{row.value:g}')
            if row and row.value_input and self.live_sources:
                stamp, values = self.live_sources.parameter_sample
                if monotonic()-stamp <= self.config.stale_after_s and row.value_input in values:
                    value += f' ({values[row.value_input]:g})'
            text += f' · {parameter} = {value}'
        elif row and (row.value_input or row.value != 1.):
            text += ' · ' + (f'输入[{row.value_input}]' if row.value_input else f'{row.value:g}')
        return text

    def downstream_connected(self):
        return bool(self.tls_mode and self.worker and self.live_sources and self.live_sources.fields)

    def arm_catalog_connected(self):
        return self.downstream_connected() and self.live_sources.catalog_editor == 'arm-actions-v1'

    def arm_catalog_client(self):
        from ..actions.remote import RemoteCatalog
        if not self.worker:
            from .paired_arm import SetupCatalog
            from .tls_settings import options_for
            options = self.tls_options[0] if self.tls_options else options_for(self.config.tls)
            if not all(getattr(options, k, None) for k in ('arm_key','arm_cert','arm_ca')):
                self.report.emit('缺少下游 mTLS 配置，请在「TLS 证书」面板中配置外设连接')
                return None
            elif not self.tls_options:
                options.arm_password = ''
            return SetupCatalog(options)
        sources = self.live_sources
        if not self.arm_catalog_connected():
            raise ValueError('请先连接下游机械臂运动通道')
        worker = self.worker
        def send_edit(raw):
            if self.worker is not worker or self.live_sources is not sources:
                raise ValueError('运动会话已更换，请重新打开动作库')
            if len(raw.encode()) > 12000:
                raise ValueError('动作修改超出控制帧容量')
            sources.catalog_edit = (monotonic() + 1., raw)
        return RemoteCatalog(send_edit, sources.catalog_replies)

    def show_library(self):
        if not self.downstream_connected():
            self.report.emit('下游外设未连接，请在「TLS 证书」面板确认配置并连接后再打开动作库')
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(('下游动作目录', 'Downstream actions')[self.en])
        layout = QVBoxLayout(dlg)
        fields = QListWidget()
        fields.addItems([self.catalog_label(k, action) for k,(action, _) in self.edit_catalog().items()])
        layout.addWidget(fields)
        if self.arm_catalog_connected():
            manage = QPushButton(('编辑动作库', 'Edit library')[self.en])
            layout.addWidget(manage)
            manage.clicked.connect(dlg.accept)
        edit = dlg.exec() == QDialog.DialogCode.Accepted
        dlg.deleteLater()
        if edit and self.arm_catalog_connected():
            self.edit_library()

    def edit_library(self):
        from ..keyboard.qt_arm import Library
        dlg = Library(self,source=self)
        dlg.set_language('en' if self.en else 'zh')
        try:
            client = self.arm_catalog_client()
            if client is None:
                return
            dlg.fetch(client)
            dlg.exec()
        except (OSError, ValueError, KeyError) as exc:
            self.report.emit(f'读取下游动作库失败：{exc}')
        finally:
            dlg.deleteLater()

    def current_state(self):
        if self.live_sources is None:
            raise ValueError('请先连接下游机械臂并启动桥接，或在已连接的键盘控制端获取当前状态')
        return self.live_sources.current_state()

    def choose_protocol(self):
        if self.worker:
            return
        path = QFileDialog.getOpenFileName(
            self,
            "输出协议",
            str(resolve_output_protocol_path(self.config.output_protocol_path).parent),
            "JSON (*.json)",
        )[0]
        if path:
            try:
                stream_name, stream_type, catalog = load_output_protocol(path)
            except (OSError, TypeError, ValueError) as exc:
                QMessageBox.warning(self, "输出协议", str(exc))
                return
            self.config.output_protocol_path = path
            if stream_name == 'BCI Arm Control' and not self.tls_mode:
                self.config.task = 'arm_reach'
                self.config.output_stream_name, self.config.output_stream_type = stream_name, stream_type
                for row in self.config.outputs:
                    if row.action not in {action for action, _ in catalog.values()}:
                        row.enabled = False
            self.protocol_catalog = catalog
            for row in self.config.outputs:
                if row.signal in catalog:
                    row.action, row.value = catalog[row.signal]
            self.refresh()

    def apply_config(self, config, *, label=""):
        config.validate()
        new_tls_mode = config.task == "arm_five"
        if new_tls_mode and self.live_sources is not None and self.live_sources.fields:
            catalog = {name: (name, 1.) for name in self.live_sources.fields}
            descriptions = self.live_sources.descriptions
        else:
            catalog, descriptions = configured_output_catalog(config)
        if new_tls_mode != self.tls_mode:
            if hasattr(self.live_sources, 'close'):
                self.live_sources.close()
                self.live_sources = self.listener = None
            if new_tls_mode:
                self.input_monitor.close()
                self.monitor.close()
            else:
                self.input_monitor.start()
                self.monitor.start()
            self.tls_mode = new_tls_mode
            self.tls_options = None
            self.selected_upstream_stream = None
            self.last_sent = {}
            self.connection_status = ("stopped", "")
        self.config, self.protocol_catalog = config, catalog
        self.tls_options = None
        self.descriptions = descriptions
        self.latest = {}
        for hist in self.history:
            hist.clear()
        self.clear_keys()
        self.mixer = KeyboardProbabilityMixer(
            float(config.smoother_config.get("keyboard_transition_s", 0.20))
        )
        self.refresh()
        if label:
            self.log.appendPlainText(("已导入配置：", "Imported config: ")[self.en] + label)

    def load(self, path=None):
        if self.worker:
            return
        if not path:
            path = QFileDialog.getOpenFileName(
                self,
                ("导入配置", "Import configuration")[self.en],
                '',
                "JSON (*.json)",
            )[0]
        if path:
            try:
                config = BridgeConfig.load(path)
                self.apply_config(config, label=str(path))
            except (OSError, ValueError, TypeError, KeyError) as exc:
                QMessageBox.warning(self, ("配置", "Configuration")[self.en], str(exc))

    def save(self):
        path = QFileDialog.getSaveFileName(self, ("保存配置", "Save configuration")[self.en], filter="JSON (*.json)")[0]
        if path:
            try:
                self.config.save(path)
                QMessageBox.information(self, 'sm_bridge', path)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "配置", str(exc))

    def clear_keys(self):
        with self.lock:
            self.pressed.clear()

    def change_key(self, key, down):
        with self.lock:
            if down and self.lists[0].hasFocus():
                self.pressed.add(key)
            else:
                self.pressed.discard(key)

    def eventFilter(self, obj, event):
        if obj is getattr(self,'parameter_panel',None) and event.type() == QEvent.Type.Resize:
            self.reflow_parameters()
        if self.lists and obj == self.lists[0]:
            if event.type() == QEvent.Type.FocusOut:
                self.clear_keys()
            if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                key = key_name(event)
                if any(
                    m.input_mode == "keyboard" and m.keyboard_key.lower() == key.lower()
                    for m in self.config.mappings
                ):
                    if not event.isAutoRepeat():
                        self.change_key(key, event.type() == QEvent.Type.KeyPress)
                    return True
        return super().eventFilter(obj, event)

    def keys(self):
        with self.lock:
            return set(self.pressed)

    def receive(self, values):
        self.latest = values

    def redraw(self):
        sources = self.live_sources
        if self.listener and self.listener.done():
            future, self.listener = self.listener, None
            error = None if future.cancelled() else future.exception()
            self.log.appendPlainText('监听结束' + (f'：{error}' if error else ''))
            self.selected_upstream_stream = None
            self.latest = {}
            self.refresh()
        if self.tls_mode and sources and hasattr(sources,'preview') and not self.worker:
            stream, stamp, values = sources.preview
            self.latest = values if stream == self.selected_upstream_stream and monotonic()-stamp <= self.config.stale_after_s else {}
        if self.tls_mode:
            sample = sources.parameter_sample if sources else (0., {})
            stream = self.selected_upstream_stream
            axes = set(self.config.policy_config.get('regression_fields', ()))
            if stream and stream.is_value:
                axes.update(k for k,v in zip(stream.action_names, stream.is_value) if v and k not in self.config.policy_config.get('classification_fields', ()))
            filtered_colors = {('filtered', m.signal): m.color or '#167d8d' for m in self.config.mappings
                               if (m.input_value or m.signal) in axes}
            filtered = {key: sample[1][key[1]] for key in filtered_colors if key[1] in sample[1]
                        } if monotonic()-sample[0] <= self.config.stale_after_s else {}
        if sources:
            for i,row in enumerate(self.config.outputs):
                if row.value_input and self.descriptions.get(row.action, {}).get('parameter'):
                    item = self.lists[1].topLevelItem(i)
                    if item:
                        item.setText(3, self.preview_action(row.action, row))
                        item.setToolTip(3, item.text(3))
        if sources is not None:
            catalog = {name: (name, 1.) for name in sources.fields}
            if catalog and (self.protocol_catalog != catalog or self.descriptions != sources.descriptions):
                self.descriptions = sources.descriptions
                self.protocol_catalog = catalog
                self.refresh()
            streams = sources.streams()
            if len(streams) == 1 and self.selected_upstream_stream is None:
                self.apply_upstream_stream(streams[0])
        self.mixer.transition_s = max(
            0.001, self.config.smoother_config.get("keyboard_transition_s", 0.2)
        )
        preview = (
            self.latest
            if self.worker or self.tls_mode
            else self.mixer.update(
                self.config.mappings,
                self.input_monitor.snapshot(stale_after_s=self.config.stale_after_s),
                self.keys(),
                monotonic(),
            )
        )
        signed = self.tls_mode and bool(axes)
        vector_colors = dict(zip(('dx','dy','dz','dtheta','dpsi','dphi'),
                                 ('#167d8d','#c74748','#946b12','#4776b4','#9159aa','#368647'), strict=True))
        self.draw_grids(signed)
        for side,(plot, hist, values, rows) in enumerate(zip(
            self.plots,
            self.history,
            [preview, self.last_sent if self.tls_mode else self.monitor.snapshot(stale_after_s=0.5)],
            [self.config.mappings, self.config.outputs],
            strict=True,
        )):
            hist.append(values | filtered if signed and side == 1 else values)
            colors = {row.signal:row.color or '#167d8d' for row in rows}
            if signed and side == 1:
                colors.update({k:c for k,c in vector_colors.items() if k in self.last_sent or any(k in frame for frame in hist)})
                colors.update(filtered_colors)
            baseline, scale = (41,33) if signed else (74,66)
            for key,color in colors.items():
                pts = []
                step = (plot.width() - 36) / (hist.maxlen - 1)
                if isinstance(key, tuple):
                    # Missing or stale samples are gaps, not measured zeroes.
                    for j, frame in enumerate(hist, hist.maxlen-len(hist)):
                        if key in frame:
                            pts.extend((28 + j*step, baseline - max(-1, min(1, frame[key])) * scale))
                        else:
                            if len(pts) > 2:
                                plot.create_line(*pts, fill=color, width=1, dash=True)
                            pts.clear()
                    if len(pts) > 2:
                        plot.create_line(*pts, fill=color, width=1, dash=True)
                    continue
                if len(hist) < hist.maxlen:
                    pts.extend((28, baseline, 28 + (hist.maxlen-len(hist)-1)*step, baseline))
                for j, v in enumerate(hist, hist.maxlen-len(hist)):
                    pts.extend((28 + j*step, baseline - min(1, max(-1 if signed else 0, v.get(key, 0))) * scale))
                if len(pts) > 2:
                    plot.create_line(
                        *pts,
                        fill=color,
                        width=2,
                    )

    def render_connection(self):
        state, detail = self.connection_status
        label = {
            'listening': ('上游监听', 'Upstream listener'),
            'publish_blocked': ('发布已阻断', 'Publishing blocked'),
            "stopped": ("发布已停止", "Publishing stopped") if self.tls_mode else ("桥接未启动", "Bridge not started"),
            "waiting": ("等待输入流", "Waiting for input stream"),
            "connected": ("输入流已接入", "Input stream connected"),
            "disconnected": ("输入流已断开", "Input stream disconnected"),
            "runtime_error": ("桥接异常退出", "Bridge failed"),
            "action_fault": ("动作失败 · 桥接在线", "Action failed · Bridge online"),
            "downstream_error": ("下游配对失败", "Downstream pairing failed"),
        }[state][self.en]
        marker, color = ("●", "#24784a") if state == "connected" else ("○", "#687580")
        full = f"{marker}  {label}" + (f" · {detail}" if detail else "")
        self.status.setToolTip(full)
        self.status.setText(f"{marker}  {label}" if state in {'runtime_error','publish_blocked','downstream_error','action_fault','disconnected'} else full)
        self.status.setStyleSheet(f"color:{color};font-size:11pt;font-weight:bold;")

    def reinitialize_action(self):
        sources = self.live_sources
        if sources is None or self.connection_status[0] != 'action_fault':
            return
        answer = QMessageBox.question(self, self.reinitialize.text(),
            ('确认机械臂已停稳、夹爪已清空？输入回到中立后，将执行动作库中的初始高度动作。',
             'Arm stopped and gripper empty? Neutral input will start the initial height action.')[self.en],
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes and self.live_sources is sources:
            sources.reinitialize.set()
            self.reinitialize.hide()

    def show_connection(self, state, detail):
        self.reinitialize.setVisible(state == 'action_fault')
        self.connection_status = state, detail
        self.render_connection()
        stamp = datetime.now().astimezone().isoformat(timespec='milliseconds')
        self.log.appendPlainText(f'[{stamp}] {self.status.toolTip()}')
        path = Path.home()/'.bci-control'/'logs'/'smbridge-sessions.jsonl'
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(dict(time=stamp, state=state, detail=detail), ensure_ascii=False)+'\n')
        except OSError as exc:
            self.log.appendPlainText(f'无法写入诊断日志：{exc}')

    def split_session(self):
        from .tls_runtime import SplitSession
        if self.live_sources is None:
            self.live_sources = SplitSession()
        return self.live_sources

    def toggle_listener(self):
        if self.listener:
            if self.worker or self.listener is self._locked_listener: return
            self.listener.cancel()
            return
        if not self.tls_options:
            self.open_certificates(input_only=True)
            if not self.tls_options: return
        options, password = self.tls_options
        if getattr(options, 'keyboard_relay', False):
            QMessageBox.information(self, '键盘转发', '键盘转发使用专用会话，请直接启动发布。')
            return
        sources = self.split_session()
        self.listener = sources.submit(sources.listen(options, password,
            lambda phase: self.connection.emit('listening', phase)))
        self.refresh()

    def resolve_profile_inputs(self, cfg, stream):
        rows = {m.input_value or m.signal: m for m in cfg.mappings
                if m.input_mode != 'disabled' and (m.input_value or m.signal) in stream.action_names}
        try:
            validate_profile(cfg, [m.signal for m in rows.values()])
            return True
        except InputMismatch as exc:
            fields = exc.fields
        dlg = QDialog(self)
        dlg.setWindowTitle(('匹配预设输入', 'Match preset inputs')[self.en])
        layout = QVBoxLayout(dlg)
        grid = QGridLayout()
        layout.addLayout(grid)
        grid.addWidget(QLabel(('预设字段', 'Preset field')[self.en]), 0, 0)
        grid.addWidget(QLabel(('实际输入字段', 'Actual input field')[self.en]), 0, 1)
        boxes = {}
        for i, field in enumerate(fields, 1):
            box = RoundedComboBox()
            box.addItem(('未选择', 'Unassigned')[self.en], None)
            for key in rows:
                box.addItem(key, key)
            default = next((k for k, m in rows.items() if m.signal == field), field)
            box.setCurrentIndex(max(0, box.findData(default)))
            boxes[field] = box
            grid.addWidget(QLabel(field), i, 0)
            grid.addWidget(box, i, 1)
        hint = QLabel()
        layout.addWidget(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        def selection():
            return {field: box.currentData() for field, box in boxes.items() if box.currentData()}
        def check():
            chosen = selection()
            try:
                if len(set(chosen.values())) != len(chosen):
                    raise ValueError(('同一实际字段只能选择一次', 'Select each actual field at most once')[self.en])
                validate_profile(cfg, list(chosen))
                message = ''
            except ValueError as exc:
                message = str(exc)
            hint.setText(message)
            buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not message)
        for box in boxes.values():
            box.currentIndexChanged.connect(check)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        check()
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        cfg.mappings = []
        for field, key in selection().items():
            row = copy.deepcopy(rows[key])
            row.signal, row.input_value = field, key
            cfg.mappings.append(row)
        return True

    def start_stop(self):
        if self.worker:
            self.stop_reason = self.MANUAL_STOP
            self.stop.set()
            self.select_source.setEnabled(False)
            self.start.setText(("正在中断", "Interrupting")[self.en])
            self.start.setEnabled(False)
            if not self.tls_mode:
                self.header_start.setEnabled(False)
            self.clear_keys()
            return
        cfg = copy.deepcopy(self.config)
        try:
            if self.selected_upstream_stream and not self.selected_upstream_stream.is_value:
                if not self.resolve_profile_inputs(cfg, self.selected_upstream_stream):
                    return
        except ValueError as exc:
            QMessageBox.warning(self,'预设配置',str(exc))
            return
        if self.tls_mode and not (self.tls_options and self.tls_options[0].arm_key):
            self.open_certificates()
            if not (self.tls_options and self.tls_options[0].arm_key): return
        sources = self.split_session() if self.tls_mode else None
        if sources and self.selected_upstream_stream:
            sources.select(self.selected_upstream_stream, cfg.mappings)
        self.stop = threading.Event()
        self.stop_reason = ''
        self.show_connection('waiting', '启动发布' if self.tls_mode else '启动桥接')
        self.clear_keys()
        self.latest = {}
        for hist in self.history:
            hist.clear()

        def work():
            previous = ''
            def publish_state(state):
                nonlocal previous
                if state != previous:
                    previous = state
                    self.state_changed.emit(state)
            try:
                if self.tls_mode:
                    import asyncio
                    from .tls_runtime import bridge
                    options,password=self.tls_options
                    sources.submit(bridge(options,password,config=cfg,stop=self.stop,report=self.samples.emit,sent=self.sent.emit,status=self.connection.emit,sources=sources,state_callback=publish_state)).result()
                else: run(
                    cfg,
                    status_callback=self.connection.emit,
                    keyboard_provider=self.keys,
                    input_callback=self.samples.emit,
                    state_callback=publish_state,
                    stop_event=self.stop,
                )
            except Exception as exc:
                from .paired_arm import PairingError
                detail = ' · '.join(filter(None, [type(exc).__name__, str(exc), *getattr(exc, '__notes__', ()), self.stop_reason]))
                state = 'downstream_error' if isinstance(exc, PairingError) else 'publish_blocked' if self.tls_mode and isinstance(exc, ValueError) else 'runtime_error'
                self.connection.emit(state, detail)
            else:
                self.connection.emit("stopped", self.stop_reason or '桥接任务正常返回')
            finally:
                self.done.emit()

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()
        self.refresh()

    def finished(self):
        self.graph.set_current_state('')
        if self.tls_mode:
            if self.stop_reason == self.MANUAL_STOP:
                self._locked_listener = None
            self.last_sent = {}
            self.latest = {}
        self.worker = None
        self.start.setEnabled(True)
        if not self.tls_mode:
            self.header_start.setEnabled(True)
        self.refresh()
        if getattr(self, "closing", False):
            self.close()

    def closeEvent(self, event):
        self.remember_profile()
        if self.worker:
            self.closing = True
            self.stop_reason = '操作员关闭窗口'
            self.stop.set()
            self.clear_keys()
            event.ignore()
        else:
            self.timer.stop()
            if hasattr(self.live_sources,'close'):
                self.live_sources.close()
            self.input_monitor.close()
            self.monitor.close()
            event.accept()


def show(config, lang):
    app = application()
    window = BridgeGUI(config, lang=lang)
    window.show()
    return app.exec()
