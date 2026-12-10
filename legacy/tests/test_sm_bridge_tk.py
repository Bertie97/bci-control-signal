# ruff: noqa: E501
import json
import math
import threading
import tkinter as tk
from tkinter import ttk

import pytest

from bci_control_signal.sm_bridge.bridge import (
    DEFAULT_OUTPUT_PROTOCOL_PATH,
    ActionMapping,
    BridgeConfig,
    FixedAlphaEMA,
    HysteresisPolicy,
    KeyboardProbabilityMixer,
    ProbabilitySmoother,
    StateMachine,
    WindowStateMachine,
    build_policy,
    classify_mapped_payload,
    classify_payload,
    decode_lsl_probabilities,
    default_config,
    hold_until_stale,
    keyboard_override,
    lsl_source_groups,
    map_action,
    pull_latest_sample,
    run,
)
from bci_control_signal.sm_bridge.gui import (
    ACCENT,
    POLICIES,
    SMOOTHERS,
    SURFACE,
    TEXT,
    BridgeGUI,
    FlatTextButton,
    IconTabButton,
    RealtimeCurve,
    RoundedButton,
    RoundedPanel,
    RoundedScale,
    RoundedScrollbar,
    StateTransitionEditor,
    action_color,
    adopt_lsl_rate,
    combine_input_probabilities,
    discover_lsl_streams,
    load_output_protocol,
    resolve_output_protocol_path,
    rounded_points,
)
from bci_control_signal.sm_bridge.monitor import (
    LSLValueMonitor,
    StreamSpec,
    decode_input_sample,
    decode_output_sample,
)


def test_default_config_matches_datalink_four_class_contract():
    config = default_config()
    assert [item.signal for item in config.mappings] == ["forward", "idle", "yaw_left", "yaw_right"]
    assert config.alpha == 0.2
    assert config.mappings[2].output_value == -1.0
    assert all(item.stream_type == "BCIClassificationResult" for item in config.mappings)
    assert all(item.stream_property == "type" for item in config.mappings)
    assert all(item.stream_name == "BCIClassificationResult" for item in config.mappings)
    assert config.output_stream_type == "BCIControlSignal"
    assert config.output_protocol_path == DEFAULT_OUTPUT_PROTOCOL_PATH
    assert [item.signal for item in config.outputs] == ["forward", "yaw_left", "yaw_right"]
    assert config.smoother_type == "classification_ema_fixed"
    assert config.policy_type == "classification_state_machine"


def test_default_output_protocol_is_the_flight_control_mapping():
    path = resolve_output_protocol_path(DEFAULT_OUTPUT_PROTOCOL_PATH)
    stream_name, stream_type, catalog = load_output_protocol(path)
    assert path.name == "quadrotor_hover.json"
    assert stream_name == "BCI Quadrotor Control"
    assert stream_type == "BCIControlSignal"
    assert catalog["forward"] == ("body_velocity_x", 0.5)
    assert catalog["yaw_left"] == ("yaw_rate", -0.8)


def test_fixed_alpha_ema_and_classification_payload():
    ema = FixedAlphaEMA(0.2)
    values = ema.update(
        tuple(classify_payload([1, 0, 0, 0], ("forward", "idle", "yaw_left", "yaw_right")).values())
    )
    assert values == (1.0, 0.0, 0.0, 0.0)
    assert ema.update((0.0, 1.0, 0.0, 0.0)) == (0.8, 0.2, 0.0, 0.0)


def test_pull_latest_sample_drains_backlog_without_blocking():
    class FakeInlet:
        def __init__(self):
            self.samples = [(["old"], 1.0), (["latest"], 2.0), (None, None)]

        def pull_sample(self, timeout):
            assert timeout == 0.0
            return self.samples.pop(0)

    assert pull_latest_sample(FakeInlet()) == ["latest"]


def test_probabilities_are_held_between_frames_and_cleared_only_when_stale():
    values = {"forward": 0.8, "idle": 0.2}
    assert hold_until_stale(values, last_received=1.0, now=1.1, stale_after_s=0.12) == values
    assert hold_until_stale(values, last_received=1.0, now=1.13, stale_after_s=0.12) == {}


def test_keyboard_override_is_exclusive_and_ignores_lsl_values():
    config = default_config()
    config.mappings[2].input_mode = "keyboard"
    assert keyboard_override(
        tuple(item.signal for item in config.mappings), config.mappings, {"Left"}
    ) == {"forward": 0.0, "idle": 0.0, "yaw_left": 1.0, "yaw_right": 0.0}
    config.mappings[0].input_mode = "keyboard"
    assert (
        keyboard_override(tuple(item.signal for item in config.mappings), config.mappings, {"W"})[
            "forward"
        ]
        == 1.0
    )
    assert keyboard_override(
        tuple(item.signal for item in config.mappings), config.mappings, {"W", "Left"}
    ) == {"forward": 0.5, "idle": 0.0, "yaw_left": 0.5, "yaw_right": 0.0}


def test_input_probability_equals_lsl_until_keyboard_override():
    config = default_config()
    config.mappings[0].input_mode = "keyboard"
    lsl = {"forward": 0.2, "idle": 0.8, "yaw_left": 0.0, "yaw_right": 0.0}
    mixer = KeyboardProbabilityMixer(0.2)
    assert combine_input_probabilities(mixer, config.mappings, lsl, set(), 0.0) == lsl
    assert combine_input_probabilities(mixer, config.mappings, lsl, {"W"}, 1.0) == lsl
    assert combine_input_probabilities(mixer, config.mappings, lsl, {"W"}, 1.2) == {
        "forward": 1.0,
        "idle": 0.0,
        "yaw_left": 0.0,
        "yaw_right": 0.0,
    }
    assert (
        keyboard_override(
            tuple(item.signal for item in config.mappings), config.mappings, {"unknown"}
        )
        is None
    )


