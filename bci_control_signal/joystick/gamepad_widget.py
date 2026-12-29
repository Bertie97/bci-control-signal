from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QTransform
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget

BUTTONS = {
    'dpad_up': (126,216,''), 'dpad_down': (126,258,''),
    'dpad_left': (104,237,''), 'dpad_right': (149,237,''),
    'a': (374,266,'A'), 'b': (403,237,'B'), 'x': (345,237,'X'), 'y': (374,208,'Y'),
    'l2': (129,151,'L2'), 'l1': (129,172,'L1'),
    'r2': (371,151,'R2'), 'r1': (371,172,'R1'),
    'menu_left': (171,200,'−'), 'menu_right': (329,200,'+'),
    'center': (250,270,'•'), 'home': (250,297,'⌂'),
}
GAMEPAD_FIELDS = ('idle', *BUTTONS, *(f'{side}_stick_{direction}' for side in ('left','right')
                                      for direction in ('up','down','left','right')), 'l3','r3','m1','m2')


class GamepadWidget(QWidget):
    virtual_input = Signal(object)
    sticks = (QPointF(188, 291), QPointF(312, 291))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(260, 180)
        self.image = QSvgRenderer(str(Path(__file__).with_name('gamepad_outline.svg')), self)
        self.stick = self.button = None
        self.offset = QPointF()
        self.hardware = {}
        self.grips = set()
        self.control_mode = 'ya'

    def set_control_mode(self, mode):
        self.control_mode = mode
        self.update()

    def transform(self):
        scale = min(self.width() / 420, self.height() / 312)
        return QTransform().translate(self.width()/2, self.height()/2).scale(scale, scale).translate(-250, -272)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.GlobalColor.white)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.setTransform(self.transform())
        self.image.render(p, QRectF(40, 155, 420, 270))
        font = p.font(); font.setPixelSize(11); font.setBold(True); p.setFont(font)
        for i, center in enumerate(self.sticks):
            prefix = ('left_stick_', 'right_stick_')[i]
            axis = lambda direction: self.hardware.get(prefix + direction, 0.)
            delta = self.offset if i == self.stick else QPointF(axis('right') - axis('left'), axis('down') - axis('up'))
            p.setPen(QPen(QColor('#285563'), 1.6))
            p.setBrush(QColor('#c9e7e6') if delta.isNull() else QColor('#51b6a6'))
            cap = center + delta * 17
            click_key = ('l3', 'r3')[i]
            pressed = self.hardware.get(click_key, 0.) > 0
            if pressed:
                p.setBrush(QColor('#00685f'))
            p.drawEllipse(cap, 14, 14)
            if pressed:
                p.setPen(Qt.GlobalColor.white)
                p.drawText(QRectF(cap.x()-14, cap.y()-14, 28, 28),
                           Qt.AlignmentFlag.AlignCenter, click_key.upper())
        for name, (bx, by, text) in BUTTONS.items():
            rect = self.button_rect(name)
            p.setPen(QPen(QColor('#285563'), 1))
            pressed = self.button == name or self.hardware.get(name, 0.) > 0
            p.setBrush(QColor('#51b6a6' if pressed else '#e5ecee'))
            if name in ('l1','l2','r1','r2'):
                p.drawRoundedRect(rect, 6, 6)
            elif pressed:
                p.drawEllipse(rect)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

        labels = ({
            'y': '上升', 'a': '下降',
            'x': '腕左', 'b': '腕右', 'l1': '夹爪8900', 'r1': '夹爪0',
            'l2': '夹开', 'r2': '夹合',
        } if self.control_mode == 'ya' else {
            'dpad_up': '上升', 'dpad_down': '下降', 'l1': '下降', 'r1': '上升',
            'l2': '腕左', 'r2': '腕右', 'y': '夹合', 'a': '夹开',
        })
        label_font = p.font(); label_font.setPixelSize(9); label_font.setBold(False); p.setFont(label_font)
        if self.control_mode == 'stick_z':
            labels = {key: labels[key] for key in ('l2', 'r2', 'y', 'a')}
        p.setPen(QColor('#285563'))
        for name, text in labels.items():
            rect = self.button_rect(name)
            top = rect.top() - 15 if name in ('l2', 'r2') else rect.bottom() + 3
            p.drawText(QRectF(rect.x() - 18, top, rect.width() + 36, 13),
                       Qt.AlignmentFlag.AlignCenter, text)
        right_label = '升降/偏航 · R3 调平' if self.control_mode == 'stick_z' else '姿态 · R3 调平'
        for center, text in zip(self.sticks, ('移动 · L3 朝下', right_label)):
            p.drawText(QRectF(center.x() - 44, center.y() + 31, 88, 13),
                       Qt.AlignmentFlag.AlignCenter, text)

        for name, sign in (('m1', -1), ('m2', 1)):
            supported = name in self.grips
            active = supported and self.hardware.get(name, 0.) > 0
            color = QColor('#008579' if active else '#285563' if supported else '#888e93')
            p.setPen(QPen(color, 2 if active else 1, Qt.PenStyle.DashLine))
            anchor = QPointF(250 + sign*119, 334)
            elbow = QPointF(250 + sign*157, 365)
            p.drawLine(anchor, elbow)
            p.drawLine(elbow, QPointF(250 + sign*188, 365))
            p.setBrush(color if active else Qt.BrushStyle.NoBrush)
            p.drawEllipse(anchor, 3, 3)
            p.drawText(QRectF(250 + sign*178 - 22, 368, 44, 18),
                       Qt.AlignmentFlag.AlignCenter, name.upper())

    @staticmethod
    def button_rect(name):
        x, y, _ = BUTTONS[name]
        w,h = (48,17) if name in ('l1','l2','r1','r2') else (20,20)
        return QRectF(x-w/2,y-h/2,w,h)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = self.transform().inverted()[0].map(event.position())
        for i, center in enumerate(self.sticks):
            if QPointF.dotProduct(pos-center, pos-center) <= 38**2:
                self.stick = i
                self.move_stick(pos)
                return
        for name in BUTTONS:
            if self.button_rect(name).contains(pos):
                self.button = name
                self.virtual_input.emit({name: 1.})
                self.update()
                return

    def move_stick(self, pos):
        delta = pos - self.sticks[self.stick]
        self.offset = delta / max(28., (delta.x()**2 + delta.y()**2)**0.5)
        prefix = ('left_stick_', 'right_stick_')[self.stick]
        x, y = self.offset.x(), self.offset.y()
        self.virtual_input.emit({prefix+k:v for k,v in [('right',x),('left',-x),('up',-y),('down',y)] if v > 0})
        self.update()

    def mouseMoveEvent(self, event):
        if self.stick is not None:
            self.move_stick(self.transform().inverted()[0].map(event.position()))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and (self.stick is not None or self.button is not None):
            self.cancel_gesture()
            self.virtual_input.emit(None)

    def cancel_gesture(self):
        self.stick = self.button = None
        self.offset = QPointF()
        self.update()
