import json
from pathlib import Path

import numpy as np

import bci_control_signal
from bci_control_signal.keyboard.fence_estimate import parse_fence_estimate
from bci_control_signal.keyboard.keyboard_lsl import (
    adjust_3d_fence_edge,
    command_integrated_to_display_xy,
    confirm_control_event,
    display_to_world_xy,
    fence_3d_edges,
    fence_controls_available,
    initial_fence_bounds,
    localization_to_display_xy,
    localization_to_world_xy,
    matching_takeoff_preflights,
    missing_takeoff_runtimes,
    mission_pad_actual_position,
    pick_3d_fence_edge,
    position_to_display_xy,
    project_fence_3d,
    select_fence_position,
    world_to_display_xy,
)
from bci_control_signal.keyboard.runtime import RuntimeHeartbeat
from bci_control_signal.keyboard.state import SignalEvent, SignalState


def test_initial_xy_fence_defaults_to_half_metre_each_side() -> None:
    fence = initial_fence_bounds(2.0)

    assert fence["x_min"] == -0.5
    assert fence["x_max"] == 0.5
    assert fence["y_min"] == -0.5
    assert fence["y_max"] == 0.5
    assert fence["limit_radius_m"] == 2.0


def test_fence_controls_are_disabled_only_for_explicit_none_mode() -> None:
    assert fence_controls_available("none") is False
    assert fence_controls_available("location") is True
    assert fence_controls_available("floor-pad") is True
    assert fence_controls_available(None) is True


def test_grounded_takeoff_requires_explicit_human_confirmation() -> None:
    event = SignalEvent("takeoff", "takeoff", "start", 1.0, 1.0)
    confirmations = []

    accepted = confirm_control_event(
        event,
        runtime_flight_state="grounded",
        confirm_takeoff=lambda: confirmations.append(True) or False,
    )

    assert accepted is False
    assert confirmations == [True]


def test_airborne_q_position_lock_does_not_show_takeoff_confirmation() -> None:
    event = SignalEvent("takeoff", "takeoff", "start", 1.0, 1.0)
    confirmations = []

    accepted = confirm_control_event(
        event,
        runtime_flight_state="airborne",
        confirm_takeoff=lambda: confirmations.append(True) or False,
    )

    assert accepted is True
    assert confirmations == []


def _heartbeat(runtime_id: str, preflight: dict) -> RuntimeHeartbeat:
    return RuntimeHeartbeat(runtime_id, 1, None, None, "ready", preflight=preflight)


def test_takeoff_preflights_require_each_expected_runtime_challenge() -> None:
    real = {"status": "passed", "sequence": 7, "request_id": "real-request"}
    sim = {"status": "passed", "sequence": 7, "request_id": "sim-request"}

    partial, failed = matching_takeoff_preflights(
        (_heartbeat("real-runtime", real),),
        {"real-runtime", "sim-runtime"},
        7,
    )
    complete, failed_complete = matching_takeoff_preflights(
        (_heartbeat("real-runtime", real), _heartbeat("sim-runtime", sim)),
        {"real-runtime", "sim-runtime"},
        7,
    )

    assert partial == {"real-runtime": real}
    assert failed is False
    assert complete == {"real-runtime": real, "sim-runtime": sim}
    assert failed_complete is False


def test_takeoff_preflight_failure_aborts_the_synchronized_transaction() -> None:
    failed_preflight = {"status": "failed", "sequence": 7, "reason": "not ready"}

    passed, failed = matching_takeoff_preflights(
        (_heartbeat("sim-runtime", failed_preflight),),
        {"sim-runtime"},
        7,
    )

    assert passed == {}
    assert failed is True


def test_takeoff_preflight_detects_an_expected_runtime_that_went_offline() -> None:
    live = (_heartbeat("real-runtime", {"status": "passed", "sequence": 7}),)

    assert missing_takeoff_runtimes(live, {"real-runtime", "sim-runtime"}) == {"sim-runtime"}


def test_display_xy_rotation_matches_requested_wasd_axes() -> None:
    # Existing operation directions at zero yaw are body +X, +Y, -X, -Y.
    assert world_to_display_xy(1.0, 0.0) == (0.0, 1.0)  # W -> displayed +Y
    assert world_to_display_xy(0.0, 1.0) == (-1.0, 0.0)  # A -> displayed -X
    assert world_to_display_xy(-1.0, 0.0) == (0.0, -1.0)  # S -> displayed -Y
    assert world_to_display_xy(0.0, -1.0) == (1.0, 0.0)  # D -> displayed +X


