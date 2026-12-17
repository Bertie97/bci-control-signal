from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton

from .arm_modes import CONTROL_MODE_NAMES


class ModeButton(QPushButton):
    changed = Signal()

    def __init__(self, index=0, english=False):
        super().__init__()
        self.index = index
        self.hidden_controls = False
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setText('⇄')
        self.setFixedSize(36, 32)
        self.setStyleSheet('padding:0;font-size:18px;')
        self.hold = QTimer(self)
        self.hold.setSingleShot(True)
        self.hold.setTimerType(Qt.TimerType.PreciseTimer)
        self.hold.setInterval(650)
        self.hold.timeout.connect(self._long_press)
        self.pressed.connect(self._press)
        self.released.connect(self.hold.stop)
        self.clicked.connect(self._click)
        self.heading = QLabel()
        self.heading.setWordWrap(True)
        self.heading.setStyleSheet('font-size:18px;font-weight:700;color:#104b53')
        self.set_language(english)

    def set_language(self, english):
        self.english = bool(english)
        self.heading.setText(self.title)
        self.setAccessibleName(('切换控制模式', 'Switch control mode')[self.english])
        self.setToolTip(('单击切换控制组；长按进入关节点动', 'Click to cycle; hold for joint jog')[self.english])

    def header_row(self):
        row = QHBoxLayout()
        row.addWidget(self.heading, 1)
        row.addWidget(self)
        return row

    @property
    def title(self):
        return ('隐藏关节点动', 'Hidden joint jog')[self.english] if self.hidden_controls else CONTROL_MODE_NAMES[self.index][self.english]

    def _press(self):
        self.long_pressed = False
        self.hold.start()

    def _long_press(self):
        if self.isDown():
            self.long_pressed = True
            self.hidden_controls = True
            self.set_language(self.english)
            self.changed.emit()

    def _click(self):
        if not self.long_pressed:
            if self.hidden_controls:
                self.hidden_controls = False
            else:
                self.index = (self.index + 1) % len(CONTROL_MODE_NAMES)
            self.set_language(self.english)
            self.changed.emit()
