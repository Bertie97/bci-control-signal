"""Native editors for a bridge mapping. Only Apply commits the draft."""

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QColorDialog,
    QDialog,
    QAbstractSpinBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from bci_control_signal.qt_ui import RoundedComboBox, key_name
from .sources import discover_lsl_streams
from .bridge import match_command, state_inputs


class Capture(QLineEdit):
    def keyPressEvent(self, event):
        key = key_name(event) or QKeySequence(event.key()).toString()
        if key:
            self.setText(key.upper() if len(key) == 1 else key)
        event.accept()


class OutputValue(QDoubleSpinBox):
    def textFromValue(self, value):
        return self.locale().toString(value, 'g', 12)


class MappingDialog(QDialog):
    def __init__(self, parent, item, side, catalog, en=False):
        super().__init__(parent)
        self.item = deepcopy(item)
        self.side, self.en = side, en
        self.rate = None
        self.setWindowTitle(
            self.tr2("配置", "Configuration") if side else self.tr2("输入来源", "Input source")
        )
        body = QVBoxLayout(self)
        body.setContentsMargins(18,16,18,16)
        body.setSpacing(12)
        self.setStyleSheet('''QDialog {background:#edf1f4;} QTabWidget::tab-bar {alignment:center;}
            QTabWidget::pane {background:white;border:1px solid #d5dde4;border-radius:8px;top:0;}
            QTabBar::tab {width:80px;height:40px;background:#e2e9ec;margin:0 5px 12px;border-radius:6px;}
            QTabBar::tab:selected {background:#167d8d;}
            QLineEdit,QDoubleSpinBox,QComboBox {background:white;color:#17212b;border:1px solid #d5dde4;border-radius:5px;padding:4px;}
            QComboBox::drop-down {border:0;width:23px;}
            QPushButton#textCommand {color:#167d8d;background:transparent;border:0;padding:4px;}
            QPushButton#textCommand:hover {background:#e2e9ec;}
        ''')
        self.color = item.color
        if not side:
            self.resize(606, 404)
            self.tabs = QTabWidget()
            self.tabs.setIconSize(QSize(34, 24))
            body.addWidget(self.tabs)
            panels = []
            for icon, label in [("lsl", "LSL"), ("keyboard", self.tr2("键盘", "Keyboard"))]:
                page = QWidget()
                asset = Path(__file__).with_name("assets") / f"{icon}-dark.png"
                idx = self.tabs.addTab(page, QIcon(str(asset)), '')
                self.tabs.setTabToolTip(idx, label)
                self.tabs.tabBar().setAccessibleTabName(idx,label)
                form=QFormLayout(page)
                form.setContentsMargins(16,16,16,16)
                form.setVerticalSpacing(8)
                panels.append(form)
            lsl, keys = panels
            self.stream = RoundedComboBox()
            self.by = RoundedComboBox()
            self.by.addItems(["name", "type", "source_id"])
            self.by.setCurrentText(item.stream_property)
            lsl.addRow(self.tr2("选择当前 LSL 信号", "Select current LSL stream"), self.stream)
            lsl.addRow(self.tr2("LSL 解析依据", "LSL resolve property"), self.by)
            refresh = QPushButton(self.tr2("刷新 LSL 信号", "Refresh LSL streams"))
            refresh.setObjectName('textCommand')
            refresh_row=QHBoxLayout()
            refresh_row.addStretch()
            refresh_row.addWidget(refresh)
            lsl.addRow("", refresh_row)
            refresh.clicked.connect(self.refresh_streams)
            self.field = QLineEdit(item.input_field or "class")
            self.value = QLineEdit(item.input_value)
            lsl.addRow(self.tr2("识别关键字段名", "Field name"), self.field)
            lsl.addRow(self.tr2("识别关键字段值", "Field value"), self.value)
            self.key = Capture(item.keyboard_key)
            self.key.setReadOnly(True)
            self.key.setAlignment(Qt.AlignmentFlag.AlignCenter)
            keys.addRow(
                QLabel(self.tr2("点击后按下要绑定的按键", "Click and press the key to bind"))
            )
            keys.addRow(self.key)
            def select(i):
                for j, icon in enumerate(('lsl','keyboard')):
                    asset=Path(__file__).with_name('assets')/f'{icon}-{"white" if i==j else "dark"}.png'
                    self.tabs.setTabIcon(j,QIcon(str(asset)))
                if i:
                    self.key.setFocus()
            self.tabs.currentChanged.connect(select)
            mode = (
                item.input_mode_before_disabled
                if item.input_mode == "disabled"
                else item.input_mode
            )
            self.tabs.setCurrentIndex(int(mode == "keyboard"))
            select(self.tabs.currentIndex())
            self.refresh_streams()
        else:
            form = QFormLayout()
            body.addLayout(form)
            self.hand = RoundedComboBox()
            self.hand.addItem(self.tr2('右手', 'Right'), 'right')
            self.hand.addItem(self.tr2('左手', 'Left'), 'left')
            self.hand.setCurrentIndex(self.hand.findData(item.hand))
            if parent.config.task.startswith('arm') or parent.config.task == 'pneumatic_glove':
                form.addRow(self.tr2('手别', 'Hand'), self.hand)
            self.action = RoundedComboBox()
            self.action.addItem(self.tr2('不输出', 'Unassigned'), '')
            for label, (action, _) in catalog.items():
                if self.action.findData(action) < 0:
                    detail = parent.descriptions.get(action, {}) if parent.tls_mode else {}
                    self.action.addItem(parent.catalog_label(label, action), action)
                    if detail.get('vector_size'):
                        # This entry requires a vector, not a scalar classification mapping.
                        self.action.model().item(self.action.count()-1).setEnabled(False)
                    if detail.get('preview'):
                        self.action.setItemData(self.action.count()-1, detail['preview'], Qt.ItemDataRole.ToolTipRole)
            self.action.setCurrentIndex(self.action.findData(item.action))
            self.value = OutputValue()
            self.value.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            self.value.setDecimals(8)
            self.value.setRange(-1e12, 1e12)
            def set_range():
                probability = parent.tls_mode and not parent.descriptions.get(self.action.currentData(), {}).get('parameter')
                self.value.setRange(0., 1.) if probability else self.value.setRange(-1e12, 1e12)
            set_range()
            self.action.currentIndexChanged.connect(set_range)
            self.value.setValue(item.value)
            form.addRow(self.tr2("协议动作", "Protocol action"), self.action)
            self.value_mode = RoundedComboBox()
            self.value_mode.addItems([self.tr2('固定值', 'Fixed value'), self.tr2('跟随输入流', 'Follow input')])
            form.addRow(self.tr2('数值来源', 'Value source'), self.value_mode)
            form.addRow(self.tr2("输出值", "Output value"), self.value)
            self.input_action = RoundedComboBox()
            inputs = [m.signal for m in parent.config.mappings if m.input_mode != 'disabled']
            self.input_action.addItems(inputs)
            def select_input():
                source = (match_command(self.action.currentData() or '', inputs) or
                          match_command(state_inputs(parent.config).get(item.signal, item.signal), inputs))
                self.input_action.setCurrentIndex(self.input_action.findText(source))
            select_input()
            if item.value_input:
                self.input_action.setCurrentIndex(self.input_action.findText(item.value_input))
            self.action.currentIndexChanged.connect(select_input)
            form.addRow(self.tr2('输入动作', 'Input action'), self.input_action)
            self.value_mode.setCurrentIndex(int(bool(item.value_input)))
            def update_mode():
                follow = bool(self.value_mode.currentIndex())
                self.input_action.setEnabled(follow)
                self.value.setEnabled(not follow)
            self.value_mode.currentIndexChanged.connect(update_mode)
            update_mode()
        row = QHBoxLayout()
        body.addLayout(row)
        row.addWidget(QLabel(self.tr2("曲线颜色", "Curve color")))
        row.addStretch()
        self.swatch = QPushButton()
        self.swatch.setFixedSize(20, 20)
        self.swatch.setToolTip(self.tr2("曲线颜色", "Curve color"))
        row.addWidget(self.swatch)
        self.paint_color()
        self.swatch.clicked.connect(self.choose_color)
        buttons=QHBoxLayout()
        buttons.addStretch()
        body.addLayout(buttons)
        for title,fn in [(self.tr2('取消','Cancel'), self.reject),(self.tr2('应用','Apply'),self.accept)]:
            b=QPushButton(title)
            b.setObjectName('textCommand')
            b.clicked.connect(fn)
            buttons.addWidget(b)

    def tr2(self, zh, en):
        return en if self.en else zh

    def paint_color(self):
        self.swatch.setStyleSheet(f"background:{self.color or '#167d8d'};border:0;border-radius:10px;padding:0;")

    def choose_color(self):
        c = QColorDialog.getColor(QColor(self.color or "#167d8d"), self)
        if c.isValid():
            self.color = c.name()
            self.paint_color()

    def refresh_streams(self):
        previous = self.stream.currentData()
        self.stream.clear()
        for stream in discover_lsl_streams():
            idx = self.stream.count()
            self.stream.addItem(
                f"{stream['name']} | {stream['type']} | {stream['source_id'] or '-'}", stream
            )
            self.stream.setItemData(
                idx, "\n".join(f"{k}: {v}" for k, v in stream.items()), Qt.ItemDataRole.ToolTipRole
            )
            if stream == previous or (
                previous is None
                and stream.get(self.item.stream_property) == self.item.stream_name
                and stream["type"] == self.item.stream_type
            ):
                self.stream.setCurrentIndex(idx)
        if not self.stream.count():
            self.stream.addItem(self.tr2("未发现 LSL 信号", "No LSL streams found"))

    def accept(self):
        obj = self.item
        obj.color = self.color
        if self.side:
            if self.action.currentData() is None:
                return
            obj.action = self.action.currentData()
            obj.hand = self.hand.currentData()
            if self.value_mode.currentIndex() and not self.input_action.currentText():
                return
            obj.value_input = self.input_action.currentText() if self.value_mode.currentIndex() else ''
            obj.automatic = False
            obj.value = self.value.value()
        else:
            mode = "keyboard" if self.tabs.currentIndex() else "lsl"
            obj.input_mode_before_disabled = mode
            if obj.input_mode != "disabled":
                obj.input_mode = mode
            if mode == "keyboard":
                obj.keyboard_key = self.key.text().strip()
            else:
                stream = self.stream.currentData()
                if stream:
                    obj.stream_property = self.by.currentText()
                    obj.stream_name = stream[obj.stream_property]
                    obj.stream_type = stream["type"]
                    rate = float(stream["nominal_srate"])
                    self.rate = rate if rate > 0 else None
                obj.input_field = self.field.text().strip() or "class"
                obj.input_value = self.value.text().strip()
        super().accept()