def test_command_integrated_display_matches_wasd_vectors() -> None:
    # All session-local position sources share this operational frame.
    assert command_integrated_to_display_xy(1.0, 0.0) == (0.0, 1.0)  # W
    assert command_integrated_to_display_xy(0.0, -1.0) == (1.0, 0.0)  # A
    assert command_integrated_to_display_xy(-1.0, 0.0) == (0.0, -1.0)  # S
    assert command_integrated_to_display_xy(0.0, 1.0) == (-1.0, 0.0)  # D


def test_display_xy_rotation_is_invertible() -> None:
    world = (0.37, -0.62)
    displayed = world_to_display_xy(*world)
    np.testing.assert_allclose(display_to_world_xy(*displayed), world)


def test_uncalibrated_localization_xy_uses_the_command_session_display_axes() -> None:
    assert localization_to_display_xy(1.0, 0.0) == (0.0, 1.0)
    assert localization_to_display_xy(0.0, 1.0) == (-1.0, 0.0)
    assert localization_to_display_xy(-1.0, 0.0) == (0.0, -1.0)
    assert localization_to_display_xy(0.0, -1.0) == (1.0, 0.0)
    assert localization_to_world_xy(0.35, -0.6) == (0.35, -0.6)


def test_mission_pad_display_flips_only_the_displayed_x_axis() -> None:
    point = (0.35, -0.6)

    assert localization_to_world_xy(*point, "mission_pad") == (0.35, 0.6)
    assert position_to_display_xy(*point, "mission_pad") == (-0.6, 0.35)


def test_visual_display_trusts_the_real_bridge_coordinate_signs() -> None:
    point = (0.35, -0.6)

    assert localization_to_world_xy(*point, "visual_slam") == point
    assert position_to_display_xy(*point, "visual_slam") == (0.6, 0.35)


def test_fallback_position_display_keeps_command_session_axes() -> None:
    point = (0.35, -0.6)

    assert position_to_display_xy(*point, "visual_initializing_command_prediction") == (
        0.6,
        0.35,
    )
    assert position_to_display_xy(*point, "visual_rebuilding_command_prediction") == (
        0.6,
        0.35,
    )
    assert position_to_display_xy(*point, "command_integrated") == (0.6, 0.35)
    assert position_to_display_xy(*point, "uwb_kalman") == (0.6, 0.35)


def test_actual_position_uses_mission_pad_even_when_visual_owns_fence() -> None:
    estimate = parse_fence_estimate(
        '{"position":[0.4,-0.2,0.84],"source":"visual_slam",'
        '"visual_position":[0.4,-0.2,0.84],"mission_pad_enabled":true,'
        '"mission_pad_position":[0.1,0.3,0.8]}'
    )

    assert estimate is not None
    assert mission_pad_actual_position(estimate) == (0.1, 0.3, 0.8)


def test_fence_position_prioritizes_visual_then_mission_pad_then_integration() -> None:
    visual = [0.4, 0.5, 0.8]
    mission_pad = [0.1, 0.2, 0.7]
    integrated = [0.9, 1.0, 0.6]

    assert select_fence_position(visual, mission_pad, integrated) == (
        visual,
        "visual_slam",
    )
    assert select_fence_position(None, mission_pad, integrated) == (
        mission_pad,
        "mission_pad",
    )
    assert select_fence_position(None, None, integrated) == (
        integrated,
        "command_integrated",
    )
    assert select_fence_position(visual, mission_pad, integrated, "visual_slam_unavailable") == (
        None,
        None,
    )


def test_3d_projection_uses_the_same_operational_xy_frame_as_2d() -> None:
    point = (0.4, -0.7, 0.8)
    display_x, display_y = world_to_display_xy(*point[:2])
    display_y *= -1.0
    angle = np.deg2rad(35.0)
    expected = (
        210.0 + (display_x * np.cos(angle) - display_y * np.sin(angle)) * 120.0,
        320.0
        + (display_x * np.sin(angle) + display_y * np.cos(angle)) * 0.45 * 120.0
        - point[2] * 120.0,
    )

    np.testing.assert_allclose(project_fence_3d(*point), expected)


