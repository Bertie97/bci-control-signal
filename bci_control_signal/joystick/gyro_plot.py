from itertools import product
from math import atan2, degrees, expm1, hypot

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QPainter, QPen, QQuaternion, QVector3D
from PySide6.QtWidgets import QWidget


class Attitude:
    """Body to world rotation: X right, Y up, -Z forward."""

    def __init__(self):
        self.rotation = None
        self.reference = QQuaternion()
        self.last_time = None
        self.bias = QVector3D()
        self.calibration = None

    def start_calibration(self):
        self.calibration = []

    def _collect_bias(self, rate, up, now, dt):
        samples = self.calibration
        if not (0 < dt <= .25 and .8 * 8192 <= up.length() <= 1.2 * 8192 and rate.length() < 8):
            samples.clear()
            return
        if samples and ((rate - samples[0][1]).length() > 1.2 or (up - samples[0][2]).length() > 245):
            samples.clear()
        samples.append((now, rate, up))
        if now - samples[0][0] >= 1.5 and len(samples) >= 8:
            self.bias = sum((r for _, r, _ in samples), QVector3D()) / len(samples)
            self.zero()
            self.calibration = None

    @property
    def relative_rotation(self):
        return None if self.rotation is None else (self.reference * self.rotation).normalized()

    def zero(self):
        if self.rotation is not None:
            self.reference = self.rotation.inverted()

    def update(self, gyro, acc, now):
        # Default DualSense Linux joydev scaling (not raw HID report units).
        up = QVector3D(*acc)
        gravity_ok = .8 * 8192 <= up.length() <= 1.2 * 8192
        dt = now - self.last_time if self.last_time is not None else 0
        self.last_time = now
        raw_rate = QVector3D(*gyro) / 16
        if self.rotation is None:
            if gravity_ok:
                x, y, z = acc
                self.rotation = QQuaternion.fromEulerAngles(
                    degrees(atan2(-z, hypot(x, y))), 0, degrees(atan2(x, y)))
        elif 0 < dt <= .25:
            rate = raw_rate - self.bias
            if rate.length() > .5:
                step = QQuaternion.fromAxisAndAngle(rate.normalized(), rate.length() * dt)
                self.rotation = (self.rotation * step).normalized()
            if gravity_ok:
                measured = self.rotation.rotatedVector(up.normalized())
                correction = QQuaternion.rotationTo(measured, QVector3D(0, 1, 0))
                blend = QQuaternion.slerp(QQuaternion(), correction, -expm1(-dt / .45))
                self.rotation = (blend * self.rotation).normalized()
        if self.calibration is not None:
            self._collect_bias(raw_rate, up, now, dt)
        return self.rotation


class GyroPlot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(112, 106)
        self.setToolTip('绿色短线为手柄前端。偏航相对连接或最近归零时的朝向，可能随时间漂移。')
        self.pose = Attitude()

    def sample(self, gyro, acc, now):
        if gyro is None:
            self.pose = Attitude()
        else:
            self.pose.update(gyro, acc, now)
        self.update()
        return self.pose.relative_rotation if self.pose.calibration is None else None

    def paintEvent(self, event):
        rotation = self.pose.relative_rotation
        if rotation is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        origin = QPointF(self.width() / 2, self.height() / 2)
        scale = min(self.width(), self.height()) * .34

        def project(x, y, z):
            v = rotation.rotatedVector(QVector3D(x, y, z))
            return origin + scale * QPointF(.94*v.x() - .342*v.z(),
                                            -.866*v.y() + .5*(.342*v.x() + .94*v.z()))

        for x, y, z in product((-.78, .78), (-.17, .17), (-.52, .52)):
            for i, coord in enumerate((x, y, z)):
                if coord >= 0:
                    continue
                end = [x, y, z]
                end[i] = -coord
                front = i == 0 and z < 0 and y > 0
                p.setPen(QPen(QColor('#008e85' if front else '#667580'), 3 if front else 1.2))
                p.drawLine(project(x, y, z), project(*end))
        for i, (label, color) in enumerate(zip('XYZ', ('#a44340', '#27785b', '#346b9c'))):
            axis = [0, 0, 0]
            axis[i] = 1
            end = project(*axis)
            p.setPen(QPen(QColor(color), 1.6))
            p.drawLine(origin, end)
            p.drawText(end + QPointF(2, -2), label)
