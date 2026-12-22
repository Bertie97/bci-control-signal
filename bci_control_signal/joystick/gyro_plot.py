from itertools import product
from math import atan2, degrees, expm1, hypot

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QPainter, QPen, QQuaternion, QVector3D
from PySide6.QtWidgets import QWidget

from ..spatial_input import velocity


class MotionPosition:
    ALGORITHMS = (
        ('basic_double', '原算法（滤波双积分）'),
        ('segment', 'x-io 分段漂移校正（适配）'),
    )
    FULL_SCALE_M = .25
    NEUTRAL_M = .01
    ACCEL_NOISE = .45
    GYRO_STILL = 2.5
    GRAVITY_TOLERANCE = 180.
    BIAS_ADAPTATION = .08

    def __init__(self, algorithm='basic_double'):
        self.algorithm = algorithm
        self.last_time = None
        self.position = QVector3D()
        self.speed = QVector3D()
        self.quiet = 0.
        self.segment_duration = 0.
        self.accel_bias = QVector3D()
        self.filtered_accel = QVector3D()

    @property
    def command(self):
        radius = self.position.length()
        if radius <= self.NEUTRAL_M:
            return (0., 0., 0.)
        gain = (radius - self.NEUTRAL_M) / (self.FULL_SCALE_M - self.NEUTRAL_M)
        return velocity(*(self.position.normalized() * gain).toTuple())

    def update(self, rotation, acc, now, gravity_world, gyro=(0., 0., 0.)):
        dt = now - self.last_time if self.last_time is not None else 0.
        self.last_time = now
        if not 0 < dt <= .25:
            self.position = QVector3D()
            self.speed = QVector3D()
            self.quiet = 0.
            self.segment_duration = 0.
            self.accel_bias = QVector3D()
            self.filtered_accel = QVector3D()
            return
        world = rotation.rotatedVector(QVector3D(*acc)) - gravity_world
        still = (QVector3D(*gyro).length() / 16 <= self.GYRO_STILL
                 and abs(QVector3D(*acc).length() - gravity_world.length()) <= self.GRAVITY_TOLERANCE
                 and world.length() * (9.80665 / gravity_world.length()) <= self.ACCEL_NOISE)
        if still:
            if self.algorithm == 'segment' and self.segment_duration:
                self.quiet += dt
                if self.quiet < .15:
                    return
                # Integral of a linear velocity drift from zero to the terminal residual.
                self.position -= self.speed * (.5 * self.segment_duration)
                self.segment_duration = 0.
            # Zero-velocity update: stationary samples cannot add position drift.
            self.accel_bias = self.accel_bias * (1 - self.BIAS_ADAPTATION) + world * self.BIAS_ADAPTATION
            self.speed = QVector3D()
            self.filtered_accel = QVector3D()
            return
        else:
            if self.algorithm == 'segment' and self.segment_duration:
                self.position += self.speed * self.quiet
                self.segment_duration += self.quiet
            self.quiet = 0.
        world -= self.accel_bias
        acceleration = QVector3D(-world.z(), -world.x(), world.y()) * (9.80665 / gravity_world.length())
        self.filtered_accel = self.filtered_accel * .75 + acceleration * .25
        if self.algorithm == 'segment':
            self.segment_duration += dt
            new_speed = self.speed + acceleration * dt
            self.position += (self.speed + new_speed) * (.5 * dt)
            self.speed = new_speed
        else:
            self.position += self.speed * dt + self.filtered_accel * (.5 * dt * dt)
            self.speed += self.filtered_accel * dt


class VelocityPlot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(106, 106)
        self.xyz = (0., 0., 0.)
        self.setToolTip('位移映射的速度指令：X 向前、Y 向左、Z 向上；偏移 25 cm 为满量程')

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        origin = QPointF(self.width()/2, self.height()/2)
        scale = min(self.width(), self.height()) * .32
        def project(x, y, z):
            return origin + scale * QPointF(.84*(x-y), .43*(x+y)-z)
        for xyz, label in zip(((1,0,0),(0,1,0),(0,0,1)), 'XYZ'):
            end = project(*xyz)
            p.setPen(QPen(QColor('#667580'), 1))
            p.drawLine(origin, end)
            p.drawText(end + QPointF(2, -2), label)
        tip = project(*self.xyz)
        p.setPen(QPen(QColor('#b44b22'), 3))
        p.drawLine(origin, tip)
        delta = tip - origin
        length = hypot(delta.x(), delta.y())
        if length > 3:
            wing = delta * (min(6., length/2) / length)
            side = QPointF(-wing.y(), wing.x()) * .5
            for offset in (side, -side):
                p.drawLine(tip, tip - wing + offset)
        else:
            p.drawPoint(tip)


class Attitude:
    """Body to world rotation: X right, Y up, -Z forward."""

    def __init__(self):
        self.rotation = None
        self.reference = QQuaternion()
        self.last_time = None
        self.bias = QVector3D()
        self.gravity_world = None
        self.calibration = None

    def start_calibration(self):
        self.calibration = []
        self.gravity_world = None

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
            rest = sum((a for _, _, a in samples), QVector3D()) / len(samples)
            self.gravity_world = self.rotation.rotatedVector(rest)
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
            if self.pose.last_time is None:
                self.pose.start_calibration()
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