def test_3d_edge_pick_requires_pointer_to_be_near_a_visible_edge() -> None:
    fence = {
        "x_min": -1.0,
        "x_max": 1.0,
        "y_min": -1.0,
        "y_max": 1.0,
        "z_min": 0.15,
        "z_max": 1.5,
    }
    edges = fence_3d_edges(fence)
    start, end, handles, _visible = next(edge for edge in edges if edge[3])
    midpoint = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)

    assert pick_3d_fence_edge(edges, *midpoint) == handles
    assert pick_3d_fence_edge(edges, 5.0, 410.0) is None


def test_3d_default_occluded_corner_is_positive_xy_ground_corner() -> None:
    fence = {
        "x_min": -1.0,
        "x_max": 1.0,
        "y_min": -1.0,
        "y_max": 1.0,
        "z_min": 0.15,
        "z_max": 1.5,
    }
    hidden_handles = {
        handles for _start, _end, handles, visible in fence_3d_edges(fence) if not visible
    }

    assert hidden_handles == {
        ("x_max", "z_min"),
        ("y_max", "z_min"),
        ("x_max", "y_max"),
    }


def test_3d_fence_edge_drag_uses_current_view_projection_for_both_bounds() -> None:
    assert project_fence_3d(0.0, 0.0, 1.0)[1] < project_fence_3d(0.0, 0.0, 0.0)[1]
    fence = {
        "x_min": -1.0,
        "x_max": 1.0,
        "y_min": -1.0,
        "y_max": 1.0,
        "z_min": 0.15,
        "z_max": 1.5,
    }
    azimuth = 71.0
    before = project_fence_3d(fence["x_max"], 0.0, fence["z_max"], azimuth_deg=azimuth)
    after = project_fence_3d(
        fence["x_max"] + 0.2,
        0.0,
        fence["z_max"] - 0.1,
        azimuth_deg=azimuth,
    )

    adjust_3d_fence_edge(
        fence,
        ("x_max", "z_max"),
        after[0] - before[0],
        after[1] - before[1],
        azimuth_deg=azimuth,
    )

    np.testing.assert_allclose([fence["x_max"], fence["z_max"]], [1.2, 1.4])


def test_3d_fence_drag_is_clamped_to_xyz_envelope() -> None:
    fence = {
        "x_min": -1.0,
        "x_max": 1.0,
        "y_min": -1.0,
        "y_max": 1.0,
        "z_min": 0.15,
        "z_max": 1.5,
    }
    before = project_fence_3d(fence["x_max"], 0.0, fence["z_max"])
    after = project_fence_3d(8.0, 0.0, 8.0)

    adjust_3d_fence_edge(
        fence,
        ("x_max", "z_max"),
        after[0] - before[0],
        after[1] - before[1],
        limit_radius=2.0,
    )

    assert fence["x_max"] == 2.0
    assert fence["z_max"] == 4.0


def test_quadrotor_operation_mapping_remains_unchanged() -> None:
    

    path = Path(bci_control_signal.__file__).resolve().parent / "keyboard" / "tasks" / "quadrotor_hover.json"
    mapping = json.loads(path.read_text(encoding="utf-8"))["mappings"]

    assert mapping["w"] == {
        "signal": "forward",
        "action": "body_velocity_x",
        "value": 0.5,
    }
    assert mapping["a"] == {
        "signal": "left",
        "action": "body_velocity_y",
        "value": -0.5,
    }
    assert mapping["s"] == {
        "signal": "backward",
        "action": "body_velocity_x",
        "value": -0.5,
    }
    assert mapping["d"] == {
        "signal": "right",
        "action": "body_velocity_y",
        "value": 0.5,
    }
    assert mapping["Left"] == {
        "signal": "yaw_left",
        "action": "yaw_rate",
        "value": -0.8,
    }
    assert mapping["Right"] == {
        "signal": "yaw_right",
        "action": "yaw_rate",
        "value": 0.8,
    }


def test_reset_mapping_is_a_one_shot_signal() -> None:
    

    path = Path(bci_control_signal.__file__).resolve().parent / "keyboard" / "tasks" / "quadrotor_hover.json"
    mapping = json.loads(path.read_text(encoding="utf-8"))["mappings"]
    state = SignalState(mapping, clock=lambda: 1.0)

    event = state.key_down("r")

    assert event is not None
    assert event.signal == "reset"
    assert event.action == "system_reset"
    assert event.phase == "start"
    assert state.active == ()
    assert state.key_up("r") is None
