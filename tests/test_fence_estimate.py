import numpy as np

from bci_control_signal.keyboard.fence_estimate import encode_fence_estimate, parse_fence_estimate
from bci_control_signal.keyboard.keyboard_lsl import mission_pad_status_text


def test_fence_estimate_round_trip_preserves_authoritative_position() -> None:
    payload = encode_fence_estimate(
        {
            "fence_position": np.asarray([0.12, -0.34, 0.56]),
            "localization_source": "velocity_integrated",
        }
    )

    estimate = parse_fence_estimate(payload)

    assert estimate is not None
    assert estimate.position == (0.12, -0.34, 0.56)
    assert estimate.source == "velocity_integrated"


def test_fence_estimate_carries_visual_position_without_replacing_fence_position() -> None:
    payload = encode_fence_estimate(
        {
            "fence_position": np.asarray([0.12, -0.34, 0.56]),
            "visual_position": np.asarray([2.0, 3.0, 0.7]),
            "visual_frame_count": np.asarray([42]),
            "visual_update_rate_hz": np.asarray([20.0]),
            "localization_source": "command_integrated",
        }
    )

    estimate = parse_fence_estimate(payload)

    assert estimate is not None
    assert estimate.position == (0.12, -0.34, 0.56)
    assert estimate.visual_position == (2.0, 3.0, 0.7)
    assert estimate.visual_frame_count == 42
    assert estimate.visual_update_rate_hz == 20.0


def test_fence_estimate_keeps_mission_pad_actual_separate_from_visual_fence() -> None:
    estimate = parse_fence_estimate(
        '{"position":[0.4,-0.2,0.84],"source":"visual_slam",'
        '"visual_position":[0.4,-0.2,0.84],"mission_pad_enabled":true,'
        '"mission_pad_position":[0.1,0.3,0.8]}'
    )

    assert estimate is not None
    assert estimate.position == (0.4, -0.2, 0.84)
    assert estimate.visual_position == (0.4, -0.2, 0.84)
    assert estimate.mission_pad_position == (0.1, 0.3, 0.8)
    assert estimate.mission_pad_enabled is True


def test_mission_pad_status_packet_can_omit_position() -> None:
    estimate = parse_fence_estimate(
        '{"position":null,"source":"mission_pad_unavailable","mission_pad_enabled":true}'
    )

    assert estimate is not None
    assert estimate.position is None
    assert estimate.source == "mission_pad_unavailable"
    assert estimate.mission_pad_enabled is True


def test_fence_estimate_carries_uwb_xyz_quality_and_truth_diagnostic() -> None:
    payload = encode_fence_estimate(
        {
            "fence_position": np.asarray([0.1, -0.2, 0.7]),
            "localization_source": "uwb",
            "uwb_position": np.asarray([0.1, -0.2, 0.7]),
            "uwb_raw_position": np.asarray([0.12, -0.18, 0.73]),
            "uwb_sample_count": np.asarray([12]),
            "uwb_update_rate_hz": np.asarray([20.0]),
            "uwb_residual_rms_m": np.asarray([0.018]),
            "uwb_filter_rejection_count": np.asarray([2]),
            "uwb_fix_rejection_count": np.asarray([3]),
            "uwb_fix_quality_reason": "geometry",
            "uwb_fix_geometry_condition": np.asarray([376.5]),
            "uwb_line_of_sight_count": np.asarray([3]),
            "uwb_last_measurement_count": np.asarray([5]),
            "uwb_measurement_count": np.asarray([5]),
            "uwb_anchor_calibration_dirty": np.asarray([True]),
            "localization_trusted_for_control": np.asarray([False]),
            "manual_control_after_localization_loss": np.asarray([True]),
            "localization_safety_alert": {
                "reason": "fence_recovery_no_progress",
                "observed_progress_m": 0.0,
            },
            "position": np.asarray([0.09, -0.19, 0.69]),
            "mission_pad_enabled": np.asarray([False]),
        }
    )

    estimate = parse_fence_estimate(payload)

    assert estimate is not None
    assert estimate.uwb_position == (0.1, -0.2, 0.7)
    assert estimate.uwb_raw_position == (0.12, -0.18, 0.73)
    assert estimate.uwb_sample_count == 12
    assert estimate.uwb_update_rate_hz == 20.0
    assert estimate.uwb_residual_rms_m == 0.018
    assert estimate.uwb_filter_rejection_count == 2
    assert estimate.uwb_fix_rejection_count == 3
    assert estimate.uwb_fix_quality_reason == "geometry"
    assert estimate.uwb_fix_geometry_condition == 376.5
    assert estimate.uwb_line_of_sight_count == 3
    assert estimate.uwb_last_measurement_count == 5
    assert estimate.uwb_measurement_count == 5
    assert estimate.uwb_anchor_calibration_dirty is True
    assert estimate.localization_trusted_for_control is False
    assert estimate.manual_control_after_localization_loss is True
    assert estimate.localization_safety_alert == {
        "reason": "fence_recovery_no_progress",
        "observed_progress_m": 0.0,
    }
    assert estimate.truth_position == (0.09, -0.19, 0.69)


def test_mission_pad_status_text_is_hidden_for_non_mission_pad_sessions() -> None:
    assert mission_pad_status_text(False, "command_integrated", "ready") is None
    assert mission_pad_status_text(True, "mission_pad_unavailable", "ready") == (
        "Mission Pad：等待定位"
    )
    assert mission_pad_status_text(True, "mission_pad_unavailable", "flying") == (
        "Mission Pad：定位不可用"
    )
    assert mission_pad_status_text(True, "mission_pad", "flying") == "Mission Pad：已锁定"
