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

    def transform(self):
        scale = min(self.width() / 420, self.height() / 294)
        return QTransform().translate(self.width()/2, self.height()/2).scale(scale, scale).translate(-250, -279)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.GlobalColor.white)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.setTransform(self.transform())
        self.image.render(p, QRectF(40, 155, 420, 270))
        for i, center in enumerate(self.sticks):
            prefix = ('left_stick_', 'right_stick_')[i]
            axis = lambda direction: self.hardware.get(prefix + direction, 0.)
            delta = self.offset if i == self.stick else QPointF(axis('right') - axis('left'), axis('down') - axis('up'))
            p.setPen(QPen(QColor('#285563'), 1.6))
            p.setBrush(QColor('#c9e7e6') if delta.isNull() else QColor('#51b6a6'))
            p.drawEllipse(center + delta * 17, 14, 14)
        font = p.font(); font.setPixelSize(11); font.setBold(True); p.setFont(font)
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
