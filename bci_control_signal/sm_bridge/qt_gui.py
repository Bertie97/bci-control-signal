"""Native Qt bridge console. The worker owns all LSL IO and policy state."""

import copy
import json
import math
import threading
from time import monotonic
from collections import deque
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPainterPathStroker, QPen, QPolygonF
from PySide6.QtWidgets import (
    QDialog,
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
    BridgeConfig,
    OutputSignal,
    KeyboardProbabilityMixer,
    default_config,
    lsl_source_groups,
    run,
)
from .monitor import LSLValueMonitor, StreamSpec
from .layout import layout_iteration
from .presets import PRESETS_DIR, list_presets, load_preset, resolve_preset
from .qt_mapping import MappingDialog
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
        self.layout_signature = None
        self.layout_timer = QTimer(self)
        self.layout_timer.setInterval(16)
        self.layout_timer.timeout.connect(self.advance_layout)

    def advance_layout(self):
        if self.drag or not self.isVisible():
            self.layout_timer.stop()
            return
        c = self.console.config
        positions = {name: (p.x(), p.y()) for name, p in self.centers.items()}
        drift = max(layout_iteration(positions, list(positions), self.spring_pairs,
                    {c.policy_config.get('safe_class', 'idle')}, self.width(), self.height()) for _ in range(3))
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
        names = list(dict.fromkeys(m.signal for m in c.mappings))
        safe = c.policy_config.get("safe_class", "idle")
        if not edges and safe in names:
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
            condition=f"P_{r['state']} {r['operator']} {r['threshold']:g} & R_{rule['time_window_s']:g}s >= {self.console.config.policy_config.get('required_ratio', 0.8):g}",
        )

    def paintEvent(self, event):
        c = self.console.config
        names = list(dict.fromkeys(m.signal for m in c.mappings))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#f5f7f8"))
        w = self.width()
        h = self.height()
        self.centers.clear()
        self.regions.clear()
        edges = self.edges()
        degree = dict.fromkeys(names, 0)
        for edge in edges:
            if edge['source'] in degree and edge['target'] in degree:
                degree[edge['source']] += 1
                degree[edge['target']] += 1
        ranked = sorted(names, key=lambda name: (-degree[name], name))
        radius = min(w, h) * 0.32
        for i, name in enumerate(ranked):
            pos = QPointF(w / 2, h / 2)
            if i:
                angle = math.tau * (i - 1) / (len(ranked) - 1)
                pos += QPointF(math.cos(angle), math.sin(angle)) * radius
            self.centers[name] = pos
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
            if len(names) > 1:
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
        for m in c.mappings:
            pos = self.centers[m.signal]
            p.setBrush(QColor(m.color or "#167d8d"))
            p.setPen(QPen(QColor("#17212b"), 1))
            p.drawEllipse(pos, 38, 22)
            p.setPen(QColor("white"))
            r = p.fontMetrics().boundingRect(m.signal)
            r.moveCenter(pos.toPoint())
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, m.signal)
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
        move = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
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
        edge = self.edge_at(e.position())
        if edge is None or self.console.worker:
            return
        self.edit_condition(edge)

    def edit_condition(self, edge):
        en = self.console.en
        dlg = QDialog(self)
        dlg.setWindowTitle(("转移条件", "Transition condition")[en])
        outer = QVBoxLayout(dlg)
        outer.addWidget(
            QLabel(("转移配置：", "Transition: ")[en] + edge["source"] + " → " + edge["target"])
        )
        grid = QGridLayout()
        outer.addLayout(grid)
        rule = edge.get("condition_config") or self.default_rule(edge["source"], edge["target"])
        window = QDoubleSpinBox()
        window.setDecimals(4)
        window.setRange(0.0001, 1000)
        window.setValue(rule["time_window_s"])
        grid.addWidget(QLabel(("时间窗口 (s)", "Time window (s)")[en]), 0, 0)
        grid.addWidget(window, 0, 1)
        for i, title in enumerate(
            [
                ("", ""),
                ("条件变量", "Variable"),
                ("状态", "State"),
                ("关系", "Operator"),
                ("阈值", "Threshold"),
            ]
        ):
            grid.addWidget(QLabel(title[en]), 1, i)
        rows = []

        def add(row):
            fields = []
            for i, (key, values) in enumerate(
                [
                    ("join", ["and", "or"]),
                    ("variable", ["P_source", "P_target", "P_X", "coverage"]),
                    ("state", list(dict.fromkeys(m.signal for m in self.console.config.mappings))),
                    ("operator", [">", "<", "=", "≈", "≥", "≤", "≠"]),
                ]
            ):
                box = RoundedComboBox()
                for value in values:
                    box.addItem(
                        {
                            "and": ("且", "AND")[en],
                            "or": ("或", "OR")[en],
                            "P_source": ("转移源状态概率P_source", "Source state probability P_source")[en],
                            "P_target": ("转移目标状态概率P_target", "Target state probability P_target")[en],
                            "P_X": ("状态X概率P_X", "State X probability P_X")[en],
                            "coverage": ("信号覆盖率", "Signal coverage")[en],
                        }.get(value, value),
                        value,
                    )
                box.setCurrentIndex(max(0, box.findData(row.get(key))))
                grid.addWidget(box, len(rows) + 2, i)
                fields.append(box)
            fields[0].setVisible(bool(rows))
            threshold = QDoubleSpinBox()
            threshold.setDecimals(5)
            threshold.setRange(-1e6, 1e6)
            threshold.setValue(row.get("threshold", 0.6))
            grid.addWidget(threshold, len(rows) + 2, 4)
            rows.append((*fields, threshold))

        for r in rule.get("conditions", []) or [dict(variable="P_target", state=edge["target"], operator="≥")]:
            add(r)
        button = QPushButton(("+ 添加条件", "+ Add condition")[en])
        outer.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        button.clicked.connect(
            lambda: add(dict(variable="P_target", state=edge["target"], operator="≥"))
        )
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(("确定", "Apply")[en])
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(("取消", "Cancel")[en])
        outer.addWidget(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        conditions = [
            dict(
                join=j.currentData(),
                variable=v.currentData(),
                state=s.currentData(),
                operator=o.currentData(),
                threshold=t.value(),
            )
            for j, v, s, o, t in rows
        ]
        edge["condition_config"] = {"time_window_s": window.value(), "conditions": conditions}
        parts = []
        for r in conditions:
            var = {"P_X": "P_" + r["state"], "coverage": "R"}.get(r["variable"], r["variable"])
            parts.append(
                ("" if not parts else " | " if r["join"] == "or" else " & ")
                + f"{var} {r['operator']} {r['threshold']:g}"
            )
        edge["condition"] = "".join(parts) + f" & R_{window.value():g}s >= 0.80"
        safe = self.console.config.policy_config.get("safe_class", "idle")
        if (
            len(conditions) == 1
            and conditions[0]["variable"] == "P_X"
            and safe in (edge["source"], edge["target"])
        ):
            r = conditions[0]
            entering = edge["source"] == safe
            if (
                r["state"] == (edge["target"] if entering else edge["source"])
                and r["operator"] in ("≥", "≤", ">=", "<=")
                and 0 <= r["threshold"] <= 1
            ):
                for key, value in [
                    ("enter_threshold" if entering else "exit_threshold", r["threshold"]),
                    ("window_s", window.value()),
                    ("required_ratio", 0.8),
                ]:
                    self.console.set_parameter("policy_config", key, value)
                self.console.rebuild_fields()
        self.update()


class SignalDelegate(QStyledItemDelegate):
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
        if index.column() != 1 or self.console.worker:
            return None
        if not self.side:
            return super().createEditor(parent, option, index)
        combo = RoundedComboBox(parent)
        combo.addItems([m.signal for m in self.console.config.mappings])
        combo.activated.connect(lambda _: self.commitData.emit(combo))
        combo.activated.connect(lambda _: self.closeEditor.emit(combo))
        return combo

    def setEditorData(self, editor, index):
        if self.side:
            editor.setCurrentText(index.data())
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        value = editor.currentText() if self.side else editor.text().strip()
        rows = self.console.config.outputs if self.side else self.console.config.mappings
        row = index.row()
        if not value or any(r.signal == value for i, r in enumerate(rows) if i != row):
            return
        obj = rows[row]
        obj.signal = value
        if self.side:
            obj.active = [value]
            if value in self.console.protocol_catalog:
                obj.action, obj.value = self.console.protocol_catalog[value]
        else:
            obj.name = value
            obj.input_value = obj.input_value or value
        model.setData(index, value)
        QTimer.singleShot(0, self.console.refresh)


class BridgeGUI(Window):
    report = Signal(str)
    connection = Signal(str, str)
    samples = Signal(dict)
    done = Signal()
    sent = Signal(dict)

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
        self.tls_mode=self.config.task=='arm_five'; self.tls_options=None; self.last_sent={}
        self.sent.connect(lambda values: setattr(self,'last_sent',values))
        try:
            _, _, self.protocol_catalog = load_output_protocol(self.config.output_protocol_path)
        except (ValueError, OSError, TypeError):
            self.protocol_catalog = {x.signal: (x.action, x.value) for x in self.config.outputs}
        self.en = lang == "en"
        self.worker = None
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
        self.certificates = QPushButton()
        self.header.addWidget(self.certificates)
        self.certificates.clicked.connect(self.open_certificates)
        self.lang = QPushButton()
        button_width = max(104, self.certificates.fontMetrics().horizontalAdvance('TLS certificates') + 26)
        for button in (self.lang, self.certificates):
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
        self.body.addLayout(row)
        self.lists = []
        self.plots = []
        self.editables = []
        self.selection_buttons = [[], []]
        rate_rows = []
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
                self.protocol = QPushButton()
                self.protocol.clicked.connect(self.choose_protocol)
                heading.addWidget(self.protocol)
                self.editables.append(self.protocol)
            self.bindings.append(
                (section.setText, [("输入", "Input"), ("输出", "Output")][i])
            )
            lst = QTreeWidget()
            lst.setFixedHeight(128)
            lst.setRootIsDecorated(False)
            lst.setColumnCount(3)
            lst.setItemDelegate(SignalDelegate(self, i, lst))
            lst.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            lst.itemChanged.connect(lambda item, column, s=i: self.toggle_row(s, item, column))
            col.addWidget(lst)
            self.lists.append(lst)
            if i == 0:
                lst.installEventFilter(self)
            buttons = QHBoxLayout()
            rate_rows.append(buttons)
            for zh, en, mode in [
                ("添加动作" if i else "添加信号", "Add action" if i else "Add signal", "add"),
                ("配置", "Configure", "edit"),
                (
                    "删除动作" if i else "删除信号",
                    "Delete action" if i else "Delete signal",
                    "delete",
                ),
            ]:
                self.editables.append(
                    self.button(buttons, zh, en, lambda _, s=i, m=mode: self.edit_row(s, m))
                )
                if mode != "add":
                    self.selection_buttons[i].append(self.editables[-1])
            lst.itemSelectionChanged.connect(lambda s=i: self.update_selection(s))
            lst.itemDoubleClicked.connect(
                lambda item, column, s=i: (
                    self.edit_row(s, "edit")
                    if column == 2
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
        lower = QHBoxLayout()
        self.body.addLayout(lower)
        options = group(lower, "")
        opt = QHBoxLayout()
        options.addLayout(opt)
        self.combos = []
        for name, choices in [("smoother_type", SMOOTH), ("policy_type", POLICY)]:
            label = QLabel()
            opt.addWidget(label)
            self.bindings.append(
                (
                    label.setText,
                    ("平滑方法", "Smoothing")
                    if choices is SMOOTH
                    else ("控制策略", "Control strategy"),
                )
            )
            box = RoundedComboBox()
            opt.addWidget(box)
            self.combos.append(box)
            self.editables.append(box)
            box.activated.connect(lambda _, n=name, b=box: self.choose(n, b.currentData()))
        self.parameter_grid = QGridLayout()
        parameter_row = QHBoxLayout()
        options.addLayout(parameter_row)
        parameter_title = QLabel()
        parameter_row.addWidget(parameter_title, 0, Qt.AlignmentFlag.AlignTop)
        self.bindings.append((parameter_title.setText, ("可控参数", "Parameters")))
        parameter_row.addLayout(self.parameter_grid, 1)
        self.fields = {}
        self.editables.append(
            self.button(parameter_row, "恢复默认值", "Restore defaults", self.restore_parameters)
        )
        parameter_row.setAlignment(self.editables[-1], Qt.AlignmentFlag.AlignTop)
        options.addStretch()
        for side, name in enumerate(("input_rate_hz", "output_rate_hz")):
            field = QDoubleSpinBox()
            field.setSuffix(" Hz")
            field.setRange(0.1, 1000)
            field.setValue(getattr(self.config, name))
            field.valueChanged.connect(lambda v, n=name: setattr(self.config, n, v))
            rate_rows[side].addWidget(field)
            self.editables.append(field)
            setattr(self, name, field)
        self.graph = Graph(self)
        graph_box = group(lower, "状态转移图")
        lower.setStretch(0, 1)
        lower.setStretch(1, 1)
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
        self.preset_button = QPushButton()
        self.preset_menu = QMenu(self)
        self.preset_button.setMenu(self.preset_menu)
        footer.addWidget(self.preset_button)
        self.bindings.append((self.preset_button.setText, ("预设配置", "Presets")))
        self.editables.append(self.preset_button)
        self.editables.append(
            self.button(footer, "导入配置", "Import", lambda _checked=False: self.load())
        )
        self.button(footer, "保存配置", "Save", self.save)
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
            for tree in self.lists:
                tree.setFixedHeight(112)
            self.graph.setMinimumHeight(196)
            self.log.setFixedHeight(48)
        outer = self.centralWidget().layout()
        from PySide6.QtWidgets import QScrollArea
        scroll = self.findChild(QScrollArea)
        height = outer.sizeHint().height() - scroll.sizeHint().height() + self.body.sizeHint().height() + 8
        self.resize(min(1200, screen.width()-16), min(max(940, height), screen.height()-40))

    def button(self, layout, zh, en, fn):
        b = QPushButton()
        layout.addWidget(b)
        b.clicked.connect(fn)
        self.bindings.append((b.setText, (zh, en)))
        return b

    def open_certificates(self):
        if self.tls_mode:
            from .qt_tls import configure
            options=configure(self,self.tls_options,self.en)
            if options: self.tls_options=options
            return
        from .qt_certificates import CertificateDialog
        dialog = CertificateDialog(self, self.en)
        dialog.exec()
        dialog.deleteLater()

    def toggle(self):
        self.en = not self.en
        self.refresh()

    def update_selection(self, side):
        enabled = not self.worker and bool(self.lists[side].selectedItems())
        for button in self.selection_buttons[side]:
            button.setEnabled(enabled)

    def refresh(self):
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
                elif labels[0]=='输出 LSL 实际活动': setter(('五路指令 · 已发送','Five-key commands sent')[self.en])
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
        self.rebuild_preset_menu()
        self.setWindowTitle(f"{self.heading.text()} · {self.version_label.text()}")
        self.lang.setText("中文" if self.en else "EN")
        self.certificates.setText(('TLS 证书', 'TLS certificates')[self.en])
        self.start.setText(
            (("终止桥接", "Stop bridge") if self.worker else ("启动桥接", "Start bridge"))[self.en]
        )
        self.start.setStyleSheet('background:%s;color:white;font-weight:bold;' % ('#b84a4a' if self.worker else '#126b79'))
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
                    (("动作", "Action") if side else ("信号", "Signal"))[self.en],
                    ("配置", "Configuration")[self.en],
                ]
            )
            for x in items:
                mode = getattr(x, "input_mode", "")
                if side:
                    detail = f"{self.config.output_stream_type} · {x.action} · {x.value:g}"
                elif self.tls_mode and mode!='disabled':
                    detail=f'TLS · decoder.classification · {x.input_value or x.signal}'
                elif mode == "lsl":
                    match = f"{x.stream_property}={x.stream_name}"
                    if (x.stream_property, x.stream_name) != ("type", x.stream_type):
                        match = f"type={x.stream_type} · {match}"
                    detail = f"LSL · {match} · {x.input_field}={x.input_value}"
                elif mode == "keyboard":
                    detail = ("键盘", "Keyboard")[self.en] + f" · {x.keyboard_key}"
                else:
                    detail = ("禁用", "Disabled")[self.en]
                item = QTreeWidgetItem(lst, ["", x.signal, detail])
                item.setToolTip(2, detail)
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
        if self.tls_mode:
            self.protocol.setEnabled(False)
            self.certificates.setEnabled(not self.worker)
        for side in range(2):
            self.update_selection(side)
        self.graph_box.setVisible(self.config.policy_type == "classification_state_machine")
        self.graph.update()
        self.rebuild_fields()
        if not self.worker:
            self.draw_grids()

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
        ] + [("policy_config", k) for k in policy.get(self.config.policy_type, ())]

    def set_parameter(self, section, key, value):
        getattr(self.config, section)[key] = value
        attr = "alpha" if key == "fixed_alpha" else key
        if hasattr(self.config, attr):
            setattr(self.config, attr, value)

    def rebuild_fields(self):
        while self.parameter_grid.count():
            widget = self.parameter_grid.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self.fields.clear()
        defaults = default_config()
        columns = 3 if self.config.policy_type == "classification_state_machine" else 5
        for i, (section, key) in enumerate(self.parameter_keys()):
            label = (
                ("键盘过渡 (s)", "Keyboard transition (s)")[self.en]
                if key == "keyboard_transition_s"
                else key
            )
            r, c = divmod(i, columns)
            self.parameter_grid.addWidget(QLabel(label), 2 * r, c)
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
                continue
            field = QDoubleSpinBox()
            field.setDecimals(3)
            field.setRange(0, 1000 if key.endswith("_s") else 1)
            field.setSingleStep(0.01)
            field.setValue(value)
            field.valueChanged.connect(lambda v, s=section, k=key: self.set_parameter(s, k, v))
            field.setEnabled(not self.worker)
            self.fields[section, key] = field
            self.parameter_grid.addWidget(field, 2 * r + 1, c)

    def restore_parameters(self):
        defaults = default_config()
        for section in ("smoother_config", "policy_config"):
            for key, value in getattr(defaults, section).items():
                if type(value) in (int, float):
                    self.set_parameter(section, key, value)
        self.config.input_rate_hz = defaults.input_rate_hz
        self.config.output_rate_hz = defaults.output_rate_hz
        self.refresh()

    def draw_grids(self):
        for plot in self.plots:
            plot.delete("all")
            for y, label in [(8, "1"), (41, "0.5"), (74, "0")]:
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

    def edit_row(self, side, mode):
        if self.worker:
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
            if side:
                signal = next(
                    (m.signal for m in self.config.mappings if m.signal not in used), None
                )
                if signal is None or not self.protocol_catalog:
                    return
                action, value = self.protocol_catalog.get(
                    signal, next(iter(self.protocol_catalog.values()))
                )
                rows.append(OutputSignal(signal, action, value, [signal], color=color))
            else:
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
            label, ok = QInputDialog.getText(self, 'TLS Protobuf', ('分类标签', 'Class label')[self.en], text=row.input_value or row.signal)
            if ok and label.strip():
                row.input_value = label.strip()
                self.refresh()
            return
        dlg = MappingDialog(self, rows[idx], side, self.protocol_catalog, self.en)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            rows[idx] = dlg.item
            if dlg.rate:
                self.config.input_rate_hz = self.config.output_rate_hz = dlg.rate
            self.refresh()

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
                _, _, catalog = load_output_protocol(path)
            except (OSError, TypeError, ValueError) as exc:
                QMessageBox.warning(self, "输出协议", str(exc))
                return
            self.config.output_protocol_path = path
            self.protocol_catalog = catalog
            for row in self.config.outputs:
                if row.signal in catalog:
                    row.action, row.value = catalog[row.signal]
            self.refresh()

    def rebuild_preset_menu(self):
        self.preset_menu.clear()
        for spec in list_presets():
            action = self.preset_menu.addAction(spec.label(en=self.en))
            action.triggered.connect(lambda _checked=False, k=spec.key: self.load_preset(k))
        self.preset_menu.addSeparator()
        import_action = self.preset_menu.addAction(
            ("从文件导入配置…", "Import config from file…")[self.en]
        )
        import_action.triggered.connect(lambda _checked=False: self.load())

    def apply_config(self, config, *, label=""):
        config.validate()
        new_tls_mode = config.task == "arm_five"
        if new_tls_mode:
            catalog = {k.lower(): (k, 1.0) for k in "WASDR"}
        else:
            try:
                _, _, catalog = load_output_protocol(config.output_protocol_path)
            except (ValueError, OSError, TypeError):
                catalog = {x.signal: (x.action, x.value) for x in config.outputs}
        if new_tls_mode != self.tls_mode:
            if new_tls_mode:
                self.input_monitor.close()
                self.monitor.close()
            else:
                self.input_monitor.start()
                self.monitor.start()
            self.tls_mode = new_tls_mode
            self.tls_options = None
            self.last_sent = {}
            self.connection_status = ("stopped", "")
        self.config, self.protocol_catalog = config, catalog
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

    def load_preset(self, name):
        if self.worker:
            return
        try:
            spec = resolve_preset(name)
            config = load_preset(spec.key)
            self.apply_config(config, label=spec.label(en=self.en))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self, ("配置", "Configuration")[self.en], str(exc))

    def load(self, path=None):
        if self.worker:
            return
        if not path:
            path = QFileDialog.getOpenFileName(
                self,
                ("导入配置", "Import configuration")[self.en],
                str(PRESETS_DIR),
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
        self.mixer.transition_s = max(
            0.001, self.config.smoother_config.get("keyboard_transition_s", 0.2)
        )
        preview = (
            self.latest
            if self.worker
            else self.mixer.update(
                self.config.mappings,
                self.input_monitor.snapshot(stale_after_s=self.config.stale_after_s),
                self.keys(),
                monotonic(),
            )
        )
        self.draw_grids()
        for plot, hist, values, rows in zip(
            self.plots,
            self.history,
            [preview, self.last_sent if self.tls_mode else self.monitor.snapshot(stale_after_s=0.5)],
            [self.config.mappings, self.config.outputs],
            strict=True,
        ):
            hist.append(values)
            for row in rows:
                key = row.signal
                pts = []
                step = (plot.width() - 36) / (hist.maxlen - 1)
                if len(hist) < hist.maxlen:
                    pts.extend((28, 74, 28 + (hist.maxlen-len(hist)-1)*step, 74))
                for j, v in enumerate(hist, hist.maxlen-len(hist)):
                    pts.extend((28 + j*step, 74 - min(1, max(0, v.get(key, 0))) * 66))
                if len(pts) > 2:
                    plot.create_line(
                        *pts,
                        fill=row.color or "#167d8d",
                        width=2,
                    )

    def render_connection(self):
        state, detail = self.connection_status
        label = {
            "stopped": ("桥接未启动", "Bridge not started"),
            "waiting": ("等待输入流", "Waiting for input stream"),
            "connected": ("输入流已接入", "Input stream connected"),
            "disconnected": ("输入流已断开", "Input stream disconnected"),
        }[state][self.en]
        marker, color = ("●", "#24784a") if state == "connected" else ("○", "#687580")
        self.status.setText(f"{marker}  {label}" + (f" · {detail}" if detail else ""))
        self.status.setStyleSheet(f"color:{color};font-size:11pt;font-weight:bold;")

    def show_connection(self, state, detail):
        self.connection_status = state, detail
        self.render_connection()
        self.log.appendPlainText(self.status.text())

    def start_stop(self):
        if self.worker:
            self.stop.set()
            self.start.setText(("正在终止", "Stopping")[self.en])
            self.start.setEnabled(False)
            self.clear_keys()
            return
        cfg = copy.deepcopy(self.config)
        if self.tls_mode and not self.tls_options:
            self.open_certificates()
            if not self.tls_options: return
        self.stop = threading.Event()
        self.connection_status = "waiting", ""
        self.clear_keys()
        self.latest = {}
        for hist in self.history:
            hist.clear()

        def work():
            try:
                if self.tls_mode:
                    import asyncio
                    from .tls_runtime import bridge
                    options,password=self.tls_options
                    asyncio.run(bridge(options,password,config=cfg,stop=self.stop,report=self.samples.emit,sent=self.sent.emit,status=self.connection.emit))
                else: run(
                    cfg,
                    status_callback=self.connection.emit,
                    keyboard_provider=self.keys,
                    input_callback=self.samples.emit,
                    stop_event=self.stop,
                )
            except Exception as exc:
                self.connection.emit("disconnected", str(exc))
            else:
                self.connection.emit("stopped", "")
            finally:
                self.done.emit()

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()
        self.refresh()

    def finished(self):
        if self.tls_mode: self.last_sent={}; self.tls_options=None
        self.worker = None
        self.start.setEnabled(True)
        self.refresh()
        if getattr(self, "closing", False):
            self.close()

    def closeEvent(self, event):
        if self.worker:
            self.closing = True
            self.stop.set()
            self.clear_keys()
            event.ignore()
        else:
            self.timer.stop()
            self.input_monitor.close()
            self.monitor.close()
            event.accept()


def show(config, lang):
    app = application()
    window = BridgeGUI(config, lang=lang)
    window.show()
    return app.exec()