def test_keyboard_probability_mixer_s_curve_multi_key_and_lsl_release():
    config = default_config()
    config.mappings[0].input_mode = "keyboard"
    config.mappings[2].input_mode = "keyboard"
    lsl = {"forward": 0.0, "idle": 1.0, "yaw_left": 0.0, "yaw_right": 0.0}
    mixer = KeyboardProbabilityMixer(0.2)

    assert mixer.update(config.mappings, lsl, set(), 0.0) == lsl
    mixer.update(config.mappings, lsl, {"W"}, 1.0)
    assert mixer.update(config.mappings, lsl, {"W"}, 1.1) == pytest.approx(
        {
            "forward": 0.5,
            "idle": 0.5,
            "yaw_left": 0.0,
            "yaw_right": 0.0,
        }
    )
    assert mixer.update(config.mappings, lsl, {"W"}, 1.2) == {
        "forward": 1.0,
        "idle": 0.0,
        "yaw_left": 0.0,
        "yaw_right": 0.0,
    }
    mixer.update(config.mappings, lsl, {"W", "Left"}, 2.0)
    assert mixer.update(config.mappings, lsl, {"W", "Left"}, 2.2) == pytest.approx(
        {
            "forward": 0.5,
            "idle": 0.0,
            "yaw_left": 0.5,
            "yaw_right": 0.0,
        }
    )
    mixer.update(config.mappings, lsl, set(), 3.0)
    assert mixer.update(config.mappings, lsl, set(), 3.1) == pytest.approx(
        {
            "forward": 0.25,
            "idle": 0.5,
            "yaw_left": 0.25,
            "yaw_right": 0.0,
        }
    )


def test_switching_one_row_to_keyboard_removes_it_from_lsl_vector_schema():
    config = default_config()
    config.mappings[0].input_mode = "keyboard"

    groups = lsl_source_groups(config.mappings)
    assert [len(mappings) for mappings in groups.values()] == [3]
    expected = {
        "idle": 0.7,
        "yaw_left": 0.2,
        "yaw_right": 0.1,
    }
    schema = next(iter(groups.values()))
    assert decode_input_sample([0.7, 0.2, 0.1], schema) == expected
    assert decode_lsl_probabilities(
        [0.7, 0.2, 0.1], schema, [item.signal for item in config.mappings]
    ) == {"forward": 0.0, **expected}


def test_keyboard_only_configuration_does_not_subscribe_to_an_lsl_outlet():
    config = default_config()
    for item in config.mappings:
        item.input_mode = "keyboard"
    assert lsl_source_groups(config.mappings) == {}


def test_extra_keyboard_row_does_not_expand_classification_probability_vector_schema():
    config = default_config()
    config.mappings.append(
        ActionMapping(
            "Keyboard A",
            "left",
            "keyboard_a",
            keyboard_key="A",
            input_mode="keyboard",
        )
    )

    groups = lsl_source_groups(config.mappings)
    assert [len(mappings) for mappings in groups.values()] == [4]
    schema = next(iter(groups.values()))
    assert decode_lsl_probabilities(
        [0.2, 0.7, 0.05, 0.05],
        schema,
        [item.signal for item in config.mappings],
    ) == {
        "forward": 0.2,
        "idle": 0.7,
        "yaw_left": 0.05,
        "yaw_right": 0.05,
        "keyboard_a": 0.0,
    }


def test_input_monitor_reports_state_changes_without_repeating_identical_state():
    events = []
    monitor = LSLValueMonitor(
        lambda: {}, lambda: (), event_callback=lambda *event: events.append(event)
    )
    spec = StreamSpec("type", "BCIClassificationResult", "BCIClassificationResult")
    monitor._report(spec, "waiting", "missing")
    monitor._report(spec, "waiting", "still missing")
    monitor._report(spec, "connected", "found")
    assert events == [("waiting", "missing"), ("connected", "found")]


def test_bridge_runtime_honors_stop_event_while_running(monkeypatch):
    import pylsl

    class FakeStreamInfo:
        def __init__(self, *_args):
            pass

    class FakeStreamOutlet:
        def __init__(self, _info):
            pass

        def push_sample(self, _sample):
            pass

    monkeypatch.setattr(pylsl, "StreamInfo", FakeStreamInfo)
    monkeypatch.setattr(pylsl, "StreamOutlet", FakeStreamOutlet)
    monkeypatch.setattr(pylsl, "resolve_byprop", lambda *_args, **_kwargs: [])
    stop_event = threading.Event()
    timer = threading.Timer(0.05, stop_event.set)
    timer.start()
    try:
        assert run(default_config(), stop_event=stop_event) == 0
    finally:
        timer.cancel()
        timer.join()


