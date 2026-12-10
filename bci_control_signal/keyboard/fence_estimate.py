"""LSL transport for the simulator's authoritative electronic-fence estimate."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from bci_control_signal.keyboard.endpoint_source import LSLEndpointSource

STREAM_NAME = "BCI Quadrotor Fence Estimate"
STREAM_TYPE = "BCIControlFenceEstimate"


@dataclass(frozen=True)
class FenceEstimate:
    position: tuple[float, float, float] | None
    source: str
    visual_position: tuple[float, float, float] | None = None
    visual_frame_count: int | None = None
    visual_update_rate_hz: float | None = None
    mission_pad_enabled: bool = False
    mission_pad_position: tuple[float, float, float] | None = None
    uwb_position: tuple[float, float, float] | None = None
    uwb_raw_position: tuple[float, float, float] | None = None
    uwb_sample_count: int | None = None
    uwb_update_rate_hz: float | None = None
    uwb_residual_rms_m: float | None = None
    uwb_filter_rejection_count: int | None = None
    uwb_fix_rejection_count: int | None = None
    uwb_fix_quality_reason: str | None = None
    uwb_position_quality: str | None = None
    uwb_fix_geometry_condition: float | None = None
    uwb_line_of_sight_count: int | None = None
    uwb_last_measurement_count: int | None = None
    uwb_measurement_count: int | None = None
    uwb_anchor_calibration_dirty: bool = False
    localization_trusted_for_control: bool = True
    manual_control_after_localization_loss: bool = False
    localization_safety_alert: dict[str, Any] | None = None
    truth_position: tuple[float, float, float] | None = None


def encode_fence_estimate(observation: Mapping[str, object]) -> str:
    position = tuple(float(value) for value in observation["fence_position"])
    if len(position) != 3:
        raise ValueError("fence_position must contain three values")
    source = str(observation["localization_source"])
    payload: dict[str, object] = {"position": position, "source": source}
    raw_visual = observation.get("visual_position")
    if raw_visual is not None:
        visual = tuple(float(value) for value in raw_visual)
        if len(visual) == 3 and all(np.isfinite(value) for value in visual):
            payload["visual_position"] = visual
    raw_mission_pad = observation.get("mission_pad_position")
    if raw_mission_pad is not None:
        mission_pad = tuple(float(value) for value in raw_mission_pad)
        if len(mission_pad) == 3 and all(np.isfinite(value) for value in mission_pad):
            payload["mission_pad_position"] = mission_pad
    if observation.get("visual_frame_count") is not None:
        payload["visual_frame_count"] = int(tuple(observation["visual_frame_count"])[0])
    if observation.get("visual_update_rate_hz") is not None:
        payload["visual_update_rate_hz"] = float(tuple(observation["visual_update_rate_hz"])[0])
    raw_uwb = observation.get("uwb_position")
    if raw_uwb is not None:
        uwb = tuple(float(value) for value in raw_uwb)
        if len(uwb) == 3 and all(np.isfinite(value) for value in uwb):
            payload["uwb_position"] = uwb
    raw_uwb_unfiltered = observation.get("uwb_raw_position")
    if raw_uwb_unfiltered is not None:
        unfiltered = tuple(float(value) for value in raw_uwb_unfiltered)
        if len(unfiltered) == 3 and all(np.isfinite(value) for value in unfiltered):
            payload["uwb_raw_position"] = unfiltered
    for key in ("uwb_sample_count", "uwb_update_rate_hz", "uwb_residual_rms_m"):
        raw_value = observation.get(key)
        if raw_value is None:
            continue
        scalar = tuple(raw_value)[0]
        if np.isfinite(scalar):
            payload[key] = int(scalar) if key == "uwb_sample_count" else float(scalar)
    raw_rejections = observation.get("uwb_filter_rejection_count")
    if raw_rejections is not None:
        payload["uwb_filter_rejection_count"] = int(tuple(raw_rejections)[0])
    raw_fix_rejections = observation.get("uwb_fix_rejection_count")
    if raw_fix_rejections is not None:
        payload["uwb_fix_rejection_count"] = int(tuple(raw_fix_rejections)[0])
    raw_fix_reason = observation.get("uwb_fix_quality_reason")
    if raw_fix_reason is not None:
        payload["uwb_fix_quality_reason"] = str(raw_fix_reason)
    raw_position_quality = observation.get("uwb_position_quality")
    if raw_position_quality is not None:
        payload["uwb_position_quality"] = str(raw_position_quality)
    for key in (
        "uwb_line_of_sight_count",
        "uwb_last_measurement_count",
        "uwb_measurement_count",
    ):
        raw_count = observation.get(key)
        if raw_count is not None:
            payload[key] = int(tuple(raw_count)[0])
    raw_geometry_condition = observation.get("uwb_fix_geometry_condition")
    if raw_geometry_condition is not None:
        geometry_condition = float(tuple(raw_geometry_condition)[0])
        if np.isfinite(geometry_condition):
            payload["uwb_fix_geometry_condition"] = geometry_condition
    payload["uwb_anchor_calibration_dirty"] = bool(
        tuple(observation.get("uwb_anchor_calibration_dirty", (False,)))[0]
    )
    payload["localization_trusted_for_control"] = bool(
        tuple(observation.get("localization_trusted_for_control", (True,)))[0]
    )
    payload["manual_control_after_localization_loss"] = bool(
        tuple(observation.get("manual_control_after_localization_loss", (False,)))[0]
    )
    raw_alert = observation.get("localization_safety_alert")
    if isinstance(raw_alert, Mapping) and raw_alert:
        payload["localization_safety_alert"] = dict(raw_alert)
    raw_truth = observation.get("position")
    if raw_truth is not None:
        truth = tuple(float(value) for value in raw_truth)
        if len(truth) == 3 and all(np.isfinite(value) for value in truth):
            payload["truth_position"] = truth
    payload["mission_pad_enabled"] = bool(
        tuple(observation.get("mission_pad_enabled", (False,)))[0]
    )
    return json.dumps(payload, separators=(",", ":"))


def parse_fence_estimate(payload: str) -> FenceEstimate | None:
    try:
        value = json.loads(payload)
        if not isinstance(value, Mapping):
            return None
        raw_position = value.get("position")
        position = None if raw_position is None else tuple(float(item) for item in raw_position)
        source = str(value["source"])
        raw_visual = value.get("visual_position")
        visual = tuple(float(item) for item in raw_visual) if raw_visual is not None else None
        raw_mission_pad = value.get("mission_pad_position")
        mission_pad = (
            tuple(float(item) for item in raw_mission_pad) if raw_mission_pad is not None else None
        )
        frame_count = value.get("visual_frame_count")
        update_rate = value.get("visual_update_rate_hz")
        frame_count = None if frame_count is None else int(frame_count)
        update_rate = None if update_rate is None else float(update_rate)
        raw_uwb = value.get("uwb_position")
        uwb = tuple(float(item) for item in raw_uwb) if raw_uwb is not None else None
        raw_uwb_unfiltered = value.get("uwb_raw_position")
        uwb_unfiltered = (
            tuple(float(item) for item in raw_uwb_unfiltered)
            if raw_uwb_unfiltered is not None
            else None
        )
        uwb_sample_count = value.get("uwb_sample_count")
        uwb_sample_count = None if uwb_sample_count is None else int(uwb_sample_count)
        uwb_update_rate = value.get("uwb_update_rate_hz")
        uwb_update_rate = None if uwb_update_rate is None else float(uwb_update_rate)
        uwb_residual = value.get("uwb_residual_rms_m")
        uwb_residual = None if uwb_residual is None else float(uwb_residual)
        filter_rejections = value.get("uwb_filter_rejection_count")
        filter_rejections = None if filter_rejections is None else int(filter_rejections)
        fix_rejections = value.get("uwb_fix_rejection_count")
        fix_rejections = None if fix_rejections is None else int(fix_rejections)
        fix_quality_reason = value.get("uwb_fix_quality_reason")
        fix_quality_reason = None if fix_quality_reason is None else str(fix_quality_reason)
        position_quality = value.get("uwb_position_quality")
        position_quality = None if position_quality is None else str(position_quality)
        line_of_sight_count = value.get("uwb_line_of_sight_count")
        line_of_sight_count = None if line_of_sight_count is None else int(line_of_sight_count)
        last_measurement_count = value.get("uwb_last_measurement_count")
        last_measurement_count = (
            None if last_measurement_count is None else int(last_measurement_count)
        )
        measurement_count = value.get("uwb_measurement_count")
        measurement_count = None if measurement_count is None else int(measurement_count)
        geometry_condition = value.get("uwb_fix_geometry_condition")
        geometry_condition = None if geometry_condition is None else float(geometry_condition)
        calibration_dirty = bool(value.get("uwb_anchor_calibration_dirty", False))
        localization_trusted = bool(value.get("localization_trusted_for_control", True))
        manual_control = bool(value.get("manual_control_after_localization_loss", False))
        raw_alert = value.get("localization_safety_alert")
        localization_alert = dict(raw_alert) if isinstance(raw_alert, Mapping) else None
        raw_truth = value.get("truth_position")
        truth = tuple(float(item) for item in raw_truth) if raw_truth is not None else None
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if visual is not None and (len(visual) != 3 or not all(np.isfinite(value) for value in visual)):
        visual = None
    if mission_pad is not None and (
        len(mission_pad) != 3 or not all(np.isfinite(value) for value in mission_pad)
    ):
        mission_pad = None
    if uwb is not None and (len(uwb) != 3 or not all(np.isfinite(item) for item in uwb)):
        uwb = None
    if uwb_unfiltered is not None and (
        len(uwb_unfiltered) != 3 or not all(np.isfinite(item) for item in uwb_unfiltered)
    ):
        uwb_unfiltered = None
    if truth is not None and (len(truth) != 3 or not all(np.isfinite(item) for item in truth)):
        truth = None
    return (
        FenceEstimate(
            position=position,
            source=source,
            visual_position=visual,
            visual_frame_count=frame_count,
            visual_update_rate_hz=update_rate,
            mission_pad_enabled=bool(value.get("mission_pad_enabled", False)),
            mission_pad_position=mission_pad,
            uwb_position=uwb,
            uwb_raw_position=uwb_unfiltered,
            uwb_sample_count=uwb_sample_count,
            uwb_update_rate_hz=uwb_update_rate,
            uwb_residual_rms_m=uwb_residual,
            uwb_filter_rejection_count=filter_rejections,
            uwb_fix_rejection_count=fix_rejections,
            uwb_fix_quality_reason=fix_quality_reason,
            uwb_position_quality=position_quality,
            uwb_fix_geometry_condition=geometry_condition,
            uwb_line_of_sight_count=line_of_sight_count,
            uwb_last_measurement_count=last_measurement_count,
            uwb_measurement_count=measurement_count,
            uwb_anchor_calibration_dirty=calibration_dirty,
            localization_trusted_for_control=localization_trusted,
            manual_control_after_localization_loss=manual_control,
            localization_safety_alert=localization_alert,
            truth_position=truth,
        )
        if position is None or len(position) == 3
        else None
    )


class LSLFenceEstimateOutlet:
    def __init__(self, rate_hz: float = 10.0, *, endpoint_id: str = "quadrotor") -> None:
        try:
            from pylsl import StreamInfo, StreamOutlet
        except ImportError as exc:
            raise RuntimeError("LSL fence estimate requires `uv sync --extra lsl`") from exc
        info = StreamInfo(
            STREAM_NAME,
            STREAM_TYPE,
            1,
            rate_hz,
            "string",
            f"bci-{endpoint_id}-fence-estimate",
        )
        self._outlet = StreamOutlet(info)

    def close(self) -> None:
        self._outlet = None

    def publish(self, observation: Mapping[str, object]) -> None:
        self._outlet.push_sample([encode_fence_estimate(observation)])


class LSLFenceEstimateSource:
    def __init__(self, stream_type: str = STREAM_TYPE, **transport: Any) -> None:
        self._source = LSLEndpointSource(stream_type, "fence-estimate", **transport)

    def read_latest(self, endpoint_id: str | None = None) -> FenceEstimate | None:
        latest = self._source.read_latest(endpoint_id)
        return parse_fence_estimate(latest) if latest else None
