from __future__ import annotations

import copy
import json

from bci_control_signal.sm_bridge import (
    BridgeConfig,
    list_presets,
    load_preset,
    map_action,
    preset_path,
)
from bci_control_signal.sm_bridge.bridge import main as bridge_main
from bci_control_signal.sm_bridge.sources import load_output_protocol


def test_builtin_presets_schema_and_mapping_contracts():
    specs = list_presets()
    assert [spec.key for spec in specs] == ["arm_6class", "drone_4class", "glove_9class"]
    for spec in specs:
        assert spec.path.is_file()
        cfg = load_preset(spec.key)
        cfg.validate()

    # Arm 6-class (5-key control + idle)
    arm = load_preset("arm")
    assert arm.task == "arm_five"
    assert arm.output_stream_type == "Classification"
    assert [m.signal for m in arm.mappings] == ["idle", "w", "a", "s", "d", "r"]
    assert {o.signal: o.action for o in arm.outputs if o.enabled} == {
        "w": "W",
        "a": "A",
        "s": "S",
        "d": "D",
        "r": "R",
    }

    # Drone 4-class
    drone = load_preset("drone")
    assert drone.task == "quadrotor_hover"
    assert drone.output_stream_type == "BCIControlSignal"
    assert [m.signal for m in drone.mappings] == ["forward", "idle", "yaw_left", "yaw_right"]
    assert {o.signal: (o.action, o.value) for o in drone.outputs if o.enabled} == {
        "forward": ("body_velocity_x", 0.5),
        "yaw_left": ("yaw_rate", -0.8),
        "yaw_right": ("yaw_rate", 0.8),
    }
    _, _, drone_catalog = load_output_protocol(drone.output_protocol_path)
    assert {"forward", "yaw_left", "yaw_right"} <= set(drone_catalog)

    # Glove 9-class (idle + 7 finger/hand motions + deflate)
    glove = load_preset("glove")
    assert glove.task == "pneumatic_glove"
    assert glove.output_stream_name == "BCI Glove Control"
    assert glove.output_stream_type == "BCIControlSignal"
    assert [m.signal for m in glove.mappings] == [
        "idle",
        "open",
        "fist",
        "thumb_bend",
        "index_bend",
        "middle_bend",
        "ring_bend",
        "little_bend",
        "deflate",
    ]
    assert [m.input_value for m in glove.mappings] == [
        "idle",
        "open_palm",
        "fist",
        "thumb",
        "index_pinch",
        "middle_pinch",
        "ring_pinch",
        "little_pinch",
        "deflate",
    ]
    assert len(glove.outputs) == 8
    _, _, glove_catalog = load_output_protocol(glove.output_protocol_path)
    assert {o.signal for o in glove.outputs} <= set(glove_catalog)
    for out in glove.outputs:
        payload = map_action(
            out.signal,
            glove.outputs,
            task=glove.task,
            source_id="sm-bridge-test",
            sequence=1,
        )
        assert payload["task"] == "pneumatic_glove"
        assert payload["signal"] == out.signal
        assert payload["action"] == "glove_command"
        assert isinstance(payload.get("packet"), str) and len(payload["packet"]) >= 16


def test_sm_bridge_cli_preset_and_config_import(tmp_path, monkeypatch):
    from bci_control_signal.sm_bridge import qt_gui

    launched: list[tuple[BridgeConfig, str]] = []
    monkeypatch.setattr(qt_gui, "show", lambda cfg, lang: (launched.append((cfg, lang)), 0)[1])

    assert bridge_main(["--preset", "glove_9class", "--lang", "en"]) == 0
    assert launched[-1][0].task == "pneumatic_glove"
    assert len(launched[-1][0].mappings) == 9
    assert launched[-1][1] == "en"

    assert bridge_main(["--preset", "drone", "--lang", "ch"]) == 0
    assert launched[-1][0].task == "quadrotor_hover"
    assert len(launched[-1][0].mappings) == 4

    saved = tmp_path / "custom_arm.json"
    cfg = load_preset("arm_6class")
    cfg.mappings[1].input_value = "fist"
    cfg.save(saved)

    assert bridge_main(["--config", str(saved)]) == 0
    assert launched[-1][0].task == "arm_five"
    assert launched[-1][0].mappings[1].input_value == "fist"


def test_gui_preset_menu_and_cross_mode_config_import(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from bci_control_signal.qt_ui import application
    from bci_control_signal.sm_bridge import qt_gui

    app = application()
    monkeypatch.setattr(qt_gui.LSLValueMonitor, "start", lambda self: None)
    monkeypatch.setattr(qt_gui.LSLValueMonitor, "close", lambda self: None)

    ui = qt_gui.BridgeGUI(load_preset("arm_6class"))
    ui.show()
    try:
        assert ui.tls_mode is True
        assert ui.lists[0].topLevelItemCount() == 6
        assert ui.lists[1].topLevelItemCount() == 5

        menu_texts = [a.text() for a in ui.preset_menu.actions() if not a.isSeparator()]
        assert menu_texts == [
            "机械臂 6 类（5 路控制 + idle）",
            "无人机 4 类",
            "手套 9 类",
            "从文件导入配置…",
        ]

        # Switch TLS arm -> LSL glove 9-class via preset
        ui.load_preset("glove_9class")
        app.processEvents()
        assert ui.tls_mode is False
        assert ui.config.task == "pneumatic_glove"
        assert ui.lists[0].topLevelItemCount() == 9
        assert ui.lists[1].topLevelItemCount() == 8
        assert "气动手套" in ui.heading.text()

        # Language toggle refreshes preset menu and heading
        ui.toggle()
        en_menu_texts = [a.text() for a in ui.preset_menu.actions() if not a.isSeparator()]
        assert en_menu_texts[2] == "Glove 9-class"
        assert "Pneumatic Glove" in ui.heading.text()

        # Import drone 4-class from file dialog
        monkeypatch.setattr(
            QFileDialog,
            "getOpenFileName",
            lambda *args, **kwargs: (str(preset_path("drone_4class")), "JSON (*.json)"),
        )
        ui.load()
        assert ui.tls_mode is False
        assert ui.config.task == "quadrotor_hover"
        assert ui.lists[0].topLevelItemCount() == 4
        assert ui.lists[1].topLevelItemCount() == 3

        # Import arm 6-class back from file dialog -> switches back to TLS mode
        monkeypatch.setattr(
            QFileDialog,
            "getOpenFileName",
            lambda *args, **kwargs: (str(preset_path("arm_6class")), "JSON (*.json)"),
        )
        ui.load()
        assert ui.tls_mode is True
        assert ui.config.task == "arm_five"
        assert ui.lists[0].topLevelItemCount() == 6

        # Invalid JSON file warns without corrupting current config
        bad = tmp_path / "broken.json"
        bad.write_text(json.dumps({"alpha": 99}), encoding="utf-8")
        before = copy.deepcopy(ui.config)
        warnings: list[str] = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
        ui.load(bad)
        assert len(warnings) == 1
        assert ui.config == before
    finally:
        ui.close()
