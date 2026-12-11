"""Tests for the serial joystick controller protocol, task mapping, and Qt radar widget."""

from __future__ import annotations

from pathlib import Path

import pytest

from bci_control_signal.joystick.protocol import (
    JoystickMapper,
    JoystickSample,
    JoystickSignalBridge,
    parse_joystick_binary_frame,
    parse_joystick_frame,
    parse_joystick_line,
)
from bci_control_signal.joystick.transport import ArmTLSConfig
from bci_control_signal.keyboard.keyboard_lsl import load_config


def test_parse_joystick_line_formats():
    # 10-bit ADC center
    s1 = parse_joystick_line("512,512,0")
    assert s1 is not None
    assert abs(s1.x) < 0.01 and abs(s1.y) < 0.01 and s1.button is False

    # 10-bit ADC extremes + button
    s2 = parse_joystick_line("X:1023,Y:0,SW:1")
    assert s2 is not None
    assert s2.x == pytest.approx(1.0, abs=0.01)
    assert s2.y == pytest.approx(-1.0, abs=0.01)
    assert s2.button is True

    # JSON normalized floats + active-low button
    s3 = parse_joystick_line('{"x": -0.5, "y": 0.75, "btn": 0}', button_active_low=True)
    assert s3 is not None
    assert s3.x == pytest.approx(-0.5)
    assert s3.y == pytest.approx(0.75)
    assert s3.button is True

    # 12-bit ADC auto-scaling
    s4 = parse_joystick_line("4095 2048 0")
    assert s4 is not None
    assert s4.x == pytest.approx(1.0, abs=0.01)
    assert abs(s4.y) < 0.01

    assert parse_joystick_line("") is None
    assert parse_joystick_line("not_a_frame") is None


def test_joystick_mapper_wsad_r_and_axis_inversion():
    mapper = JoystickMapper(deadzone=0.25)

    # Center -> IDLE
    cmd_idle = mapper.map_sample(JoystickSample(0.1, -0.1, False))
    assert cmd_idle.primary_action == "IDLE"
    assert cmd_idle.active_keys == ()

    # Forward (+Y -> W), Right (+X -> D)
    cmd_w = mapper.map_sample(JoystickSample(0.0, 0.8, False))
    assert cmd_w.primary_action == "W"
    assert cmd_w.active_keys == ("w",)

    cmd_d = mapper.map_sample(JoystickSample(0.8, 0.0, False))
    assert cmd_d.primary_action == "D"
    assert cmd_d.active_keys == ("d",)

    # Center button -> R takes priority for 5-way arm control
    cmd_r = mapper.map_sample(JoystickSample(0.8, 0.8, True))
    assert cmd_r.primary_action == "R"
    assert "r" in cmd_r.active_keys

    # Invert X and Y
    mapper.invert_x = True
    mapper.invert_y = True
    cmd_inv_s = mapper.map_sample(JoystickSample(0.0, 0.8, False))
    assert cmd_inv_s.primary_action == "S"
    assert cmd_inv_s.y == pytest.approx(-0.8)

    cmd_inv_a = mapper.map_sample(JoystickSample(0.8, 0.0, False))
    assert cmd_inv_a.primary_action == "A"
    assert cmd_inv_a.x == pytest.approx(-0.8)


def test_joystick_signal_bridge_with_arm_reach_task():
    config = load_config("arm_reach")
    bridge = JoystickSignalBridge(config["mappings"])
    mapper = JoystickMapper(deadzone=0.25)

    # Push forward -> w -> forward (body_velocity_x)
    events_down = bridge.apply(mapper.map_sample(JoystickSample(0.0, 0.9, False)), now=1.0)
    assert len(events_down) == 1
    assert events_down[0].signal == "forward"
    assert events_down[0].phase == "start"

    # Press center button -> r -> gripper_open
    events_btn = bridge.apply(mapper.map_sample(JoystickSample(0.0, 0.9, True)), now=1.1)
    assert any(ev.signal == "gripper_open" and ev.phase == "start" for ev in events_btn)

    # Release all -> stop events
    events_stop = bridge.release_all(now=1.2)
    assert {ev.signal for ev in events_stop} == {"forward", "gripper_open"}
    assert all(ev.phase == "stop" for ev in events_stop)


