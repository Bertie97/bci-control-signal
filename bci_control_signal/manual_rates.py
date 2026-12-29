"""Manual arm speed controls, in executor units rather than percentages."""
import math
import time

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QGridLayout, QLabel, QSlider, QWidget


class ManualRates(QWidget):
    changed = Signal()
    fallback = (100, .5, 20000)
    scales = (1, 1000, 1)

    def __init__(self, english=False, *, linked_drag=False):
        super().__init__()
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.sliders = []
        self.labels = []
        self._drag_start = None
        self._last_output_limits = self.fallback
        names = ('Translation', 'Rotation', 'Gripper') if english else ('移动速度', '角速度', '夹爪速度')
        for i, (name, initial) in enumerate(zip(names, (50, 250, round(8000 * math.log(3.5) / math.log(6))))):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            slider.setRange(0, int(self.fallback[i] * self.scales[i]))
            slider.setValue(initial)
            slider.setStyleSheet('QSlider::groove:horizontal {height:5px;background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #abb4bd,stop:0.899 #abb4bd,stop:0.9 #c23c39,stop:1 #c23c39);}'
                                 'QSlider::handle:horizontal {width:12px;margin:-4px 0;background:#345766;border-radius:5px;}')
            slider.setToolTip('High speed: last 10%' if english else '红色末段：最高 10% 速度区间')
            label = QLabel()
            layout.addWidget(QLabel(name), i, 0)
            layout.addWidget(slider, i, 1)
            layout.addWidget(label, i, 2)
            self.sliders.append(slider)
            self.labels.append(label)
            slider.valueChanged.connect(self._update)
            if linked_drag:
                slider.installEventFilter(self)
                slider.sliderMoved.connect(lambda pos, axis=i: self._move_peers(axis, pos))
        self._update()

    def values(self):
        return [s.value() / scale for s, scale in zip(self.sliders, self.scales)]

    def link_to(self, owner):
        self.setEnabled(owner.isEnabled())
        owner.installEventFilter(self)
        for slider, source in zip(self.sliders, owner.sliders):
            slider.setRange(source.minimum(), source.maximum())
            slider.setValue(source.value())
            source.rangeChanged.connect(slider.setRange)
            source.valueChanged.connect(slider.setValue)
            slider.valueChanged.connect(source.setValue)

    def eventFilter(self, obj, event):
        if isinstance(obj, ManualRates) and event.type() == QEvent.Type.EnabledChange:
            self.setEnabled(obj.isEnabled())
        elif isinstance(obj, QSlider):
            if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
                self._drag_start = None
            elif event.type() == QEvent.Type.MouseMove and obj.isSliderDown():
                if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self._drag_start = None
                elif self._drag_start is None:
                    self._drag_start = [s.value() for s in self.sliders]
        return super().eventFilter(obj, event)

    def _move_peers(self, axis, position):
        if self._drag_start is None:
            return
        source = self.sliders[axis]
        span = source.maximum() - source.minimum()
        if span:
            delta = (position - self._drag_start[axis]) / span
            for i, slider in enumerate(self.sliders):
                if i != axis:
                    # The source's valueChanged publishes all three values together.
                    with QSignalBlocker(slider):
                        slider.setValue(self._drag_start[i] + round(delta * (slider.maximum() - slider.minimum())))

    def _update(self):
        for label, value, unit in zip(self.labels, self.values(), ('mm/s', 'rad/s', 'reg/s')):
            label.setText(f'{value:g} {unit}')
        self.changed.emit()

    def _limits(self, status, fallback=None):
        fallback = self.fallback if fallback is None else fallback
        limits = (status or {}).get('manual_limits') if status and 0 <= time.time()-status.get('timestamp', 0) < 1 else None
        if not isinstance(limits, (list, tuple)) or len(limits) != 3:
            limits = fallback
        for i, scale in enumerate(self.scales):
            value = limits[i]
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 2147483647 / scale:
                value = fallback[i]
            yield math.floor(value * scale)

    def refresh_limits(self, status):
        for slider, limit in zip(self.sliders[:2], self._limits(status)):
            slider.setMaximum(limit)

    def output_values(self, status):
        """Limit joystick output without overwriting the operator's setpoints."""
        fallback = tuple(min(prev, default) for prev, default in zip(self._last_output_limits, self.fallback))
        self._last_output_limits = [limit / scale for limit, scale in zip(self._limits(status, fallback), self.scales)]
        return [min(value, limit) for value, limit in zip(self.values(), self._last_output_limits)]
