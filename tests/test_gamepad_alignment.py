import time
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication, QWidget, QMessageBox

from bci_control_signal.joystick.qt_gui import JoystickWindow


class Panel(QWidget):
    _alignment_tick = JoystickWindow._alignment_tick
    _clear_alignment = JoystickWindow._clear_alignment

    def __init__(self):
        super().__init__()
        self.result = None
        self._telemetry = SimpleNamespace(control_status=None, command_route=lambda:(1,None),
                                          atomic_snapshot=lambda rid:self.result)
        self._manual_source = SimpleNamespace(connected=True)
        self._arm_transport = None
        self._task_name = 'arm_reach'
        self.speeds = SimpleNamespace(output_values=lambda _: (20,.1,100))
        self._log_event = lambda msg: None


def test_only_new_press_after_prompt_confirms():
    app = QApplication.instance() or QApplication([])
    p = Panel()
    tick = lambda keys: p._alignment_tick(keys, True)
    assert not tick({'l3':1})
    assert not tick({})
    assert tick({'l3':1})
    start = p._manual_source.gripper_align[0]
    assert start.endswith(':down:start')
    p.result = dict(status='planning', message='确认调姿：偏差', timestamp=time.time())
    for _ in range(3):
        assert tick({'l3':1}) and p._align_cmd == 'keepalive'
    assert p._align_box.defaultButton() == p._align_box.button(QMessageBox.StandardButton.No)
    tick({}); tick({'l3':1})
    assert p._manual_source.gripper_align[0] == start.replace(':start',':confirm')
    p.result.update(status='succeeded'); tick({'l3':1})
    assert not tick({'l3':1})
    p.close()