def test_arm_tls_config_validation(tmp_path: Path):
    incomplete = ArmTLSConfig(arm_host="127.0.0.1", arm_port=18765)
    assert incomplete.is_complete() is False

    complete = ArmTLSConfig(
        arm_host="127.0.0.1",
        arm_port=18765,
        arm_ca=tmp_path / "ca.crt",
        arm_cert=tmp_path / "client.crt",
        arm_key=tmp_path / "client.key",
    )
    assert complete.is_complete() is True


def test_joystick_radar_widget_renders(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from bci_control_signal.joystick.qt_gui import JoystickRadarWidget

    _app = QApplication.instance() or QApplication([])
    radar = JoystickRadarWidget()
    radar.set_state(
        x=0.5,
        y=-0.7,
        button=True,
        deadzone=0.25,
        primary_action="R",
        invert_x=True,
        invert_y=False,
    )
    pixmap = radar.grab()
    assert pixmap.width() >= 300
    assert pixmap.height() >= 300


def test_parse_joystick_binary_9byte_frame():
    # Center frame observed on /dev/ttyACM0 @ 9600 bps
    center_pkt = bytes([0xFF, 0x02, 0x00, 0x02, 0x00, 0x02, 0x00, 0x00, 0x06])
    s_center = parse_joystick_frame(center_pkt)
    assert s_center is not None
    assert s_center.x == pytest.approx(0.0, abs=0.01)
    assert s_center.y == pytest.approx(0.0, abs=0.01)
    assert s_center.button is False

    # Max X (1023 = 0x03FF), Min Y (0 = 0x0000), button pressed (0x01)
    body = [0x03, 0xFF, 0x00, 0x00, 0x02, 0x00, 0x01]
    pkt = bytes([0xFF, *body, sum(body) & 0xFF])
    s_move = parse_joystick_binary_frame(pkt)
    assert s_move is not None
    assert s_move.x == pytest.approx(1.0, abs=0.01)
    assert s_move.y == pytest.approx(-1.0, abs=0.01)
    assert s_move.button is True

    # Bad checksum rejected
    bad = bytes([0xFF, *body, (sum(body) + 1) & 0xFF])
    assert parse_joystick_binary_frame(bad) is None


def test_joystick_window_selects_matching_transport(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    import bci_control_signal.joystick.qt_gui as qt_gui

    created = []

    class DummyProtobuf:
        def __init__(self, cfg, *, task="arm_reach"):
            created.append(("tls", cfg, task))

        def close(self):
            pass

    class DummyPaired:
        def __init__(self, cfg):
            created.append(("paired", cfg, None))

        def close(self):
            pass

    monkeypatch.setattr(qt_gui, "ArmProtobufMTLSTransport", DummyProtobuf)
    monkeypatch.setattr(qt_gui, "ArmMTLSTransport", DummyPaired)

    _app = QApplication.instance() or QApplication([])
    win = qt_gui.JoystickWindow()
    win._timer.stop()
    win._tls_paths = {
        "arm_ca": tmp_path / "ca.crt",
        "arm_cert": tmp_path / "client.crt",
        "arm_key": tmp_path / "client.key",
    }

    win.transport_combo.setCurrentIndex(win.transport_combo.findData("tls"))
    win._toggle_transport()
    assert isinstance(win._arm_transport, DummyProtobuf)
    win._disconnect_transport()

    win.transport_combo.setCurrentIndex(win.transport_combo.findData("paired"))
    win._toggle_transport()
    assert isinstance(win._arm_transport, DummyPaired)
    win._disconnect_transport()

    assert [item[0] for item in created] == ["tls", "paired"]
    win.close()