def test_gui_log_shows_actual_lsl_and_final_input_probabilities(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    try:
        monkeypatch.setattr(
            gui.monitors["input"],
            "snapshot",
            lambda **_kwargs: {
                "forward": 0.2,
                "idle": 0.7,
                "yaw_left": 0.05,
                "yaw_right": 0.05,
            },
        )
        monkeypatch.setattr(gui.monitors["output"], "snapshot", lambda **_kwargs: {})
        gui._last_probability_log_at = float("-inf")
        gui._update_curves()
        log = gui.log_text.get("1.0", tk.END)
        assert "Actual LSL: forward=0.200, idle=0.700" in log
        assert "Final input: forward=0.200, idle=0.700" in log
    finally:
        gui.root.destroy()


def test_log_scroll_follows_only_when_already_at_bottom(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    try:
        for index in range(120):
            gui._append_log(f"line {index}")
        gui.root.update_idletasks()
        gui.log_text.yview_moveto(0.0)
        gui.root.update_idletasks()
        before = gui.log_text.yview()
        gui._append_log("while reading history")
        gui.root.update_idletasks()
        after = gui.log_text.yview()
        assert after[0] == pytest.approx(before[0])
        assert after[1] < 1.0

        gui.log_text.yview_moveto(1.0)
        gui.root.update_idletasks()
        gui._append_log("follow newest")
        gui.root.update_idletasks()
        assert gui.log_text.yview()[1] == pytest.approx(1.0)
    finally:
        gui.root.destroy()


def test_content_scrollregion_update_preserves_scroll_position(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    try:
        gui.root.update_idletasks()
        gui.content_viewport.yview_moveto(0.5)
        before = gui.content_viewport.yview()
        gui._update_content_scrollregion(None)
        after = gui.content_viewport.yview()
        assert after[0] == pytest.approx(before[0])
    finally:
        gui.root.destroy()


def test_state_transition_editor_creates_retargets_and_edits_edges(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    config = default_config()
    gui = BridgeGUI(config, lang="en")
    gui.root.withdraw()
    try:
        editor = gui.transition_editor
        assert isinstance(editor, StateTransitionEditor)
        assert gui.options_panel.grid_info()["column"] == 0
        assert gui.transition_panel.grid_info()["column"] == 1
        assert set(editor.nodes) == {item.signal for item in config.mappings}
        editor.redraw()
        gui.root.update_idletasks()
        width = max(editor.winfo_width(), 620)
        height = max(editor.winfo_height(), 250)
        idle_x, idle_y = editor.nodes["idle"]
        idle_distance = math.hypot(idle_x - width / 2, idle_y - height / 2)
        action_distances = [
            math.hypot(x - width / 2, y - height / 2)
            for signal, (x, y) in editor.nodes.items()
            if signal != "idle"
        ]
        assert idle_distance < max(action_distances)
        for item, data in editor.edge_items.items():
            coords = editor.coords(item)
            target_x, target_y = editor.nodes[data["target"]]
            assert math.hypot(coords[-2] - target_x, coords[-1] - target_y) >= 35
        forward_arc = next(
            editor.coords(item)
            for item, data in editor.edge_items.items()
            if data["source"] == "forward" and data["target"] == "idle"
        )
        return_arc = next(
            editor.coords(item)
            for item, data in editor.edge_items.items()
            if data["source"] == "idle" and data["target"] == "forward"
        )
        assert forward_arc[3] != pytest.approx(return_arc[3])
        gui._select_policy("Advanced hysteresis")
        assert not gui.transition_panel.winfo_ismapped()
        gui._select_policy("State machine")
        gui.root.update_idletasks()
        assert gui.transition_panel.winfo_ismapped()
        assert config.policy_config["transitions"]
        assert all(
            edge["condition"].startswith("P_") for edge in config.policy_config["transitions"]
        )
        first = config.policy_config["transitions"][0]
        first["weight"] = 0.25
        editor.redraw()
        assert editor._transitions()[0]["weight"] == pytest.approx(0.25)
        edge_item = next(iter(editor.edge_items))
        edge_coords = editor.coords(edge_item)
        edit_event = tk.Event()
        midpoint = len(edge_coords) // 2
        edit_event.x = int(edge_coords[midpoint - midpoint % 2])
        edit_event.y = int(edge_coords[midpoint - midpoint % 2 + 1])
        editor._double_click(edit_event)
        assert editor.editor is not None
        editor.editor.delete(0, tk.END)
        editor.editor.insert(0, "P_forward >= 0.70 & R_0.1s >= 0.85")
        assert editor._commit_condition_from_event(0) == "break"
        assert editor._transitions()[0]["condition"] == "P_forward >= 0.70 & R_0.1s >= 0.85"
        assert config.policy_config["enter_threshold"] == pytest.approx(0.70)
        assert config.policy_config["window_s"] == pytest.approx(0.1)
        assert config.policy_config["required_ratio"] == pytest.approx(0.85)
        assert gui.parameter_vars["enter_threshold"].get() == pytest.approx(0.70)
        assert all(
            config.policy_config["safe_class"] in {edge["source"], edge["target"]}
            for edge in editor._transitions()
        )
        assert all("R_" in edge["condition"] for edge in editor._transitions())
    finally:
        gui.root.destroy()


def test_state_transition_layout_animates_two_force_model_and_separates_nodes(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    try:
        editor = gui.transition_editor
        editor._cancel_layout()
        signals = editor._signals()
        positions = {signal: (310.0, 130.0) for signal in signals}
        centroid_before = (
            sum(x for x, _y in positions.values()) / len(positions),
            sum(y for _x, y in positions.values()) / len(positions),
        )
        displacement = editor._layout_iteration(
            positions,
            signals,
            [],
            set(),
            620.0,
            260.0,
        )
        centroid_after = (
            sum(x for x, _y in positions.values()) / len(positions),
            sum(y for _x, y in positions.values()) / len(positions),
        )
        assert displacement > 0
        assert centroid_after == pytest.approx(centroid_before)
        assert len(set(positions.values())) == len(signals)
        assert editor.EDGE_SPRING < 0.008

        editor.nodes.update(positions)
        editor._start_elastic_layout(620.0, 260.0)
        assert editor._layout_state is not None
        assert editor._layout_state["iteration"] == 0
        editor._animate_layout()
        assert editor._layout_state is not None
        assert editor._layout_state["iteration"] == editor.LAYOUT_STEPS_PER_FRAME
        editor._cancel_layout()
    finally:
        gui.root.destroy()


def test_transition_condition_fields_share_panel_background(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    try:
        editor = gui.transition_editor
        editor._open_condition_window(0)
        assert editor.condition_window is not None

        def descendants(widget):
            return [
                descendant
                for child in widget.winfo_children()
                for descendant in (child, *descendants(child))
            ]

        widgets = descendants(editor.condition_window)
        entries = [widget for widget in widgets if isinstance(widget, tk.Entry)]
        menus = [widget for widget in widgets if isinstance(widget, tk.Menubutton)]
        labels = [widget for widget in widgets if isinstance(widget, tk.Label)]
        buttons = [widget for widget in widgets if isinstance(widget, FlatTextButton)]
        visible_entries = [widget for widget in entries if widget.winfo_manager()]
        edge = editor._transitions()[0]
        label_texts = {label.cget("text") for label in labels}
        assert f"Transition: {edge['source']} → {edge['target']}" in label_texts
        assert {"Variable", "State", "Operator", "Threshold"} <= label_texts
        assert len(visible_entries) == 2
        assert len(menus) == 3
        assert set(editor.condition_rows[0]) == {
            "join",
            "variable",
            "state",
            "operator",
            "threshold",
        }
        assert {button.cget("text") for button in buttons} >= {"+ Add condition", "Cancel", "Apply"}
        for widget in (*visible_entries, *menus):
            assert widget.cget("background") == SURFACE
            assert str(widget.cget("relief")) == "flat"
            assert int(widget.cget("highlightthickness")) == 0
        assert all(button.cget("background") == SURFACE for button in buttons)

        editor._commit_condition_dialog(tk.StringVar(value="0.1"))
        saved_row = editor._transitions()[0]["condition_config"]["conditions"][0]
        assert "tolerance" not in saved_row
        assert "dtype" not in saved_row
    finally:
        gui.root.destroy()


def test_transition_node_drag_tracks_pointer_stays_visible_and_restarts_layout(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    gui.root.update_idletasks()
    try:
        editor = gui.transition_editor
        editor._cancel_layout()
        node = "idle"
        origin_x, origin_y = editor.nodes[node]
        press = tk.Event()
        press.x, press.y = int(origin_x + 7), int(origin_y + 5)
        press.state = editor.NODE_DRAG_MODIFIER_MASK
        editor._press(press)

        drag = tk.Event()
        drag.x, drag.y = -500, 10_000
        drag.state = editor.NODE_DRAG_MODIFIER_MASK
        editor._drag(drag)
        width, height = editor._canvas_size()
        assert editor.nodes[node] == pytest.approx(
            (
                editor.NODE_HALF_WIDTH + editor.NODE_VIEW_PADDING,
                height - editor.NODE_HALF_HEIGHT - editor.NODE_VIEW_PADDING,
            )
        )
        node_coords = editor.coords(editor.node_items[node])
        assert min(node_coords[0::2]) >= 0
        assert max(node_coords[0::2]) <= width
        assert min(node_coords[1::2]) >= 0
        assert max(node_coords[1::2]) <= height

        released_position = editor.nodes[node]
        editor._release(drag)
        assert editor.nodes[node] == pytest.approx(released_position)
        assert editor._layout_state is not None
        assert editor._layout_state["iteration"] == 0
        assert editor._layout_state["positions"][node] == pytest.approx(released_position)
        editor._cancel_layout()
    finally:
        gui.root.destroy()


def test_transition_node_requires_platform_modifier_and_animation_uses_live_bounds(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    gui.root.update_idletasks()
    try:
        editor = gui.transition_editor
        editor._cancel_layout()
        node = "forward"
        origin = editor.nodes[node]

        press = tk.Event()
        press.x, press.y = map(int, origin)
        press.state = 0
        editor._press(press)
        assert editor.drag is not None
        assert editor.drag["mode"] == "edge"
        drag = tk.Event()
        drag.x, drag.y = press.x + 80, press.y + 40
        drag.state = 0
        editor._drag(drag)
        assert editor.nodes[node] == pytest.approx(origin)
        editor.drag = None

        editor.configure(width=280, height=180)
        gui.root.update_idletasks()
        editor._start_elastic_layout(620.0, 260.0)
        assert editor._layout_state is not None
        editor._layout_state["positions"][node] = (600.0, 250.0)
        editor._animate_layout()
        width, height = editor._canvas_size()
        x, y = editor.nodes[node]
        assert (
            editor.NODE_HALF_WIDTH + editor.NODE_VIEW_PADDING
            <= x
            <= (width - editor.NODE_HALF_WIDTH - editor.NODE_VIEW_PADDING)
        )
        assert (
            editor.NODE_HALF_HEIGHT + editor.NODE_VIEW_PADDING
            <= y
            <= (height - editor.NODE_HALF_HEIGHT - editor.NODE_VIEW_PADDING)
        )
        editor._cancel_layout()
    finally:
        gui.root.destroy()


def test_main_input_fields_use_explicit_dark_foreground(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    try:
        parameter_entries = [
            child
            for block in gui.parameter_fields.winfo_children()
            for child in block.winfo_children()
            if isinstance(child, tk.Entry)
        ]
        entries = [*gui.rate_entries.values(), *parameter_entries]
        assert entries
        assert all(entry.cget("foreground") == TEXT for entry in entries)
        assert all(entry.cget("insertbackground") == TEXT for entry in entries)
    finally:
        gui.root.destroy()


def test_output_visualization_decodes_reread_lsl_payload():
    values = decode_output_sample(
        [json.dumps({"signal": "yaw_left", "active": ["yaw_left"], "value": -0.8})],
        ("forward", "yaw_left", "yaw_right"),
    )
    assert values == {"forward": 0.0, "yaw_left": 1.0, "yaw_right": 0.0}
    stopped = decode_output_sample(
        [json.dumps({"signal": "yaw_left", "phase": "stop", "active": []})],
        ("forward", "yaw_left", "yaw_right"),
    )
    assert stopped == {"forward": 0.0, "yaw_left": 0.0, "yaw_right": 0.0}


def test_state_machine_has_threshold_and_safe_barrier():
    machine = StateMachine(enter_threshold=0.6, safe_between_actions_s=0.1)
    assert machine.update({"forward": 0.8, "idle": 0.2}, now=1.0) == "forward"
    assert machine.update({"yaw_left": 0.9, "idle": 0.1}, now=1.05) == "forward"
    assert machine.update({"yaw_left": 0.9, "idle": 0.1}, now=1.2) == "idle"
    assert machine.update({"yaw_left": 0.9, "idle": 0.1}, now=1.31) == "yaw_left"
    assert machine.update({}, now=1.3, stale=True) == "idle"


def test_window_state_machine_matches_datalink_time_weighted_safe_barrier():
    policy = WindowStateMachine(
        {
            "safe_class": "idle",
            "enter_threshold": 0.60,
            "exit_threshold": 0.40,
            "window_s": 0.10,
            "required_ratio": 0.80,
        }
    )
    high_forward = {"idle": 0.1, "forward": 0.8, "yaw_left": 0.1}
    assert policy.update(high_forward, 0.00, stale=False) == "idle"
    assert policy.update(high_forward, 0.08, stale=False) == "idle"
    assert policy.update(high_forward, 0.10, stale=False) == "forward"

    # An action change cannot jump directly to another action; it must exit to idle first.
    high_yaw = {"idle": 0.05, "forward": 0.05, "yaw_left": 0.90}
    assert policy.update(high_yaw, 0.11, stale=False) == "forward"
    assert policy.update(high_yaw, 0.21, stale=False) == "idle"
    assert policy.update(high_yaw, 0.31, stale=False) == "idle"
    assert policy.update(high_yaw, 0.41, stale=False) == "yaw_left"


def test_window_state_machine_rejects_below_required_time_ratio():
    policy = WindowStateMachine(
        {
            "safe_class": "idle",
            "enter_threshold": 0.60,
            "exit_threshold": 0.40,
            "window_s": 0.10,
            "required_ratio": 0.80,
        }
    )
    high = {"idle": 0.1, "forward": 0.8}
    low = {"idle": 0.6, "forward": 0.4}
    assert policy.update(high, 0.00, stale=False) == "idle"
    assert policy.update(low, 0.03, stale=False) == "idle"
    assert policy.update(high, 0.10, stale=False) == "idle"


def test_config_round_trip_and_output_template(tmp_path):
    config = default_config()
    config.mappings[0].output_template = {"frontend": {"source": "sm_bridge"}}
    path = tmp_path / "bridge.json"
    config.save(path)
    loaded = BridgeConfig.load(path)
    payload = map_action(
        "forward", loaded.mappings, task="quadrotor_hover", source_id="test", sequence=4
    )
    assert payload["active"] == ["forward"]
    assert payload["frontend"]["source"] == "sm_bridge"
    json.dumps(payload)


def test_mapped_payload_uses_configured_recognition_fields():
    config = default_config()
    config.mappings[0].input_field = "gesture"
    config.mappings[0].input_value = "push"
    assert classify_mapped_payload({"gesture": "push"}, config.mappings)["forward"] == 1.0
    probabilities = classify_mapped_payload(
        {"probabilities": {"push": 0.75, "idle": 0.25}}, config.mappings
    )
    assert probabilities["forward"] == 0.75


def test_all_datalink_smoothers_and_policies_are_runtime_selectable():
    assert len(SMOOTHERS) == 5
    assert len(POLICIES) == 4
    for kind in SMOOTHERS:
        smoother = ProbabilitySmoother(kind, {"fixed_alpha": 0.2, "tau_s": 0.12, "window_s": 0.2})
        assert smoother.update((0.5, 0.5), now=1.0) == (0.5, 0.5)
        if kind == "classification_window":
            assert smoother.update((1.0, 0.0), now=1.1) == (0.75, 0.25)

    smoother = ProbabilitySmoother("classification_ema_fixed", {"fixed_alpha": 0.2})
    smoother.update((1.0, 0.0), now=1.0)
    assert smoother.replace((0.0, 1.0), now=1.1) == (0.0, 1.0)

    config = default_config()
    expected = {
        "classification_state_machine": WindowStateMachine,
        "classification_hysteresis": HysteresisPolicy,
        "classification_hold": StateMachine,
    }
    for kind, policy_type in expected.items():
        config.policy_type = kind
        assert isinstance(build_policy(config), policy_type)
    config.policy_type = "none"
    assert build_policy(config) is None


def test_chinese_and_english_menu_labels_are_separate():
    assert POLICIES["classification_state_machine"] == {
        "zh": "状态机",
        "en": "State machine",
    }
    assert all(" / " not in labels["zh"] for labels in (*SMOOTHERS.values(), *POLICIES.values()))


def test_gui_language_aliases_are_explicit():
    assert BridgeGUI.__init__.__annotations__["lang"] == "str"


def test_discover_lsl_streams_returns_sorted_deduplicated_snapshot(monkeypatch):
    class Stream:
        def __init__(self, name, kind, source):
            self._name, self._kind, self._source = name, kind, source

        def name(self):
            return self._name

        def type(self):
            return self._kind

        def source_id(self):
            return self._source

        def channel_count(self):
            return 1

        def nominal_srate(self):
            return 25.0

    monkeypatch.setattr(
        "pylsl.resolve_streams",
        lambda wait_time: [Stream("z", "B", "2"), Stream("a", "A", "1"), Stream("a", "A", "1")],
    )
    assert discover_lsl_streams() == [
        {
            "name": "a",
            "type": "A",
            "source_id": "1",
            "channels": "1",
            "nominal_srate": "25.0",
        },
        {
            "name": "z",
            "type": "B",
            "source_id": "2",
            "channels": "1",
            "nominal_srate": "25.0",
        },
    ]


def test_lsl_nominal_rate_sets_default_input_and_output_periods():
    config = default_config()
    rate = adopt_lsl_rate(
        config,
        [
            {
                "name": "BCIClassificationResult",
                "type": "BCIClassificationResult",
                "source_id": "decoder",
                "channels": "1",
                "nominal_srate": "25.0",
            }
        ],
    )
    assert rate == 25.0
    assert config.input_rate_hz == config.output_rate_hz == 25.0


def test_rounded_geometry_and_gui_widget_contract(tmp_path, monkeypatch):
    points = rounded_points(0, 0, 100, 40, 12)
    assert points[0:2] == [12, 0]
    assert len(points) == 24

    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    gui.root.update_idletasks()
    try:
        assert isinstance(gui.action_panels["input"], RoundedPanel)
        assert gui.listboxes["input"].size() == gui.config_listboxes["input"].size() == 4
        assert gui.dot_listboxes["input"].size() == 4
        assert gui.enabled_labels["input"].cget("text") == "Enabled"
        assert gui.enabled_labels["output"].cget("text") == "Enabled"
        assert gui.dot_listboxes["input"].get(0) == "●"
        assert gui.dot_listboxes["output"].get(0) == "●"
        assert gui.action_buttons["input"][1].enabled is False
        assert gui.action_buttons["input"][2].enabled is False
        assert gui.action_buttons["output"][1].enabled is False
        assert gui.action_buttons["output"][2].enabled is False
        assert gui.column_labels["input"][0].cget("text") == "Signal"
        assert gui.column_labels["output"][1].cget("text") == "Configuration"
        assert isinstance(gui.start_button, RoundedButton)
        assert isinstance(gui.scale, RoundedScale)
        assert isinstance(gui.curves["input"], RealtimeCurve)
        assert gui.keyboard_focus_entry is not None
        assert isinstance(gui.content_scrollbar, RoundedScrollbar)
        assert isinstance(gui.log_scrollbar, RoundedScrollbar)
        assert int(gui.content_frame.grid_rowconfigure(0)["minsize"]) == 370
        assert gui.start_button.master.master.grid_info()["row"] == 2
        imported = default_config()
        imported.alpha = 0.45
        imported.smoother_config["fixed_alpha"] = 0.45
        imported.mappings[0].color = "#123456"
        path = tmp_path / "imported.json"
        imported.save(path)
        monkeypatch.setattr(
            "bci_control_signal.sm_bridge.gui.filedialog.askopenfilename", lambda **_kwargs: str(path)
        )
        gui._load()
        assert gui.config.alpha == 0.45
        assert gui.parameter_vars["fixed_alpha"].get() == 0.45
        assert gui.curves["input"].colors["forward"] == "#123456"
        assert gui.dot_listboxes["input"].itemcget(0, "foreground") == "#123456"
        assert gui.listboxes["input"].itemcget(0, "foreground") == "#123456"
        assert gui.curve_labels["input"].cget("text") == "Input Probability"
        gui._show_input_monitor_event("waiting", "type=BCIClassificationResult")
        assert "Waiting for LSL input" in gui.log_text.get("1.0", tk.END)
        gui._toggle_language()
        assert gui.load_button.itemcget(gui.load_button.label, "text") == "导入配置"
        assert gui.curves["input"].colors["forward"] == gui.config.mappings[0].color
        assert any(
            isinstance(widget, RoundedScrollbar)
            for widget in gui.listboxes["input"].master.winfo_children()
        )
        assert gui.start_button.itemcget(gui.start_button.shape, "fill") == ACCENT
        assert gui.title_label.cget("background") == gui.title_label.master.cget("background")
        gui._activate_keyboard_panel("input")
        assert gui.keyboard_panel_active is True
        assert gui.keyboard_hints["input"].cget("text") == "按键以触发键盘信号"
        assert (
            gui.action_panels["input"].itemcget(gui.action_panels["input"].shape, "outline")
            == ACCENT
        )
        event = tk.Event()
        event.keysym = "Left"
        gui.config.mappings[2].input_mode = "keyboard"
        gui._on_key_press(event)
        assert "Left" in gui.pressed_keys
        scheduled = []
        monkeypatch.setattr(
            gui.root, "after", lambda delay, callback, *args: scheduled.append(delay)
        )
        gui._log_keyboard_signals()
        assert "接收到键盘信号：yaw_left（Left）" in gui.log_text.get("1.0", tk.END)
        assert scheduled == [50]
        gui._on_key_release(event)
        assert "Left" not in gui.pressed_keys
        gui._activate_keyboard_panel("output")
        assert gui.keyboard_panel_active is False
        assert gui.keyboard_hints["input"].cget("text") == ""
        assert gui.config.output_stream_type == "BCIControlSignal"
        assert gui.rate_vars["input"].get() == 20.0
        assert gui.rate_vars["output"].get() == 20.0
        assert gui.rate_labels["input"].cget("text") == "频率 (Hz)"
        gui.root.update_idletasks()
        assert any(
            gui.scale.type(item) == "text" and gui.scale.itemcget(item, "text") == "0.45"
            for item in gui.scale.find_all()
        )
        assert [item.signal for item in gui.config.outputs] == [
            "forward",
            "yaw_left",
            "yaw_right",
        ]
        assert not hasattr(gui, "keyboard_check")
        gui.listboxes["input"].selection_set(0)
        gui._synchronize_selection("input")
        assert gui.action_buttons["input"][1].enabled is True
        assert gui.action_buttons["input"][2].enabled is True
        assert (
            gui.dot_listboxes["input"].itemcget(0, "selectforeground")
            == gui.config.mappings[0].color
        )
        assert (
            gui.listboxes["input"].itemcget(0, "selectforeground") == gui.config.mappings[0].color
        )
        gui._toggle_enabled("input", 0)
        assert gui.config.mappings[0].input_mode == "disabled"
        assert gui.dot_listboxes["input"].get(0) == "○"
        output_checkbox = gui.dot_listboxes["output"]
        checkbox_bbox = output_checkbox.bbox(0)
        assert checkbox_bbox is not None
        checkbox_event = tk.Event()
        checkbox_event.y = checkbox_bbox[1] + checkbox_bbox[3] // 2
        assert gui._toggle_enabled_at("output", checkbox_event) == "break"
        assert gui.config.outputs[0].enabled is False
        assert gui.dot_listboxes["output"].get(0) == "○"
    finally:
        gui.root.destroy()


def test_unset_colors_resolve_once_and_drive_list_and_curve(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    config = default_config()
    config.mappings[1].color = ""
    config.outputs[1].color = ""
    gui = BridgeGUI(config, lang="en")
    gui.root.withdraw()
    try:
        assert config.mappings[1].color == action_color(1)
        assert config.outputs[1].color == action_color(1)
        assert gui.curves["input"].colors["idle"] == action_color(1)
        assert gui.curves["output"].colors["yaw_left"] == action_color(1)
        assert gui.dot_listboxes["input"].itemcget(1, "foreground") == action_color(1)
        assert gui.dot_listboxes["output"].itemcget(1, "foreground") == action_color(1)
        assert gui.listboxes["input"].itemcget(1, "foreground") == action_color(1)
        assert gui.listboxes["output"].itemcget(1, "foreground") == action_color(1)
    finally:
        gui.root.destroy()


def test_start_button_is_primary_and_switches_to_stop(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    try:
        assert gui.start_button.itemcget(gui.start_button.shape, "fill") == ACCENT
        gui.bridge_running = True
        gui.bridge_stop_event = threading.Event()
        gui._refresh_start_button()
        assert gui.start_button.itemcget(gui.start_button.label, "text") == "Stop bridge"
        assert gui.start_button.itemcget(gui.start_button.shape, "fill") == "#b84a4a"
        gui._stop_bridge()
        assert gui.bridge_stop_event.is_set()
        assert gui.start_button.itemcget(gui.start_button.label, "text") == "Stopping"
        gui._bridge_stopped()
        assert gui.bridge_running is False
        assert gui.start_button.itemcget(gui.start_button.label, "text") == "Start bridge"
        assert gui.start_button.itemcget(gui.start_button.shape, "fill") == ACCENT
    finally:
        gui.root.destroy()


def test_input_inline_edit_uses_ime_entry_without_panel_focus_steal(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    gui = BridgeGUI(default_config(), lang="ch")
    gui.root.withdraw()
    gui.root.update_idletasks()
    try:
        assert gui.listboxes["input"].bind("<Button-1>") == ""
        listbox = gui.listboxes["input"]
        bbox = listbox.bbox(0)
        assert bbox is not None
        event = tk.Event()
        event.y = bbox[1] + bbox[3] // 2
        assert gui._request_name_edit("input", event) == "break"
        assert gui._inline_editor is None
        gui.root.update_idletasks()
        editor = gui._inline_editor
        assert isinstance(editor, tk.Entry)
        assert editor.cget("foreground") == TEXT
        assert editor.master is listbox.master
        assert editor.winfo_height() > bbox[3]
        assert abs(editor.winfo_width() - listbox.winfo_width()) <= 4
        editor.delete(0, tk.END)
        editor.insert(0, "前进信号")
        gui._commit_inline_edit(editor)
        assert gui.config.mappings[0].signal == "前进信号"
    finally:
        gui.root.destroy()


def test_output_action_dropdown_and_direct_row_add(monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    config = default_config()
    config.mappings[1].signal = "backward"
    config.mappings[1].name = "backward"
    config.mappings[1].input_value = "backward"
    gui = BridgeGUI(config, lang="en")
    gui.root.withdraw()
    gui.root.update_idletasks()
    try:
        listbox = gui.listboxes["output"]
        bbox = listbox.bbox(0)
        assert bbox is not None
        event = tk.Event()
        event.y = bbox[1] + bbox[3] // 2
        assert gui._request_name_edit("output", event) == "break"
        gui.root.update_idletasks()
        selector = gui._inline_editor
        assert isinstance(selector, ttk.Combobox)
        assert selector.master is listbox.master
        assert tuple(selector.cget("values")) == tuple(
            mapping.signal for mapping in gui.config.mappings
        )
        assert selector.winfo_height() > bbox[3]
        assert abs(selector.winfo_width() - listbox.winfo_width()) <= 4
        selector.set("backward")
        monkeypatch.setattr(gui, "_focus_path", lambda: f"{selector}.popdown.f.l")
        gui._commit_if_focus_left(selector)
        assert gui._inline_editor is selector
        assert gui.config.outputs[0].signal == "forward"
        monkeypatch.setattr(gui, "_focus_path", lambda: "")
        gui._commit_if_focus_left(selector)
        assert gui.config.outputs[0].signal == "backward"
        assert gui.config.outputs[0].action == "body_velocity_x"
        assert gui.config.outputs[0].value == -0.5

        before = len(gui.config.outputs)
        gui._add("output")
        gui.root.update_idletasks()
        assert len(gui.config.outputs) == before + 1
        assert isinstance(gui._inline_editor, ttk.Combobox)
    finally:
        gui.root.destroy()


def test_output_protocol_picker_updates_catalog_and_matching_outputs(tmp_path, monkeypatch):
    monkeypatch.setattr("bci_control_signal.sm_bridge.gui.discover_lsl_streams", lambda: [])
    protocol_path = tmp_path / "custom_protocol.json"
    protocol_path.write_text(
        json.dumps(
            {
                "stream_name": "Custom Control",
                "stream_type": "BCIControlSignal",
                "mappings": {
                    "w": {
                        "signal": "forward",
                        "action": "custom_forward_rate",
                        "value": 0.25,
                    },
                    "Left": {
                        "signal": "yaw_left",
                        "action": "custom_yaw_rate",
                        "value": -0.4,
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "bci_control_signal.sm_bridge.gui.filedialog.askopenfilename",
        lambda **_kwargs: str(protocol_path),
    )
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()
    try:
        gui._choose_output_protocol()
        assert gui.config.output_protocol_path == str(protocol_path)
        assert gui.output_protocol_catalog == {
            "forward": ("custom_forward_rate", 0.25),
            "yaw_left": ("custom_yaw_rate", -0.4),
        }
        assert gui.config.outputs[0].action == "custom_forward_rate"
        assert gui.config.outputs[0].value == 0.25
        assert gui.protocol_button.cget("text") == "Output protocol: custom_protocol.json"
    finally:
        gui.root.destroy()


def test_input_icon_tabs_and_output_configuration_panel(monkeypatch):
    monkeypatch.setattr(
        "bci_control_signal.sm_bridge.gui.discover_lsl_streams",
        lambda: [
            {
                "name": "decoder",
                "type": "BCIClassificationResult",
                "source_id": "source-1",
                "channels": "4",
                "nominal_srate": "20.0",
            }
        ],
    )
    gui = BridgeGUI(default_config(), lang="en")
    gui.root.withdraw()

    def descendants(widget):
        result = []
        for child in widget.winfo_children():
            result.append(child)
            result.extend(descendants(child))
        return result

    observed = {}

    def inspect_input_dialog():
        dialog = next(
            child for child in gui.root.winfo_children() if isinstance(child, tk.Toplevel)
        )
        widgets = descendants(dialog)
        buttons = [widget for widget in widgets if isinstance(widget, FlatTextButton)]
        tabs = [widget for widget in widgets if isinstance(widget, IconTabButton)]
        labels = [widget for widget in widgets if isinstance(widget, tk.Label)]
        lsl_tab = next(tab for tab in tabs if tab.icon == "lsl")
        keyboard_tab = next(tab for tab in tabs if tab.icon == "keyboard")
        lsl_frame = next(
            label.master for label in labels if label.cget("text") == "Select current LSL stream"
        )
        keyboard_frame = next(
            label.master
            for label in labels
            if label.cget("text") == "Click, then press the key to bind"
        )
        observed["input_tabs"] = (lsl_tab.icon, keyboard_tab.icon)
        observed["lsl_icon_before"] = lsl_tab.type(lsl_tab.icon_item)
        observed["lsl_before"] = lsl_frame.winfo_manager()
        keyboard_tab.invoke()
        observed["keyboard_icon_after"] = keyboard_tab.type(keyboard_tab.icon_item)
        observed["keyboard_active"] = keyboard_tab.active
        observed["lsl_after"] = lsl_frame.winfo_manager()
        observed["keyboard_after"] = keyboard_frame.winfo_manager()
        for _index in range(5):
            lsl_tab.invoke()
            keyboard_tab.invoke()
        dialog.update_idletasks()
        observed["tabs_stay_managed"] = (
            lsl_frame.winfo_manager(),
            keyboard_frame.winfo_manager(),
        )
        observed["input_color"] = any(
            button.cget("text") == "●" and button.cget("foreground") == gui.config.mappings[0].color
            for button in buttons
        )
        observed["rounded_content"] = any(
            isinstance(widget, RoundedPanel) and widget.radius == 18 for widget in widgets
        )
        observed["translated_resolve"] = any(
            label.cget("text") == "Resolve LSL by" for label in labels
        )
        stream_menu = next(
            widget
            for widget in widgets
            if isinstance(widget, tk.Menubutton) and hasattr(widget, "tooltip")
        )
        observed["stream_tooltip"] = stream_menu.tooltip.text()
        refresh = next(button for button in buttons if button.cget("text") == "Refresh LSL streams")
        observed["refresh_is_flat"] = refresh.cget("background") == refresh.master.cget(
            "background"
        )
        observed["input_flat_commands"] = {"Refresh LSL streams", "Cancel", "Apply"}.issubset(
            {button.cget("text") for button in buttons}
        )
        dialog.destroy()

    gui.root.after(10, inspect_input_dialog)
    gui._configure_input(0)
    assert observed == {
        "input_tabs": ("lsl", "keyboard"),
        "lsl_icon_before": "image",
        "lsl_before": "grid",
        "keyboard_icon_after": "image",
        "keyboard_active": True,
        "lsl_after": "grid",
        "keyboard_after": "grid",
        "tabs_stay_managed": ("grid", "grid"),
        "input_color": True,
        "rounded_content": True,
        "translated_resolve": True,
        "stream_tooltip": (
            "name: decoder\n"
            "type: BCIClassificationResult\n"
            "source_id: source-1\n"
            "channels: 4\n"
            "nominal_srate: 20.0 Hz"
        ),
        "refresh_is_flat": True,
        "input_flat_commands": True,
    }

    def inspect_output_dialog():
        dialog = next(
            child for child in gui.root.winfo_children() if isinstance(child, tk.Toplevel)
        )
        widgets = descendants(dialog)
        texts = {widget.cget("text") for widget in widgets if "text" in widget.keys()}
        observed["output_fields"] = {
            "Protocol action",
            "Output value",
            "Curve color",
        }.issubset(texts)
        observed["output_has_enabled"] = "Enable output" in texts
        observed["output_color"] = any(
            button.cget("text") == "●" and button.cget("foreground") == gui.config.outputs[0].color
            for button in widgets
            if isinstance(button, FlatTextButton)
        )
        observed["output_flat_commands"] = {"Cancel", "Apply"}.issubset(
            {button.cget("text") for button in widgets if isinstance(button, FlatTextButton)}
        )
        action_menu = next(widget for widget in widgets if isinstance(widget, tk.Menubutton))
        menu = action_menu["menu"]
        observed["protocol_actions"] = {
            menu.entrycget(index, "label") for index in range(menu.index("end") + 1)
        }
        dialog.destroy()

    gui.root.after(10, inspect_output_dialog)
    gui._configure_output(0)
    assert observed["output_fields"] is True
    assert observed["output_has_enabled"] is False
    assert observed["output_color"] is True
    assert observed["output_flat_commands"] is True
    assert observed["protocol_actions"] == {
        "body_velocity_x",
        "body_velocity_y",
        "flight_land",
        "flight_takeoff",
        "system_reset",
        "vertical_velocity",
        "yaw_rate",
    }
    gui.root.destroy()
