#!/usr/bin/env python3
"""Publish keyboard controls to an LSL stream.

Run with ``uv run ctrlsignal-keyboard``. Close the window
or press Escape to emit stop events and exit.
"""

from __future__ import annotations

import argparse
import json
import math
import tkinter as tk
import uuid
from collections.abc import Callable
from pathlib import Path
from time import time
from tkinter import messagebox

from ctrlsignal.localization_safety_alert import LocalizationSafetyAlertDialog
from ctrlsignal.soft_fence import soft_fence_velocity
from ctrlsignal.version import VERSION_STRING
from ctrlsignal.branding import horizontal_brand

try:
    from ctrlsignal.keyboard.ui_theme import (
        ACCENT,
        BG,
        BORDER,
        DANGER,
        SURFACE,
        SURFACE_MUTED,
        TEXT,
        TEXT_MUTED,
        WARNING,
        apply_window_theme,
    )
except ModuleNotFoundError:
    from ui_theme import (
        ACCENT,
        BG,
        BORDER,
        DANGER,
        SURFACE,
        SURFACE_MUTED,
        TEXT,
        TEXT_MUTED,
        WARNING,
        apply_window_theme,
    )

try:
    from ctrlsignal.keyboard.fence import (
        adjust_xy_fence_handle,
        fence_contains,
        fence_display_color,
    )
    from ctrlsignal.keyboard.fence_estimate import FenceEstimate, LSLFenceEstimateSource
    from ctrlsignal.keyboard.language import LanguageState, bind_text, create_toggle
    from ctrlsignal.keyboard.runtime import LSLRuntimeSource, RuntimeHeartbeat
    from ctrlsignal.keyboard.safety_notice import LSLSafetyNoticeSource
    from ctrlsignal.keyboard.state import SignalEvent, SignalState
    from ctrlsignal.keyboard.telemetry import LSLTelloTelemetrySource
    from ctrlsignal.keyboard.tello_state import battery_color
    from ctrlsignal.keyboard.visual_panel import ControllerVisualPanel
    from ctrlsignal.keyboard.visual_stream import LSLVisualStreamSource
except ModuleNotFoundError:
    from fence import (
        adjust_xy_fence_handle,
        fence_contains,
        fence_display_color,
    )
    from fence_estimate import FenceEstimate, LSLFenceEstimateSource
    from language import LanguageState, bind_text, create_toggle
    from ctrlsignal.localization_safety_alert import LocalizationSafetyAlertDialog
    from runtime import LSLRuntimeSource, RuntimeHeartbeat
    from safety_notice import LSLSafetyNoticeSource
    from state import SignalEvent, SignalState
    from telemetry import LSLTelloTelemetrySource
    from tello_state import battery_color
    from visual_panel import ControllerVisualPanel
    from visual_stream import LSLVisualStreamSource

ROOT = Path(__file__).resolve().parent
INTEGRATED_STIPPLE = "gray50"
INTEGRATED_RADIUS = 6
INTEGRATED_FILL = "#f8cf82"
INTEGRATED_OUTLINE = "#d9a84f"
STATUS_ROW_WIDTH = 406
STATUS_ROW_HEIGHT = 22
FENCE_3D_PICK_RADIUS_PX = 8.0
FENCE_3D_DEPTH_SCALE = 0.45
FENCE_3D_X_DISPLAY_SIGN = -1.0
DEFAULT_FENCE_RADIUS_M = 2.0
DEFAULT_FENCE_XY_HALF_SPAN_M = 0.5
FENCE_CANVAS_MARGIN = 0.94


def initial_fence_bounds(fence_radius: float) -> dict[str, float]:
    """Build the controller's initial fence within its editable envelope."""
    xy_half_span = min(DEFAULT_FENCE_XY_HALF_SPAN_M, fence_radius)
    return {
        "x_min": -xy_half_span,
        "x_max": xy_half_span,
        "y_min": -xy_half_span,
        "y_max": xy_half_span,
        "z_min": min(0.15, max(0.0, 2.0 * fence_radius - 0.05)),
        "z_max": min(1.50, 2.0 * fence_radius),
        "limit_radius_m": fence_radius,
    }


def fence_controls_available(fence_mode: str | None) -> bool:
    """Keep legacy runtimes editable; only an explicit none mode disables editing."""
    return fence_mode != "none"


def confirm_control_event(
    event: SignalEvent,
    *,
    runtime_flight_state: str | None,
    confirm_takeoff: Callable[[], bool],
) -> bool:
    """Require local human approval only when Q can initiate takeoff."""
    if (
        event.signal != "takeoff"
        or event.phase == "stop"
        or runtime_flight_state in {"airborne", "flying"}
    ):
        return True
    return bool(confirm_takeoff())


def command_integrated_to_display_xy(x: float, y: float) -> tuple[float, float]:
    """Map command-integrated body/world XY to the controller display plane."""
    return -float(y), float(x)


def world_to_display_xy(x: float, y: float) -> tuple[float, float]:
    """Rotate world XY for the command-oriented fence display."""
    return command_integrated_to_display_xy(x, y)


def display_to_world_xy(x: float, y: float) -> tuple[float, float]:
    """Invert the display-only XY rotation for fence editing."""
    return float(y), -float(x)


def localization_to_display_xy(
    x: float,
    y: float,
    source: str | None = None,
) -> tuple[float, float]:
    """Map a source-specific measured XY position to the controller display."""
    world_x, world_y = localization_to_world_xy(x, y, source)
    return world_to_display_xy(world_x, world_y)


def localization_to_world_xy(
    x: float,
    y: float,
    source: str | None = None,
) -> tuple[float, float]:
    """Apply the measured source's display-only field calibration."""
    if source == "mission_pad":
        # The display rotates session XY by 90 degrees. To correct only the
        # displayed X axis, invert the measured Y axis at this boundary.
        return float(x), -float(y)
    return float(x), float(y)


def position_to_display_xy(
    x: float,
    y: float,
    localization_source: str | None,
) -> tuple[float, float]:
    """Map an authoritative source position to the display plane."""
    return localization_to_display_xy(x, y, localization_source)


def project_fence_3d(
    x: float,
    y: float,
    z: float,
    *,
    origin_x: float = 210.0,
    origin_y: float = 320.0,
    scale: float = 120.0,
    azimuth_deg: float = 35.0,
) -> tuple[float, float]:
    """Project session XYZ through the same operational axes as the 2D view."""
    display_x, display_y = world_to_display_xy(x, y)
    display_y *= FENCE_3D_X_DISPLAY_SIGN
    angle = math.radians(float(azimuth_deg))
    horizontal = display_x * math.cos(angle) - display_y * math.sin(angle)
    depth = display_x * math.sin(angle) + display_y * math.cos(angle)
    return (
        origin_x + horizontal * scale,
        origin_y + depth * FENCE_3D_DEPTH_SCALE * scale - float(z) * scale,
    )


def fence_3d_edges(
    fence: dict[str, float],
    *,
    origin_x: float = 210.0,
    origin_y: float = 320.0,
    scale: float = 120.0,
    azimuth_deg: float = 35.0,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[str, str], bool]]:
    """Return projected cuboid edges, resize handles, and visibility."""
    project = lambda x, y, z: project_fence_3d(  # noqa: E731
        x,
        y,
        z,
        origin_x=origin_x,
        origin_y=origin_y,
        scale=scale,
        azimuth_deg=azimuth_deg,
    )
    corners = {
        (ix, iy, iz): project(fence[ix], fence[iy], fence[iz])
        for ix in ("x_min", "x_max")
        for iy in ("y_min", "y_max")
        for iz in ("z_min", "z_max")
    }
    angle = math.radians(float(azimuth_deg))
    # X display direction is intentionally reversed; mirror the camera-side
    # bound as well so the occluded corner remains consistent with the axes.
    front_x = "x_min" if math.cos(angle) >= 0.0 else "x_max"
    front_y = "y_min" if math.sin(angle) >= 0.0 else "y_max"
    edges = []
    for iz in ("z_min", "z_max"):
        for ix in ("x_min", "x_max"):
            edges.append(
                (
                    corners[(ix, "y_min", iz)],
                    corners[(ix, "y_max", iz)],
                    (ix, iz),
                    iz == "z_max" or ix == front_x,
                )
            )
        for iy in ("y_min", "y_max"):
            edges.append(
                (
                    corners[("x_min", iy, iz)],
                    corners[("x_max", iy, iz)],
                    (iy, iz),
                    iz == "z_max" or iy == front_y,
                )
            )
    for iy in ("y_min", "y_max"):
        for ix in ("x_min", "x_max"):
            edges.append(
                (
                    corners[(ix, iy, "z_min")],
                    corners[(ix, iy, "z_max")],
                    (ix, iy),
                    ix == front_x or iy == front_y,
                )
            )
    return edges


def pick_3d_fence_edge(
    edges: list[tuple[tuple[float, float], tuple[float, float], tuple[str, str], bool]],
    canvas_x: float,
    canvas_y: float,
    *,
    threshold: float = FENCE_3D_PICK_RADIUS_PX,
) -> tuple[str, str] | None:
    """Pick a visible edge only when the pointer is locally close to it."""
    best: tuple[float, tuple[str, str]] | None = None
    point_x = float(canvas_x)
    point_y = float(canvas_y)
    for start, end, handles, visible in edges:
        if not visible:
            continue
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        length_squared = dx * dx + dy * dy
        if length_squared == 0.0:
            continue
        fraction = max(
            0.0,
            min(1.0, ((point_x - start[0]) * dx + (point_y - start[1]) * dy) / length_squared),
        )
        nearest_x = start[0] + fraction * dx
        nearest_y = start[1] + fraction * dy
        distance = math.hypot(point_x - nearest_x, point_y - nearest_y)
        if distance <= threshold and (best is None or distance < best[0]):
            best = (distance, handles)
    return None if best is None else best[1]


def adjust_3d_fence_edge(
    fence: dict[str, float],
    handles: tuple[str, str],
    delta_canvas_x: float,
    delta_canvas_y: float,
    *,
    scale: float = 120.0,
    azimuth_deg: float = 35.0,
    minimum_span: float = 0.05,
    limit_radius: float = DEFAULT_FENCE_RADIUS_M,
) -> None:
    """Resize the two bounds perpendicular to a selected cuboid edge."""
    valid = {"x_min", "x_max", "y_min", "y_max", "z_min", "z_max"}
    if len(handles) != 2 or any(handle not in valid for handle in handles):
        raise ValueError(f"unknown 3D fence handles: {handles}")
    if limit_radius <= 0.0:
        raise ValueError("limit_radius must be positive")
    angle = math.radians(float(azimuth_deg))
    derivatives = {
        "x": (
            -FENCE_3D_X_DISPLAY_SIGN * math.sin(angle) * scale,
            FENCE_3D_X_DISPLAY_SIGN * math.cos(angle) * FENCE_3D_DEPTH_SCALE * scale,
        ),
        "y": (-math.cos(angle) * scale, -math.sin(angle) * FENCE_3D_DEPTH_SCALE * scale),
        "z": (0.0, -scale),
    }
    first_derivative = derivatives[handles[0][0]]
    second_derivative = derivatives[handles[1][0]]
    determinant = (
        first_derivative[0] * second_derivative[1] - second_derivative[0] * first_derivative[1]
    )
    if abs(determinant) <= 1.0e-9:
        return
    delta_world_by_handle = {
        handles[0]: (
            float(delta_canvas_x) * second_derivative[1]
            - second_derivative[0] * float(delta_canvas_y)
        )
        / determinant,
        handles[1]: (
            first_derivative[0] * float(delta_canvas_y)
            - float(delta_canvas_x) * first_derivative[1]
        )
        / determinant,
    }
    for handle in handles:
        axis = handle[0]
        delta_world = delta_world_by_handle[handle]
        opposite = f"{axis}_{'max' if handle.endswith('min') else 'min'}"
        value = fence[handle] + delta_world
        if handle.endswith("min"):
            fence[handle] = min(value, fence[opposite] - minimum_span)
        else:
            fence[handle] = max(value, fence[opposite] + minimum_span)
        if axis == "z":
            fence[handle] = max(0.0, min(2.0 * limit_radius, fence[handle]))
        else:
            fence[handle] = max(-limit_radius, min(limit_radius, fence[handle]))


def runtime_session_transition(
    previous_runtime_id: str | None,
    runtime_id: str,
    position: tuple[float, float, float] | None,
) -> tuple[bool, list[float] | None]:
    """Return a one-shot reset and the new session's position datum."""
    if previous_runtime_id is None or previous_runtime_id == runtime_id:
        return False, None
    return True, list(position or (0.0, 0.0, 0.0))


def matching_takeoff_preflights(
    heartbeats: tuple[RuntimeHeartbeat, ...],
    expected_runtime_ids: set[str],
    prepare_sequence: int,
) -> tuple[dict[str, dict], bool]:
    """Collect this Q transaction's endpoint challenges and detect any failure."""
    passed: dict[str, dict] = {}
    failed = False
    for heartbeat in heartbeats:
        if heartbeat.runtime_id not in expected_runtime_ids:
            continue
        preflight = heartbeat.preflight
        if preflight is None or preflight.get("sequence") != prepare_sequence:
            continue
        if preflight.get("status") == "passed":
            passed[heartbeat.runtime_id] = preflight
        elif preflight.get("status") == "failed":
            failed = True
    return passed, failed


def missing_takeoff_runtimes(
    heartbeats: tuple[RuntimeHeartbeat, ...], expected_runtime_ids: set[str]
) -> set[str]:
    """Return endpoints that vanished while a synchronized preflight was pending."""
    live_runtime_ids = {heartbeat.runtime_id for heartbeat in heartbeats}
    return expected_runtime_ids - live_runtime_ids


def mission_pad_status_text(
    enabled: bool,
    source: str | None,
    flight_state: str | None,
) -> str | None:
    if not enabled:
        return None
    if source == "mission_pad":
        return "Mission Pad：已锁定"
    if flight_state == "ready":
        return "Mission Pad：等待定位"
    return "Mission Pad：定位不可用"


def mission_pad_actual_position(
    estimate: FenceEstimate,
) -> tuple[float, float, float] | None:
    """Select only the Mission Pad SDK measurement for the actual marker."""
    if not estimate.mission_pad_enabled:
        return None
    return estimate.mission_pad_position


def select_fence_position(
    visual_position: list[float] | None,
    mission_pad_position: list[float] | None,
    fallback_position: list[float] | None,
    localization_source: str | None = None,
) -> tuple[list[float] | None, str | None]:
    """Select the fence position in visual > Mission Pad > integration order."""
    if localization_source in {"visual_slam_unavailable", "mission_pad_unavailable"}:
        return None, None
    for position, source in (
        (visual_position, "visual_slam"),
        (mission_pad_position, "mission_pad"),
        (fallback_position, "command_integrated"),
    ):
        if (
            position is not None
            and len(position) == 3
            and all(math.isfinite(float(value)) for value in position)
        ):
            return list(position), source
    return None, None


def load_config(task: str) -> dict:
    path = ROOT / "tasks" / f"{task}.json"
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def main() -> None:
    parser = argparse.ArgumentParser(description="Keyboard LSL source for BCI simulation tasks")
    parser.add_argument("--task", default="quadrotor_hover")
    parser.add_argument(
        "--lang",
        choices=("ch", "en"),
        default="ch",
        help="initial UI language: ch (Chinese) or en (English)",
    )
    parser.add_argument(
        "--interval", type=float, default=0.05, help="continuous update period in seconds"
    )
    parser.add_argument(
        "--initial-battery", type=float, default=100.0, help="deprecated compatibility option"
    )
    parser.add_argument(
        "--takeoff-private-key",
        type=Path,
        default=Path.home() / ".config/bci-control/takeoff_ed25519_private.pem",
        help="Ed25519 private key used only on this controller to authorize takeoff",
    )
    parser.add_argument(
        "--battery-drain-rate",
        type=float,
        default=1.0 / 6.0,
        help="deprecated compatibility option; battery now comes from telemetry",
    )
    parser.add_argument(
        "--3d",
        dest="view_3d",
        action="store_true",
        help="use a unified 3D position and cuboid-fence controller view",
    )
    parser.add_argument(
        "--fence-radius",
        type=float,
        default=DEFAULT_FENCE_RADIUS_M,
        help="maximum fence radius r: XY [-r,r], Z [0,2r] (default: 2 m)",
    )
    args = parser.parse_args()
    if not math.isfinite(args.fence_radius) or args.fence_radius <= 0.0:
        raise SystemExit("--fence-radius must be positive and finite")
    is_uwb_task = args.task == "quadrotor_uwb"
    localization_label = "UWB-KF定位" if is_uwb_task else "视觉定位"
    try:
        from pylsl import StreamInfo, StreamOutlet
    except ImportError as exc:
        raise SystemExit("pylsl is required: install with `uv sync --extra lsl`") from exc

    config = load_config(args.task)
    controller_source_id = f"bci-{args.task}-keyboard-{uuid.uuid4()}"
    args._source_id = controller_source_id
    info = StreamInfo(
        config["stream_name"],
        config["stream_type"],
        1,
        0,
        "string",
        # A fresh source ID is required on every control-window restart.
        # Receivers cache inlets by source ID; reusing it leaves them attached
        # to the previous, already-closed outlet.
        controller_source_id,
    )
    outlet = StreamOutlet(info)
    if args.task == "arm_reach":
        try:
            from ctrlsignal.keyboard.arm_keyboard_lsl import run
        except ModuleNotFoundError:
            from arm_keyboard_lsl import run

        run(args, config, outlet)
        return
    try:
        from ctrlsignal.keyboard.takeoff_auth import TakeoffAuthorizationSigner
    except ModuleNotFoundError:
        from takeoff_auth import TakeoffAuthorizationSigner
    if not args.takeoff_private_key.is_file():
        raise SystemExit(
            f"takeoff private key not found: {args.takeoff_private_key}; "
            "run scripts/generate_takeoff_keys.py"
        )
    takeoff_signer = TakeoffAuthorizationSigner(args.takeoff_private_key)
    telemetry_source = LSLTelloTelemetrySource()
    fence_estimate_source = LSLFenceEstimateSource()
    runtime_source = LSLRuntimeSource()
    visual_stream_source = LSLVisualStreamSource()
    safety_notice_source = LSLSafetyNoticeSource()
    state = SignalState(config["mappings"])
    view_3d = bool(args.view_3d)
    view_azimuth_deg = 35.0
    view_origin_x = 210.0
    view_origin_y = 320.0
    fence_radius = float(args.fence_radius)
    view_scale = min(120.0, 280.0 / (2.0 * fence_radius))
    root = tk.Tk()
    root.withdraw()
    root.title(f"BCI LSL 控制台 · {args.task}")
    apply_window_theme(root)
    language = LanguageState("zh" if args.lang == "ch" else "en")
    language.add_listener(
        lambda selected: root.title(
            f"{'BCI LSL 控制台' if selected == 'zh' else 'BCI LSL Console'} · {args.task}"
        )
    )

    shell = tk.Frame(root, background=BG, padx=16, pady=14)
    shell.pack(fill="both", expand=True)
    header = tk.Frame(shell, background=BG)
    header.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 10))
    header_title = tk.Label(
        header,
        text="",
        background=BG,
        foreground=TEXT,
        font=("TkDefaultFont", 16, "bold"),
        anchor="w",
    )
    header_title.pack(side="left")
    bind_text(language, header_title, "LSL 无人机控制台", "LSL Drone Console")
    horizontal_brand(header, background=BG).pack(side="left", padx=(12, 0))
    tk.Label(header, text=f"v{VERSION_STRING}", background=BG, foreground=TEXT_MUTED).pack(
        side="left", padx=(8, 0)
    )
    task_badge = tk.Label(
        header,
        text=f"任务  {args.task}",
        background="#dceff1",
        foreground=ACCENT,
        padx=10,
        pady=4,
    )
    task_badge.pack(side="right")
    language_button = create_toggle(header, language)
    language_button.pack(side="right", padx=(0, 8))

    manual_control_banner = tk.Label(
        shell,
        text="手动控制模式  ·  定位已失效  ·  GO / 自动回栏已禁用",
        background=DANGER,
        foreground="#ffffff",
        font=("TkDefaultFont", 12, "bold"),
        padx=12,
        pady=8,
        anchor="center",
    )
    manual_control_banner.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 10))
    manual_control_banner.grid_remove()

    xy_panel = tk.Frame(
        shell,
        background=SURFACE,
        highlightbackground=BORDER,
        highlightthickness=1,
    )
    xy_panel.grid(row=2, column=0, sticky="nsew", padx=(0, 6))
    side_panel = tk.Frame(
        shell,
        background=SURFACE,
        highlightbackground=BORDER,
        highlightthickness=1,
        padx=14,
        pady=12,
    )
    side_panel.grid(row=2, column=1, sticky="nsew", padx=(6, 0))
    visual_panel = ControllerVisualPanel(shell, view_3d=view_3d, language=language)
    visual_panel.grid(row=2, column=2, sticky="ns", padx=(12, 0))
    shell.grid_columnconfigure(0, weight=1)
    shell.grid_columnconfigure(1, weight=1)
    shell.grid_columnconfigure(2, weight=0)

    telemetry_section = tk.Frame(
        side_panel,
        background=SURFACE_MUTED,
        highlightbackground=BORDER,
        highlightthickness=1,
        padx=10,
        pady=6,
    )
    telemetry_section.pack(fill="x")
    altitude_section = tk.Frame(side_panel, background=SURFACE)
    altitude_section.pack(fill="x", pady=(16, 0))
    if view_3d:
        altitude_section.pack_forget()
    status_section = tk.Frame(side_panel, background=SURFACE)
    status_section.pack(fill="x", pady=(14, 0))

    def fixed_status_label(
        text: str,
        *,
        foreground: str,
        pady: tuple[int, int],
        height: int = STATUS_ROW_HEIGHT,
        wraplength: int = 0,
        justify: str = "center",
        anchor: str = "center",
        parent: tk.Misc | None = None,
    ) -> tk.Label:
        container = side_panel if parent is None else parent
        frame = tk.Frame(
            container,
            width=STATUS_ROW_WIDTH,
            height=height,
            background=SURFACE,
        )
        frame.pack(pady=pady)
        frame.pack_propagate(False)
        label = tk.Label(
            frame,
            text=text,
            foreground=foreground,
            background=SURFACE,
            anchor=anchor,
            justify=justify,
            wraplength=wraplength,
        )
        label.pack(fill="both", expand=True)
        return label

    fence_title = tk.Label(
        xy_panel,
        text="",
        background=SURFACE,
        foreground=TEXT,
        font=("TkDefaultFont", 12, "bold"),
        anchor="w",
    )
    fence_title.pack(fill="x", padx=12, pady=(10, 0))
    bind_text(
        language,
        fence_title,
        "三维安全围栏" if view_3d else "XY 安全围栏",
        "3D Safety Fence" if view_3d else "XY Safety Fence",
    )
    fence_subtitle = tk.Label(
        xy_panel,
        text="",
        background=SURFACE,
        foreground=TEXT_MUTED,
        anchor="w",
    )
    fence_subtitle.pack(fill="x", padx=12, pady=(2, 0))
    bind_text(
        language,
        fence_subtitle,
        (
            "无人机坐标系 · 仅绕 Z 轴旋转 · 拖动可见棱调整围栏"
            if view_3d
            else "无人机坐标系 · 原点为初始位置"
        ),
        "Drone frame · Z-axis rotation · drag visible edges to adjust"
        if view_3d
        else "Drone frame · origin is the initial position",
    )
    battery_canvas = tk.Canvas(
        telemetry_section,
        width=220,
        height=42,
        background=SURFACE_MUTED,
        highlightthickness=0,
    )
    battery_canvas.pack()
    telemetry_label = fixed_status_label(
        "等待无人机遥测",
        foreground=TEXT_MUTED,
        pady=(0, 0),
        height=36,
        wraplength=390,
        justify="left",
        parent=telemetry_section,
    )
    safety_label = fixed_status_label(
        "",
        foreground=WARNING,
        pady=(0, 0),
        parent=telemetry_section,
    )
    canvas = tk.Canvas(
        xy_panel,
        width=420,
        height=420,
        background=SURFACE_MUTED,
        highlightbackground=BORDER,
        highlightthickness=1,
    )
    canvas.pack(padx=18, pady=8)
    xy_drag_label = tk.Label(
        xy_panel,
        text="",
        foreground=TEXT_MUTED,
        background=SURFACE,
        anchor="center",
        height=1,
    )
    xy_drag_label.pack(fill="x", padx=12, pady=(0, 10))
    scale = FENCE_CANVAS_MARGIN * 210.0 / fence_radius
    center = 210.0
    fence = initial_fence_bounds(fence_radius)
    actual_position = [0.0, 0.0, 0.0]
    actual_position_known = False
    integrated_position = [0.0, 0.0, 0.0]
    bridge_position: list[float] | None = None
    visual_position: list[float] | None = None
    visual_frame_count: int | None = None
    visual_update_rate_hz: float | None = None
    uwb_residual_rms_m: float | None = None
    uwb_filter_rejection_count: int | None = None
    uwb_fix_rejection_count: int | None = None
    uwb_fix_quality_reason: str | None = None
    uwb_position_quality: str | None = None
    uwb_fix_geometry_condition: float | None = None
    uwb_line_of_sight_count: int | None = None
    uwb_last_measurement_count: int | None = None
    uwb_measurement_count: int | None = None
    uwb_anchor_calibration_dirty = False
    mission_pad_enabled = False
    mission_pad_source: str | None = None
    localization_source: str | None = None
    xy_drag_handle: tuple[str, ...] | None = None
    altitude_drag_edge: str | None = None
    fence_3d_drag_handles: tuple[str, str] | None = None
    fence_3d_drag_last: tuple[float, float] | None = None
    last_alive_announce = 0.0
    last_telemetry_at = 0.0
    last_bridge_position_at = 0.0
    last_actual_position_at = 0.0
    battery_percent: int | None = None
    integration_initialized = False
    pending_land_exit = False
    closing = False
    runtime_id: str | None = None
    runtime_endpoint_id: str | None = None
    runtime_flight_state: str | None = None
    pending_preflights: dict[str, dict] = {}
    handled_preflight_ids: set[str] = set()
    takeoff_expected_runtime_ids: set[str] = set()
    takeoff_prepare_sequence: int | None = None
    runtime_visual_lock = False
    runtime_fence_mode: str | None = None
    manual_control_after_localization_loss = False
    localization_alert_key: tuple[str, str, str] | None = None
    runtime_reset_notice_pending = False
    last_visual_stream_at = 0.0
    visual_stream_had_frame = False
    session_initialized = True
    session_generation = 0
    sequence = 0
    integrated_yaw = 0.0
    last_command_integration_at = time()
    takeoff_animation_started_at: float | None = None
    takeoff_animation_start_z = 0.0
    takeoff_animation_target_z = 0.0
    takeoff_animation_duration_s = 1.2
    max_linear_speed = 1.0
    # The bridge may be configured below the protocol hard limit. Apply its
    # reported per-axis limit to subsequent local position integration.
    bridge_axis_speed_limits = {
        "forward": max_linear_speed,
        "left": max_linear_speed,
        "up": max_linear_speed,
    }

    def project_view(x: float, y: float, z: float) -> tuple[float, float]:
        return project_fence_3d(
            x,
            y,
            z,
            origin_x=view_origin_x,
            origin_y=view_origin_y,
            scale=view_scale,
            azimuth_deg=view_azimuth_deg,
        )

    def project_localization_view(
        x: float,
        y: float,
        z: float,
        source: str | None,
    ) -> tuple[float, float]:
        corrected_x, corrected_y = localization_to_world_xy(x, y, source)
        return project_view(corrected_x, corrected_y, z)

    altitude_title = "高度围栏（UWB 三维定位 Z，m）" if is_uwb_task else "高度围栏（定位 Z，m）"
    tk.Label(
        altitude_section,
        text=altitude_title,
        background=SURFACE,
        foreground=TEXT,
        font=("TkDefaultFont", 12, "bold"),
        anchor="w",
    ).pack(fill="x", pady=(0, 6))
    altitude_frame = tk.Frame(altitude_section, background=SURFACE)
    altitude_frame.pack(fill="x")
    altitude_canvas = tk.Canvas(
        altitude_frame,
        width=420,
        height=112,
        background=SURFACE_MUTED,
        highlightbackground=BORDER,
        highlightthickness=1,
    )
    altitude_canvas.grid(row=0, column=0, pady=(2, 0))
    localization_title = tk.Label(
        status_section,
        text="",
        background=SURFACE,
        foreground=TEXT,
        font=("TkDefaultFont", 12, "bold"),
        anchor="w",
    )
    localization_title.pack(fill="x", pady=(0, 2))
    bind_text(language, localization_title, "定位状态", "Localization Status")
    visual_status_label = tk.Text(
        status_section,
        height=6,
        width=48,
        wrap="word",
        relief="flat",
        borderwidth=0,
        highlightthickness=0,
        background=SURFACE,
        foreground=TEXT,
        padx=0,
        pady=0,
        state="disabled",
    )
    visual_status_label.pack(fill="x", pady=(0, 6))
    visual_status_label.tag_configure("quality_pass", foreground="#166534")
    visual_status_label.tag_configure("quality_partial", foreground="#1d4ed8")
    visual_status_label.tag_configure("quality_stop", foreground="#991b1b")

    def configure_visual_status(
        lines: list[str], colored_lines: dict[int, str] | None = None
    ) -> None:
        visual_status_label.configure(state="normal")
        visual_status_label.delete("1.0", "end")
        for index, line in enumerate(lines):
            tag = (
                ()
                if colored_lines is None or index not in colored_lines
                else (colored_lines[index],)
            )
            visual_status_label.insert("end", line + ("\n" if index < len(lines) - 1 else ""), tag)
        visual_status_label.configure(state="disabled")

    configure_visual_status([f"{localization_label}：等待数据"])
    last_battery_render: tuple[int | None, bool] | None = None
    last_fence_render: tuple[object, ...] | None = None
    last_altitude_render: tuple[object, ...] | None = None

    battery_canvas.create_rectangle(28, 8, 174, 34, outline="#374151", width=2)
    battery_canvas.create_rectangle(175, 15, 182, 27, fill="#374151", outline="#374151")
    battery_canvas.create_text(4, 21, anchor="w", text="电量", fill="#374151")
    battery_fill_item = battery_canvas.create_rectangle(31, 11, 31, 31, outline="")
    battery_text_item = battery_canvas.create_text(
        101,
        21,
        text="--%",
        fill="#111827",
        font=("TkDefaultFont", 11, "bold"),
    )

    def draw_battery(percent: int | None, connected: bool) -> None:
        nonlocal last_battery_render
        render = (percent, connected)
        if render == last_battery_render:
            return
        last_battery_render = render
        color = battery_color(percent or 0, connected)
        fill_width = 140 * max(0.0, min(100.0, percent or 0)) / 100.0
        battery_canvas.coords(battery_fill_item, 31, 11, 31 + fill_width, 31)
        battery_canvas.itemconfigure(
            battery_fill_item,
            fill=color,
            state="normal" if percent is not None else "hidden",
        )
        text = f"{percent}%" if percent is not None else "--%"
        battery_canvas.itemconfigure(battery_text_item, text=text)

    draw_battery(None, False)

    def canvas_to_world(x: float, y: float) -> tuple[float, float]:
        display_x = (x - center) / scale
        display_y = (center - y) / scale
        return display_to_world_xy(display_x, display_y)

    def world_to_canvas(x: float, y: float) -> tuple[float, float]:
        display_x, display_y = world_to_display_xy(x, y)
        return display_to_canvas(display_x, display_y)

    def command_integrated_to_canvas(x: float, y: float) -> tuple[float, float]:
        display_x, display_y = command_integrated_to_display_xy(x, y)
        return display_to_canvas(display_x, display_y)

    def display_to_canvas(display_x: float, display_y: float) -> tuple[float, float]:
        return center + display_x * scale, center - display_y * scale

    def localization_to_canvas(
        x: float,
        y: float,
        source: str | None = "visual_slam",
    ) -> tuple[float, float]:
        display_x, display_y = position_to_display_xy(x, y, source)
        return display_to_canvas(display_x, display_y)

    def integrate_command_position(now: float) -> None:
        nonlocal integrated_yaw, last_command_integration_at
        nonlocal takeoff_animation_started_at
        dt = max(0.0, now - last_command_integration_at)
        last_command_integration_at = now
        if takeoff_animation_started_at is not None:
            progress = min(
                1.0,
                max(0.0, (now - takeoff_animation_started_at) / takeoff_animation_duration_s),
            )
            eased = progress * progress * (3.0 - 2.0 * progress)
            integrated_position[2] = (
                takeoff_animation_start_z
                + (takeoff_animation_target_z - takeoff_animation_start_z) * eased
            )
            if progress >= 1.0:
                takeoff_animation_started_at = None
        if (
            not integration_initialized
            or runtime_flight_state not in {"flying", "airborne"}
            or dt == 0.0
        ):
            return
        velocity_body_x = 0.0
        velocity_body_y = 0.0
        velocity_z = 0.0
        yaw_rate = 0.0
        active = set(state.active)
        for spec in config["mappings"].values():
            if str(spec["signal"]) not in active:
                continue
            action = str(spec["action"])
            value = float(spec["value"])
            if action == "body_velocity_x":
                velocity_body_x += value
            elif action == "body_velocity_y":
                velocity_body_y += value
            elif action == "vertical_velocity":
                velocity_z += value
            elif action == "yaw_rate":
                yaw_rate += value
        forward_limit = bridge_axis_speed_limits["forward"]
        left_limit = bridge_axis_speed_limits["left"]
        up_limit = bridge_axis_speed_limits["up"]
        bounded_forward = max(-forward_limit, min(forward_limit, velocity_body_x))
        bounded_left = max(-left_limit, min(left_limit, velocity_body_y))
        if bounded_forward != velocity_body_x or bounded_left != velocity_body_y:
            safety_label.configure(
                text=(
                    "模拟安全限速：平移已按真机截断至 "
                    f"{max(abs(bounded_forward), abs(bounded_left)):.2f} m/s"
                )
            )
        velocity_body_x = bounded_forward
        velocity_body_y = bounded_left
        bounded_vertical = max(-up_limit, min(up_limit, velocity_z))
        if bounded_vertical != velocity_z:
            safety_label.configure(
                text=f"模拟安全限速：升降已按真机截断至 {abs(bounded_vertical):.2f} m/s"
            )
        velocity_z = bounded_vertical
        # LSL values use TT RC signs: roll/right and clockwise/yaw are positive.
        simulated_body_y = -velocity_body_y
        simulated_yaw_rate = -yaw_rate
        requested_world_velocity = (
            velocity_body_x * math.cos(integrated_yaw)
            - simulated_body_y * math.sin(integrated_yaw),
            velocity_body_x * math.sin(integrated_yaw)
            + simulated_body_y * math.cos(integrated_yaw),
            velocity_z,
        )
        shaped_xy, _ = soft_fence_velocity(
            integrated_position[:2],
            requested_world_velocity[:2],
            [fence["x_min"], fence["y_min"]],
            [fence["x_max"], fence["y_max"]],
        )
        shaped_z, _ = soft_fence_velocity(
            integrated_position[2:],
            requested_world_velocity[2:],
            [fence["z_min"]],
            [fence["z_max"]],
        )
        integrated_position[0] += shaped_xy[0] * dt
        integrated_position[1] += shaped_xy[1] * dt
        integrated_position[2] += shaped_z[0] * dt
        integrated_yaw += simulated_yaw_rate * dt

    def draw_fence_static() -> None:
        if view_3d:
            return
        canvas.create_line(center, 0, center, 420, fill="#b0b0b0")
        canvas.create_line(0, center, 420, center, fill="#b0b0b0")
        for tick in (-1.0, -0.5, 0.5, 1.0):
            x = center + tick * scale
            y = center - tick * scale
            canvas.create_line(x, center - 4, x, center + 4, fill="#707070")
            canvas.create_text(x, center + 14, text=f"{tick:g}", fill="#505050")
            canvas.create_line(center - 4, y, center + 4, y, fill="#707070")
            canvas.create_text(center - 14, y, text=f"{tick:g}", anchor="e", fill="#505050")
        canvas.create_rectangle(
            8,
            391,
            20,
            403,
            fill=INTEGRATED_FILL,
            outline=INTEGRATED_OUTLINE,
            stipple=INTEGRATED_STIPPLE,
        )
        canvas.create_text(25, 397, anchor="w", text="指令积分", fill=INTEGRATED_OUTLINE)
        canvas.create_rectangle(112, 391, 124, 403, fill="#1677ff", outline="#0b3d91")
        canvas.create_text(129, 397, anchor="w", text="实际位置", fill="#0b3d91")
        canvas.create_rectangle(222, 391, 234, 403, fill="#22c55e", outline="#166534")
        canvas.create_text(239, 397, anchor="w", text=localization_label, fill="#166534")
        canvas.create_text(8, 10, anchor="nw", text="+Y")
        canvas.create_text(395, 205, anchor="e", text="+X")

    draw_fence_static()
    fence_item = canvas.create_rectangle(0, 0, 0, 0, width=3)
    fence_handle_items = [canvas.create_rectangle(0, 0, 0, 0, outline="") for _ in range(4)]
    fence_3d_items = [canvas.create_line(0, 0, 0, 0, width=2) for _ in range(12)]
    for item in fence_3d_items:
        canvas.itemconfigure(item, state="hidden")
    axis_3d_items = [canvas.create_line(0, 0, 0, 0, width=2) for _ in range(3)]
    axis_3d_labels = [canvas.create_text(0, 0, anchor="center") for _ in range(3)]
    if not view_3d:
        for item in (*axis_3d_items, *axis_3d_labels):
            canvas.itemconfigure(item, state="hidden")
    integrated_xy_item = canvas.create_oval(
        0,
        0,
        0,
        0,
        fill=INTEGRATED_FILL,
        outline=INTEGRATED_OUTLINE,
        stipple=INTEGRATED_STIPPLE,
        outlinestipple=INTEGRATED_STIPPLE,
        width=2,
        state="hidden",
    )
    integrated_xy_text_item = canvas.create_text(
        0, 0, anchor="nw", text="指令积分", fill=INTEGRATED_OUTLINE, state="hidden"
    )
    actual_xy_item = canvas.create_oval(
        0, 0, 0, 0, fill="#1677ff", outline="#0b3d91", state="hidden"
    )
    actual_xy_text_item = canvas.create_text(
        0, 0, anchor="sw", text="实际", fill="#0b3d91", state="hidden"
    )
    visual_xy_item = canvas.create_oval(
        0, 0, 0, 0, fill="#22c55e", outline="#166534", state="hidden"
    )
    visual_xy_text_item = canvas.create_text(
        0, 0, anchor="sw", text=localization_label, fill="#166534", state="hidden"
    )
    fence_status_item = canvas.create_text(
        210,
        18,
        text="等待位置遥测",
        font=("TkDefaultFont", 10, "bold"),
    )

    def draw_fence() -> None:
        nonlocal last_fence_render
        render = (
            *(fence[key] for key in ("x_min", "x_max", "y_min", "y_max", "z_min", "z_max")),
            battery_percent is not None,
            localization_source,
            actual_position_known,
            *actual_position,
            *(bridge_position or (None, None, None)),
            *integrated_position,
            *(visual_position or (None, None, None)),
            view_azimuth_deg if view_3d else 0.0,
        )
        if render == last_fence_render:
            return
        last_fence_render = render
        if view_3d:
            for item in (fence_item, *fence_handle_items):
                canvas.itemconfigure(item, state="hidden")
            edges = fence_3d_edges(
                fence,
                origin_x=view_origin_x,
                origin_y=view_origin_y,
                scale=view_scale,
                azimuth_deg=view_azimuth_deg,
            )
            visual_known = visual_position is not None and all(
                math.isfinite(value) for value in visual_position
            )
            authoritative_position, _authoritative_source = select_fence_position(
                visual_position if visual_known else None,
                None if is_uwb_task or not actual_position_known else actual_position,
                bridge_position or integrated_position,
                localization_source,
            )
            position_known = authoritative_position is not None
            fence_color = fence_display_color(
                fence,
                *(authoritative_position or (0.0, 0.0, 0.0)),
                position_known=position_known,
            )
            for item, (start, end, _handles, visible) in zip(fence_3d_items, edges, strict=True):
                canvas.coords(item, *start, *end)
                canvas.itemconfigure(
                    item,
                    state="normal",
                    fill=fence_color if visible else "#aab2bd",
                    width=3 if visible else 1,
                    dash=() if visible else (3, 4),
                )
            axis_origin = project_view(0.0, 0.0, 0.0)
            for item, label_item, endpoint, label, color in zip(
                axis_3d_items,
                axis_3d_labels,
                (
                    project_view(0.35, 0.0, 0.0),
                    project_view(0.0, 0.35, 0.0),
                    project_view(0.0, 0.0, 0.35),
                ),
                ("+X", "+Y", "+Z"),
                ("#b91c1c", "#166534", "#1d4ed8"),
                strict=True,
            ):
                canvas.coords(item, *axis_origin, *endpoint)
                canvas.itemconfigure(item, fill=color, state="normal")
                canvas.coords(label_item, endpoint[0], endpoint[1] - 8)
                canvas.itemconfigure(label_item, text=label, fill=color, state="normal")
            for item, position, label, color, source in (
                (
                    integrated_xy_item,
                    integrated_position,
                    "指令积分",
                    INTEGRATED_OUTLINE,
                    None,
                ),
                (actual_xy_item, actual_position, "实际", "#0b3d91", "mission_pad"),
                (
                    visual_xy_item,
                    visual_position,
                    localization_label,
                    "#166534",
                    None if is_uwb_task else "visual_slam",
                ),
            ):
                known = position is not None and all(math.isfinite(value) for value in position)
                if not known or (item is actual_xy_item and not actual_position_known):
                    canvas.itemconfigure(item, state="hidden")
                    text_item = {
                        integrated_xy_item: integrated_xy_text_item,
                        actual_xy_item: actual_xy_text_item,
                        visual_xy_item: visual_xy_text_item,
                    }[item]
                    canvas.itemconfigure(text_item, state="hidden")
                    continue
                if item is integrated_xy_item:
                    px, py = project_view(*position)
                else:
                    px, py = project_localization_view(*position, source)
                canvas.coords(item, px - 6, py - 6, px + 6, py + 6)
                canvas.itemconfigure(item, state="normal", fill=color)
                text_item = {
                    integrated_xy_item: integrated_xy_text_item,
                    actual_xy_item: actual_xy_text_item,
                    visual_xy_item: visual_xy_text_item,
                }[item]
                canvas.coords(text_item, px + 8, py - 8)
                canvas.itemconfigure(text_item, state="normal", text=label)
            if not position_known:
                fence_status = "等待位置遥测"
            elif fence_contains(fence, *authoritative_position):
                fence_status = "围栏生效"
            else:
                fence_status = "围栏失效：无人机不在围栏内"
            canvas.itemconfigure(fence_status_item, text=fence_status, fill=fence_color)
            return
        x0, y0 = world_to_canvas(fence["x_min"], fence["y_max"])
        x1, y1 = world_to_canvas(fence["x_max"], fence["y_min"])
        visual_known = visual_position is not None and all(
            math.isfinite(value) for value in visual_position
        )
        authoritative_position, _authoritative_source = select_fence_position(
            visual_position if visual_known else None,
            None if is_uwb_task or not actual_position_known else actual_position,
            bridge_position or integrated_position,
            localization_source,
        )
        position_known = authoritative_position is not None
        fence_color = fence_display_color(
            fence,
            *(authoritative_position or (0.0, 0.0, 0.0)),
            position_known=position_known,
        )
        canvas.coords(fence_item, x0, y0, x1, y1)
        canvas.itemconfigure(fence_item, outline=fence_color)
        for item, (edge_x, edge_y) in zip(
            fence_handle_items,
            ((x0, y0), (x1, y0), (x0, y1), (x1, y1)),
            strict=True,
        ):
            canvas.coords(item, edge_x - 4, edge_y - 4, edge_x + 4, edge_y + 4)
            canvas.itemconfigure(item, fill=fence_color)
        if position_known:
            ix, iy = command_integrated_to_canvas(*integrated_position[:2])
            canvas.coords(
                integrated_xy_item,
                ix - INTEGRATED_RADIUS,
                iy - INTEGRATED_RADIUS,
                ix + INTEGRATED_RADIUS,
                iy + INTEGRATED_RADIUS,
            )
            canvas.coords(integrated_xy_text_item, ix + 9, iy + 9)
            canvas.itemconfigure(integrated_xy_item, state="normal")
            canvas.itemconfigure(integrated_xy_text_item, state="normal")
        else:
            canvas.itemconfigure(integrated_xy_item, state="hidden")
            canvas.itemconfigure(integrated_xy_text_item, state="hidden")
        if actual_position_known:
            ax, ay = localization_to_canvas(*actual_position[:2], "mission_pad")
            canvas.coords(actual_xy_item, ax - 6, ay - 6, ax + 6, ay + 6)
            canvas.coords(actual_xy_text_item, ax + 9, ay - 9)
            canvas.itemconfigure(actual_xy_item, state="normal")
            canvas.itemconfigure(actual_xy_text_item, state="normal")
        else:
            canvas.itemconfigure(actual_xy_item, state="hidden")
            canvas.itemconfigure(actual_xy_text_item, state="hidden")
        if visual_known:
            assert visual_position is not None
            visual_source = None if is_uwb_task else "visual_slam"
            vx, vy = localization_to_canvas(*visual_position[:2], visual_source)
            canvas.coords(visual_xy_item, vx - 5, vy - 5, vx + 5, vy + 5)
            canvas.coords(visual_xy_text_item, vx + 9, vy - 9)
            canvas.itemconfigure(visual_xy_item, state="normal")
            canvas.itemconfigure(visual_xy_text_item, state="normal")
        else:
            canvas.itemconfigure(visual_xy_item, state="hidden")
            canvas.itemconfigure(visual_xy_text_item, state="hidden")
        if not position_known:
            fence_status = "等待位置遥测"
        elif fence_contains(fence, *authoritative_position):
            fence_status = "围栏生效"
        else:
            fence_status = "围栏失效：无人机不在围栏内"
        canvas.itemconfigure(fence_status_item, text=fence_status, fill=fence_color)

    def draw_altitude_fence_static() -> None:
        altitude_canvas.create_line(60, 94.0, 390, 94.0, fill="#9ca3af")
        altitude_canvas.create_line(60, 14.0, 60, 94.0, fill="#9ca3af")

    draw_altitude_fence_static()
    altitude_band_item = altitude_canvas.create_rectangle(0, 0, 0, 0, fill="#ede9fe", width=2)
    altitude_upper_line_item = altitude_canvas.create_line(0, 0, 0, 0, width=5)
    altitude_lower_line_item = altitude_canvas.create_line(0, 0, 0, 0, width=5)
    altitude_upper_text_item = altitude_canvas.create_text(0, 0, anchor="w")
    altitude_lower_text_item = altitude_canvas.create_text(0, 0, anchor="w")
    altitude_title_item = altitude_canvas.create_text(75, 8, anchor="w", text="高度安全围栏")
    integrated_z_item = altitude_canvas.create_oval(
        0,
        0,
        0,
        0,
        fill=INTEGRATED_FILL,
        outline=INTEGRATED_OUTLINE,
        stipple=INTEGRATED_STIPPLE,
        outlinestipple=INTEGRATED_STIPPLE,
        width=2,
        state="hidden",
    )
    integrated_z_text_item = altitude_canvas.create_text(
        0, 0, anchor="s", fill=INTEGRATED_OUTLINE, state="hidden"
    )
    actual_z_item = altitude_canvas.create_oval(
        0, 0, 0, 0, fill="#1677ff", outline="#0b3d91", state="hidden"
    )
    actual_z_text_item = altitude_canvas.create_text(
        0, 0, anchor="s", fill="#0b3d91", state="hidden"
    )
    visual_z_item = altitude_canvas.create_oval(
        0, 0, 0, 0, fill="#22c55e", outline="#166534", state="hidden"
    )
    visual_z_text_item = altitude_canvas.create_text(
        0, 0, anchor="s", fill="#166534", state="hidden"
    )

    def draw_altitude_fence() -> None:
        nonlocal last_altitude_render
        render = (
            *(fence[key] for key in ("x_min", "x_max", "y_min", "y_max", "z_min", "z_max")),
            battery_percent is not None,
            actual_position_known,
            *actual_position,
            *(bridge_position or (None, None, None)),
            *integrated_position,
            *(visual_position or (None, None, None)),
        )
        if render == last_altitude_render:
            return
        last_altitude_render = render
        lower, upper = fence["z_min"], fence["z_max"]
        baseline, top = 94.0, 14.0
        visual_known = visual_position is not None and all(
            math.isfinite(value) for value in visual_position
        )
        authoritative_position, _authoritative_source = select_fence_position(
            visual_position if visual_known else None,
            None if is_uwb_task or not actual_position_known else actual_position,
            bridge_position or integrated_position,
            localization_source,
        )
        position_known = authoritative_position is not None
        fence_color = fence_display_color(
            fence,
            *(authoritative_position or (0.0, 0.0, 0.0)),
            position_known=position_known,
        )

        def z_to_canvas(z: float) -> float:
            return baseline - max(0.0, min(2.0 * fence_radius, z)) / (2.0 * fence_radius) * (
                baseline - top
            )

        band_top, band_bottom = z_to_canvas(upper), z_to_canvas(lower)
        altitude_canvas.coords(altitude_band_item, 75, band_top, 390, band_bottom)
        altitude_canvas.coords(altitude_upper_line_item, 75, band_top, 390, band_top)
        altitude_canvas.coords(altitude_lower_line_item, 75, band_bottom, 390, band_bottom)
        altitude_canvas.coords(altitude_upper_text_item, 8, band_top)
        altitude_canvas.coords(altitude_lower_text_item, 8, band_bottom)
        for item in (
            altitude_band_item,
            altitude_upper_line_item,
            altitude_lower_line_item,
            altitude_upper_text_item,
            altitude_lower_text_item,
            altitude_title_item,
        ):
            altitude_canvas.itemconfigure(item, fill=fence_color)
        altitude_canvas.itemconfigure(altitude_band_item, outline=fence_color, fill="#ede9fe")
        altitude_canvas.itemconfigure(altitude_upper_text_item, text=f"{upper:.2f} m")
        altitude_canvas.itemconfigure(altitude_lower_text_item, text=f"{lower:.2f} m")
        visual_x, integrated_x, actual_x = 90, 210, 330
        if position_known:
            integrated_y = z_to_canvas(integrated_position[2])
            altitude_canvas.coords(
                integrated_z_item,
                integrated_x - INTEGRATED_RADIUS,
                integrated_y - INTEGRATED_RADIUS,
                integrated_x + INTEGRATED_RADIUS,
                integrated_y + INTEGRATED_RADIUS,
            )
            altitude_canvas.coords(
                integrated_z_text_item,
                integrated_x,
                max(top + 12, integrated_y - 10),
            )
            altitude_canvas.itemconfigure(integrated_z_item, state="normal")
            altitude_canvas.itemconfigure(
                integrated_z_text_item,
                text=f"指令积分 {integrated_position[2]:.2f} m",
                state="normal",
            )
        else:
            altitude_canvas.itemconfigure(integrated_z_item, state="hidden")
            altitude_canvas.itemconfigure(integrated_z_text_item, state="hidden")
        if actual_position_known:
            actual_y = z_to_canvas(actual_position[2])
            altitude_canvas.coords(
                actual_z_item,
                actual_x - 6,
                actual_y - 6,
                actual_x + 6,
                actual_y + 6,
            )
            altitude_canvas.coords(actual_z_text_item, actual_x, max(top + 12, actual_y - 10))
            altitude_canvas.itemconfigure(actual_z_item, state="normal")
            altitude_canvas.itemconfigure(
                actual_z_text_item,
                text=f"实际 {actual_position[2]:.2f} m",
                state="normal",
            )
        else:
            altitude_canvas.itemconfigure(actual_z_item, state="hidden")
            altitude_canvas.itemconfigure(actual_z_text_item, state="hidden")
        if visual_known:
            assert visual_position is not None
            visual_y = max(top + 6.0, min(baseline - 6.0, z_to_canvas(visual_position[2])))
            altitude_canvas.coords(
                visual_z_item,
                visual_x - 6,
                visual_y - 6,
                visual_x + 6,
                visual_y + 6,
            )
            altitude_canvas.coords(visual_z_text_item, visual_x, max(top + 12, visual_y - 10))
            altitude_canvas.itemconfigure(visual_z_item, state="normal")
            altitude_canvas.itemconfigure(
                visual_z_text_item,
                text=f"{localization_label} {visual_position[2]:.2f} m",
                state="normal",
            )
        else:
            altitude_canvas.itemconfigure(visual_z_item, state="hidden")
            altitude_canvas.itemconfigure(visual_z_text_item, state="hidden")

    def xy_handle_at(x: float, y: float) -> tuple[str, ...] | None:
        x0, y0 = world_to_canvas(fence["x_min"], fence["y_max"])
        x1, y1 = world_to_canvas(fence["x_max"], fence["y_min"])
        threshold = 10.0
        corners = {
            ("x_min", "y_max"): (x0, y0),
            ("x_max", "y_max"): (x0, y1),
            ("x_min", "y_min"): (x1, y0),
            ("x_max", "y_min"): (x1, y1),
        }
        corner, point = min(
            corners.items(), key=lambda item: (x - item[1][0]) ** 2 + (y - item[1][1]) ** 2
        )
        if (x - point[0]) ** 2 + (y - point[1]) ** 2 <= threshold**2:
            return corner
        candidates = {
            "x_min": abs(y - y0) if x0 - threshold <= x <= x1 + threshold else float("inf"),
            "x_max": abs(y - y1) if x0 - threshold <= x <= x1 + threshold else float("inf"),
            "y_max": abs(x - x0) if y0 - threshold <= y <= y1 + threshold else float("inf"),
            "y_min": abs(x - x1) if y0 - threshold <= y <= y1 + threshold else float("inf"),
        }
        edge, distance = min(candidates.items(), key=lambda item: item[1])
        return (edge,) if distance <= threshold else None

    def begin_xy_drag(event: tk.Event) -> None:
        nonlocal xy_drag_handle, fence_3d_drag_handles, fence_3d_drag_last, view_rotate_x
        if not fence_controls_available(runtime_fence_mode):
            return
        if view_3d:
            edges = fence_3d_edges(
                fence,
                origin_x=view_origin_x,
                origin_y=view_origin_y,
                scale=view_scale,
                azimuth_deg=view_azimuth_deg,
            )
            fence_3d_drag_handles = pick_3d_fence_edge(edges, event.x, event.y)
            if fence_3d_drag_handles is not None:
                fence_3d_drag_last = (float(event.x), float(event.y))
                view_rotate_x = None
            else:
                fence_3d_drag_last = None
                begin_view_rotate(event)
            return
        xy_drag_handle = xy_handle_at(event.x, event.y)

    def move_xy_drag(event: tk.Event) -> None:
        if view_3d:
            nonlocal fence_3d_drag_last
            if fence_3d_drag_handles is None or fence_3d_drag_last is None:
                move_view_rotate(event)
                return
            current = (float(event.x), float(event.y))
            adjust_3d_fence_edge(
                fence,
                fence_3d_drag_handles,
                current[0] - fence_3d_drag_last[0],
                current[1] - fence_3d_drag_last[1],
                scale=view_scale,
                azimuth_deg=view_azimuth_deg,
                limit_radius=fence_radius,
            )
            fence_3d_drag_last = current
            xy_drag_label.configure(
                text=(
                    f"X [{fence['x_min']:.2f}, {fence['x_max']:.2f}]  "
                    f"Y [{fence['y_min']:.2f}, {fence['y_max']:.2f}]  "
                    f"Z [{fence['z_min']:.2f}, {fence['z_max']:.2f}] m"
                )
            )
            draw_fence()
            return
        if xy_drag_handle is None:
            return
        x, y = canvas_to_world(event.x, event.y)
        adjust_xy_fence_handle(fence, x, y, xy_drag_handle, limit_radius=fence_radius)
        xy_drag_label.configure(
            text=(
                f"X [{fence['x_min']:.2f}, {fence['x_max']:.2f}] m    "
                f"Y [{fence['y_min']:.2f}, {fence['y_max']:.2f}] m"
            )
        )
        draw_fence()

    def finish_xy_drag(_event: tk.Event) -> None:
        nonlocal xy_drag_handle, fence_3d_drag_handles, fence_3d_drag_last
        if view_3d:
            if fence_3d_drag_handles is not None:
                publish_session("update")
            fence_3d_drag_handles = None
            fence_3d_drag_last = None
            finish_view_rotate(_event)
            return
        if xy_drag_handle is not None:
            xy_drag_handle = None
            publish_session("update")

    def altitude_to_canvas(z: float) -> float:
        return 94.0 - max(0.0, min(2.0 * fence_radius, z)) / (2.0 * fence_radius) * 80.0

    def canvas_to_altitude(y: float) -> float:
        return round(
            max(0.0, min(2.0 * fence_radius, (94.0 - y) / 80.0 * 2.0 * fence_radius)),
            2,
        )

    def begin_altitude_drag(event: tk.Event) -> None:
        nonlocal altitude_drag_edge
        if not fence_controls_available(runtime_fence_mode):
            return
        upper_y = altitude_to_canvas(fence["z_max"])
        lower_y = altitude_to_canvas(fence["z_min"])
        if abs(event.y - upper_y) <= 10.0:
            altitude_drag_edge = "z_max"
        elif abs(event.y - lower_y) <= 10.0:
            altitude_drag_edge = "z_min"

    def move_altitude_drag(event: tk.Event) -> None:
        if altitude_drag_edge is None:
            return
        value = canvas_to_altitude(event.y)
        if altitude_drag_edge == "z_max":
            fence["z_max"] = max(value, fence["z_min"] + 0.05)
        else:
            fence["z_min"] = min(value, fence["z_max"] - 0.05)
        draw_fence()
        draw_altitude_fence()

    def finish_altitude_drag(_event: tk.Event) -> None:
        nonlocal altitude_drag_edge
        if altitude_drag_edge is not None:
            altitude_drag_edge = None
            publish_session("update")

    view_rotate_x: float | None = None

    def begin_view_rotate(event: tk.Event) -> None:
        nonlocal view_rotate_x
        if not fence_controls_available(runtime_fence_mode):
            return
        if view_3d and event.x is not None:
            view_rotate_x = float(event.x)

    def move_view_rotate(event: tk.Event) -> None:
        nonlocal view_rotate_x, view_azimuth_deg
        if not view_3d or view_rotate_x is None or event.x is None:
            return
        # Match the natural grab-and-drag direction: moving the pointer right
        # rotates the scene as if the user turned the view to the left.
        view_azimuth_deg = (view_azimuth_deg - (float(event.x) - view_rotate_x) * 0.5) % 360.0
        view_rotate_x = float(event.x)
        draw_fence()

    def finish_view_rotate(_event: tk.Event) -> None:
        nonlocal view_rotate_x
        view_rotate_x = None

    draw_fence()
    canvas.bind("<ButtonPress-1>", begin_xy_drag)
    canvas.bind("<B1-Motion>", move_xy_drag)
    canvas.bind("<ButtonRelease-1>", finish_xy_drag)
    canvas.bind("<ButtonPress-2>", begin_view_rotate)
    canvas.bind("<B2-Motion>", move_view_rotate)
    canvas.bind("<ButtonRelease-2>", finish_view_rotate)
    altitude_canvas.bind("<ButtonPress-1>", begin_altitude_drag)
    altitude_canvas.bind("<B1-Motion>", move_altitude_drag)
    altitude_canvas.bind("<ButtonRelease-1>", finish_altitude_drag)
    tk.Label(
        side_panel,
        background=SURFACE,
        foreground=TEXT_MUTED,
        justify="left",
        anchor="w",
        text=(
            (
                "拖动三维围栏可见棱调整 X/Y/Z 边界\n"
                if view_3d
                else "拖动 XY 围栏边沿或角点，以及高度围栏上下边沿\n"
            )
            + "R 重置系统　·　Escape 退出"
        ),
        wraplength=398,
    ).pack(fill="x", pady=(14, 0))

    def push_payload(payload: dict, *, sequence_override: int | None = None) -> None:
        nonlocal sequence
        payload["sequence"] = sequence if sequence_override is None else sequence_override
        sequence += 1
        outlet.push_sample([json.dumps(payload, separators=(",", ":"))])

    def publish(event: SignalEvent) -> None:
        nonlocal pending_preflights, takeoff_prepare_sequence
        nonlocal takeoff_expected_runtime_ids
        nonlocal takeoff_animation_started_at, takeoff_animation_start_z
        nonlocal takeoff_animation_target_z
        if (
            event.signal == "takeoff"
            and event.phase != "stop"
            and runtime_flight_state not in {"airborne", "flying"}
        ):
            if takeoff_prepare_sequence is None:
                takeoff_prepare_sequence = sequence
                # The event loop processes keyboard events before its normal
                # runtime poll. Refresh once here so an already-publishing
                # bridge is visible during the first takeoff-preflight check.
                runtime_source.read_latest()
                takeoff_expected_runtime_ids = {
                    heartbeat.runtime_id for heartbeat in runtime_source.live_heartbeats()
                }
                pending_preflights = {}
                if not takeoff_expected_runtime_ids:
                    takeoff_prepare_sequence = None
                    safety_label.configure(text="尚未发现执行端状态流，请等待 bridge 就绪后重试")
                    return
                push_payload(
                    {
                        "task": args.task,
                        "signal": "takeoff_prepare",
                        "action": "takeoff",
                        "phase": "start",
                        "source_id": controller_source_id,
                        "fence": fence.copy(),
                    }
                )
                return
            if not pending_preflights:
                safety_label.configure(text="正在等待所有在线执行端完成起飞前自检")
                return
        if not (event.signal == "takeoff" and pending_preflights) and not confirm_control_event(
            event,
            runtime_flight_state=runtime_flight_state,
            confirm_takeoff=lambda: messagebox.askyesno(
                "确认无人机起飞",
                "确认桨叶区域已清空且电子围栏有效后，才允许 Q 起飞。",
                parent=root,
            ),
        ):
            safety_label.configure(text="本次起飞已取消，未发送 Q 信号")
            return
        payload = {
            "task": args.task,
            "_lsl_source_id": controller_source_id,
            "signal": event.signal,
            "action": event.action,
            "phase": event.phase,
            "value": event.value,
            "active": list(state.active),
            "timestamp": event.timestamp,
        }
        if event.signal == "takeoff" and event.phase != "stop":
            if not pending_preflights:
                return
            takeoff_animation_start_z = integrated_position[2]
            takeoff_animation_target_z = max(
                takeoff_animation_start_z,
                float(config.get("lifecycle", {}).get("takeoff_height", 0.6)),
            )
            takeoff_animation_started_at = time()
            challenges = tuple(pending_preflights.values())
            handled_preflight_ids.update(
                str(challenge.get("request_id", "")) for challenge in challenges
            )
            pending_preflights = {}
            takeoff_expected_runtime_ids = set()
            takeoff_prepare_sequence = None
            for challenge in challenges:
                endpoint_payload = dict(payload)
                endpoint_payload["takeoff_key_id"] = takeoff_signer.key_id
                endpoint_payload["fence"] = fence.copy()
                endpoint_payload["authorization"] = takeoff_signer.sign_challenge(challenge)
                push_payload(endpoint_payload)
            return
        push_payload(payload)

    def publish_session(
        phase: str,
        initial_position: list[float] | None = None,
        initialization_id: int | None = None,
    ) -> None:
        payload = {
            "task": args.task,
            "signal": "control_session",
            "action": "session",
            "phase": phase,
            "active": list(state.active),
            "fence": fence.copy(),
            "timestamp": time(),
        }
        if initial_position is not None:
            payload["initial_position"] = list(initial_position)
        if initialization_id is not None:
            payload["initialization_id"] = initialization_id
        push_payload(payload)

    def publish_alive() -> None:
        publish_session("alive")

    def confirm_airborne_exit() -> bool | None:
        """Return land-and-exit / exit-only / resume manual control."""
        dialog = tk.Toplevel(root)
        dialog.title("无人机尚未降落")
        dialog.transient(root)
        dialog.grab_set()
        choice: dict[str, bool | None] = {"value": None}
        tk.Label(
            dialog,
            text="当前遥测显示无人机仍在空中。",
            padx=24,
            pady=12,
        ).pack()

        def finish(value: bool | None) -> None:
            choice["value"] = value
            dialog.destroy()

        controls = tk.Frame(dialog)
        controls.pack(padx=16, pady=(0, 16))
        tk.Button(controls, text="降落并退出", command=lambda: finish(True)).pack(
            side="left", padx=4
        )
        tk.Button(controls, text="仅退出控制", command=lambda: finish(False)).pack(
            side="left", padx=4
        )
        tk.Button(controls, text="返回手动操控", command=lambda: finish(None)).pack(
            side="left", padx=4
        )
        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(None))
        root.wait_window(dialog)
        return choice["value"]

    def press(event: tk.Event) -> None:
        nonlocal integration_initialized, integrated_yaw, last_command_integration_at
        nonlocal actual_position_known, last_actual_position_at
        nonlocal visual_position, visual_frame_count, visual_update_rate_hz
        nonlocal uwb_residual_rms_m, uwb_filter_rejection_count, localization_source
        nonlocal uwb_fix_rejection_count, uwb_fix_quality_reason
        nonlocal uwb_position_quality
        nonlocal uwb_fix_geometry_condition
        nonlocal uwb_line_of_sight_count, uwb_last_measurement_count, uwb_measurement_count
        nonlocal uwb_anchor_calibration_dirty
        nonlocal runtime_reset_notice_pending
        nonlocal manual_control_after_localization_loss
        nonlocal takeoff_animation_started_at
        if event.keysym == "Escape":
            close()
            return
        integrate_command_position(time())
        emitted = state.key_down(event.keysym)
        if emitted:
            if emitted.signal == "reset":
                integrated_position[:] = (0.0, 0.0, 0.0)
                actual_position[:] = (0.0, 0.0, 0.0)
                actual_position_known = False
                last_actual_position_at = 0.0
                visual_position = None
                visual_frame_count = None
                visual_update_rate_hz = None
                uwb_residual_rms_m = None
                uwb_filter_rejection_count = None
                uwb_fix_rejection_count = None
                uwb_fix_quality_reason = None
                uwb_position_quality = None
                uwb_fix_geometry_condition = None
                uwb_line_of_sight_count = None
                uwb_last_measurement_count = None
                uwb_measurement_count = None
                uwb_anchor_calibration_dirty = False
                localization_source = None
                integrated_yaw = 0.0
                takeoff_animation_started_at = None
                integration_initialized = False
                last_command_integration_at = time()
                runtime_reset_notice_pending = True
                manual_control_after_localization_loss = False
                manual_control_banner.grid_remove()
            publish(emitted)

    def release(event: tk.Event) -> None:
        integrate_command_position(time())
        emitted = state.key_up(event.keysym)
        if emitted:
            publish(emitted)

    def publish_localization_manual_control() -> None:
        push_payload(
            {
                "task": args.task,
                "_lsl_source_id": controller_source_id,
                "signal": "manual_control",
                "action": "manual_control",
                "phase": "start",
            }
        )

    localization_safety_alert = LocalizationSafetyAlertDialog(
        root,
        on_manual_control=publish_localization_manual_control,
    )

    def tick() -> None:
        nonlocal last_alive_announce, last_telemetry_at, battery_percent, visual_position
        nonlocal bridge_position, last_bridge_position_at
        nonlocal actual_position_known, last_actual_position_at
        nonlocal visual_frame_count, visual_update_rate_hz, uwb_residual_rms_m
        nonlocal uwb_filter_rejection_count
        nonlocal uwb_fix_rejection_count, uwb_fix_quality_reason
        nonlocal uwb_position_quality
        nonlocal uwb_fix_geometry_condition
        nonlocal uwb_line_of_sight_count, uwb_last_measurement_count, uwb_measurement_count
        nonlocal uwb_anchor_calibration_dirty
        nonlocal mission_pad_enabled, mission_pad_source, localization_source
        nonlocal integration_initialized, integrated_yaw, runtime_id, runtime_endpoint_id
        nonlocal runtime_flight_state
        nonlocal pending_preflights, takeoff_prepare_sequence
        nonlocal takeoff_expected_runtime_ids
        nonlocal runtime_visual_lock, runtime_fence_mode
        nonlocal xy_drag_handle, altitude_drag_edge
        nonlocal fence_3d_drag_handles, fence_3d_drag_last, view_rotate_x
        nonlocal manual_control_after_localization_loss
        nonlocal runtime_reset_notice_pending
        nonlocal last_visual_stream_at, visual_stream_had_frame
        nonlocal session_initialized, session_generation
        nonlocal last_command_integration_at
        nonlocal pending_land_exit, closing
        nonlocal localization_alert_key
        now = time()
        localization_safety_alert.poll()
        integrate_command_position(now)
        if session_initialized and now - last_alive_announce >= 0.5:
            publish_alive()
            last_alive_announce = now
        for event in state.updates():
            publish(event)
        runtime_heartbeat = runtime_source.read_latest()
        if runtime_heartbeat is not None:
            first_runtime_heartbeat = runtime_id is None
            restarted, session_position = runtime_session_transition(
                runtime_id,
                runtime_heartbeat.runtime_id,
                runtime_heartbeat.position,
            )
            runtime_id = runtime_heartbeat.runtime_id
            runtime_endpoint_id = runtime_heartbeat.endpoint_id
            runtime_flight_state = runtime_heartbeat.flight_state
            runtime_visual_lock = runtime_heartbeat.visual_lock
            previous_fence_mode = runtime_fence_mode
            runtime_fence_mode = runtime_heartbeat.fence_mode
            if runtime_fence_mode != previous_fence_mode:
                available = fence_controls_available(runtime_fence_mode)
                canvas.configure(
                    state="normal" if available else "disabled",
                    background=SURFACE_MUTED if available else "#e5e7eb",
                )
                altitude_canvas.configure(
                    state="normal" if available else "disabled",
                    background=SURFACE_MUTED if available else "#e5e7eb",
                )
                xy_drag_label.configure(
                    text=("围栏配置不可用：执行端处于无围栏手动控制模式" if not available else "")
                )
                if not available:
                    xy_drag_handle = None
                    altitude_drag_edge = None
                    fence_3d_drag_handles = None
                    fence_3d_drag_last = None
                    view_rotate_x = None
                    manual_control_banner.configure(
                        text="无围栏手动控制模式  ·  所有围栏约束与配置均已禁用",
                        background="#92400e",
                    )
                    manual_control_banner.grid()
                elif not manual_control_after_localization_loss:
                    manual_control_banner.grid_remove()
            if restarted:
                # A new runtime identity defines a new coordinate origin. The
                # heartbeat is the first state signal of that session, so use
                # its position as the datum immediately. Waiting for a
                # separate telemetry packet here leaves the command marker at
                # reset forever when that stream is delayed or reconnecting.
                assert session_position is not None
                integrated_position[:] = session_position
                actual_position[:] = session_position
                actual_position_known = False
                last_actual_position_at = 0.0
                bridge_position = None
                last_bridge_position_at = 0.0
                integrated_yaw = 0.0
                integration_initialized = True
                visual_position = None
                visual_frame_count = None
                visual_update_rate_hz = None
                uwb_residual_rms_m = None
                uwb_filter_rejection_count = None
                uwb_fix_rejection_count = None
                uwb_fix_quality_reason = None
                uwb_position_quality = None
                uwb_fix_geometry_condition = None
                uwb_line_of_sight_count = None
                uwb_last_measurement_count = None
                uwb_measurement_count = None
                uwb_anchor_calibration_dirty = False
                mission_pad_enabled = False
                mission_pad_source = None
                localization_source = None
                runtime_reset_notice_pending = True
                manual_control_after_localization_loss = False
                manual_control_banner.grid_remove()
                last_visual_stream_at = 0.0
                visual_panel.set_disconnected(had_frame=visual_stream_had_frame)
                for event in state.release_all():
                    publish(event)
                last_command_integration_at = now
                safety_label.configure(
                    text="运行端已重启：已建立新会话基准",
                    foreground="#b45309",
                )
            elif first_runtime_heartbeat:
                # The first heartbeat is the controller's only guaranteed
                # datum for UWB runs, which do not receive a separate position
                # telemetry packet. Initialize once; never overwrite the
                # command-integrated trajectory on later heartbeats.
                initial = list(runtime_heartbeat.position or (0.0, 0.0, 0.0))
                integrated_position[:] = initial
                actual_position[:] = initial
                integrated_yaw = 0.0
                integration_initialized = True
                last_command_integration_at = now
            if runtime_heartbeat.battery is not None:
                battery_percent = round(runtime_heartbeat.battery)
        if takeoff_prepare_sequence is not None and takeoff_expected_runtime_ids:
            live_heartbeats = runtime_source.live_heartbeats()
            missing_runtimes = missing_takeoff_runtimes(
                live_heartbeats,
                takeoff_expected_runtime_ids,
            )
            matched, failed = matching_takeoff_preflights(
                live_heartbeats,
                takeoff_expected_runtime_ids,
                takeoff_prepare_sequence,
            )
            pending_preflights.update(
                {
                    runtime: challenge
                    for runtime, challenge in matched.items()
                    if str(challenge.get("request_id", "")) not in handled_preflight_ids
                }
            )
            if missing_runtimes:
                pending_preflights = {}
                takeoff_expected_runtime_ids = set()
                takeoff_prepare_sequence = None
                safety_label.configure(
                    text=f"{len(missing_runtimes)} 个执行端状态流中断，本次同步起飞已取消"
                )
            elif failed:
                pending_preflights = {}
                takeoff_expected_runtime_ids = set()
                takeoff_prepare_sequence = None
                safety_label.configure(text="至少一个执行端起飞前自检失败，未发送起飞授权")
            elif takeoff_expected_runtime_ids <= pending_preflights.keys():
                count = len(pending_preflights)
                if messagebox.askyesno(
                    "确认无人机起飞",
                    f"{count} 个执行端已完成起飞前自检，是否同步起飞？",
                    parent=root,
                ):
                    publish(SignalEvent("takeoff", "takeoff", "start", 1.0, time()))
                else:
                    handled_preflight_ids.update(
                        str(challenge.get("request_id", ""))
                        for challenge in pending_preflights.values()
                    )
                    pending_preflights = {}
                    takeoff_expected_runtime_ids = set()
                    takeoff_prepare_sequence = None
        notice = safety_notice_source.read_latest(runtime_endpoint_id)
        if notice is not None and notice.get("event") in {
            "localization_lost",
            "manual_control_required",
        }:
            notice_key = (
                str(notice.get("locked_source", "unknown")),
                str(notice.get("timestamp", "")),
                str(notice.get("localization_source", "")),
            )
            if notice_key != localization_alert_key:
                localization_alert_key = notice_key
                localization_safety_alert.request(notice)
            low_battery_window = bool(notice.get("allow_control_during_countdown", False))
            manual_control_banner.configure(
                text=(
                    "电量过低  ·  20 秒内仍可操控控制界面，随后自动降落"
                    if low_battery_window
                    else "自动控制已停止  ·  请在 20 秒内进入手动操控，否则将保护性降落"
                ),
                background="#991b1b",
            )
            manual_control_banner.grid()
            safety_label.configure(
                text=(
                    "低电量：20 秒倒计时结束后将自动保护性降落"
                    if low_battery_window
                    else "自动控制异常：20 秒倒计时结束后将自动保护性降落"
                ),
                foreground="#991b1b",
            )
        elif notice is not None and notice.get("event") == "manual_control_enabled":
            manual_control_after_localization_loss = True
            manual_control_banner.configure(
                text="手动控制模式  ·  定位已失效  ·  自动围栏 / GO 已禁用",
                background=DANGER,
            )
            manual_control_banner.grid()
        elif notice is not None and notice.get("event") == "speed_clamped":
            axis = notice.get("axis", "unknown")
            applied = float(notice.get("applied", 0.0))
            if axis in bridge_axis_speed_limits:
                bridge_axis_speed_limits[axis] = min(max_linear_speed, abs(applied))
            safety_label.configure(
                text=f"真机安全限速：{axis} 已截断至 {applied:.2f} m/s",
                foreground="#b45309",
            )
        # Drain discovery immediately, but never display a visual source until
        # a runtime heartbeat has established the exact execution identity.
        visual_stream_frame = visual_stream_source.read_latest(runtime_id or "")
        if visual_stream_frame is not None:
            visual_panel.update(visual_stream_frame)
            last_visual_stream_at = now
            visual_stream_had_frame = True
        elif now - last_visual_stream_at > 1.25:
            visual_panel.set_disconnected(had_frame=visual_stream_had_frame)
        telemetry = telemetry_source.read_latest(runtime_endpoint_id)
        fence_estimate = fence_estimate_source.read_latest(runtime_endpoint_id)
        if fence_estimate is not None and session_initialized:
            localization_source = fence_estimate.source
            manual_control_after_localization_loss = (
                fence_estimate.manual_control_after_localization_loss
            )
            if manual_control_after_localization_loss:
                manual_control_banner.grid()
            elif notice is None or notice.get("event") not in {
                "localization_lost",
                "manual_control_required",
                "manual_control_enabled",
            }:
                manual_control_banner.grid_remove()
            if fence_estimate.mission_pad_enabled:
                mission_pad_enabled = True
                mission_pad_source = (
                    "mission_pad"
                    if fence_estimate.mission_pad_position is not None
                    else "mission_pad_unavailable"
                )
            elif mission_pad_enabled:
                mission_pad_enabled = False
                mission_pad_source = None
            if is_uwb_task and fence_estimate.uwb_position is not None:
                visual_position = list(fence_estimate.uwb_position)
            elif fence_estimate.visual_position is not None:
                visual_position = list(fence_estimate.visual_position)
            if not is_uwb_task:
                bridge_position = (
                    None if fence_estimate.position is None else list(fence_estimate.position)
                )
                if bridge_position is not None:
                    last_bridge_position_at = now
                pad_actual = mission_pad_actual_position(fence_estimate)
                if pad_actual is not None:
                    actual_position[:] = pad_actual
                    actual_position_known = True
                    last_actual_position_at = now
                elif fence_estimate.mission_pad_enabled:
                    actual_position_known = False
            if is_uwb_task:
                visual_frame_count = fence_estimate.uwb_sample_count
                visual_update_rate_hz = fence_estimate.uwb_update_rate_hz
                uwb_residual_rms_m = fence_estimate.uwb_residual_rms_m
                uwb_filter_rejection_count = fence_estimate.uwb_filter_rejection_count
                uwb_fix_rejection_count = fence_estimate.uwb_fix_rejection_count
                uwb_fix_quality_reason = fence_estimate.uwb_fix_quality_reason
                uwb_position_quality = fence_estimate.uwb_position_quality
                uwb_fix_geometry_condition = fence_estimate.uwb_fix_geometry_condition
                uwb_line_of_sight_count = fence_estimate.uwb_line_of_sight_count
                uwb_last_measurement_count = fence_estimate.uwb_last_measurement_count
                uwb_measurement_count = fence_estimate.uwb_measurement_count
                uwb_anchor_calibration_dirty = fence_estimate.uwb_anchor_calibration_dirty
                if fence_estimate.truth_position is not None:
                    actual_position[:] = fence_estimate.truth_position
                    actual_position_known = True
            else:
                visual_frame_count = fence_estimate.visual_frame_count
                visual_update_rate_hz = fence_estimate.visual_update_rate_hz
        if bridge_position is not None and now - last_bridge_position_at > 1.0:
            bridge_position = None
        if actual_position_known and not is_uwb_task and now - last_actual_position_at > 1.0:
            actual_position_known = False
        if telemetry is not None:
            measured_position = [
                telemetry.x / 100.0,
                telemetry.y / 100.0,
                telemetry.tof / 100.0,
            ]
            if not integration_initialized and not is_uwb_task:
                integrated_position[:] = measured_position
                integrated_yaw = math.radians(telemetry.yaw)
                integration_initialized = True
            if runtime_reset_notice_pending:
                runtime_reset_notice_pending = False
                safety_label.configure(text="")
            battery_percent = telemetry.bat
            last_telemetry_at = now
            landing_height = (
                visual_position[2]
                if is_uwb_task and visual_position is not None
                else measured_position[2]
            )
            if pending_land_exit and landing_height <= max(0.10, fence["z_min"] + 0.03):
                publish_session("stop")
                pending_land_exit = False
                closing = True
                root.destroy()
                return
        telemetry_fresh = last_telemetry_at > 0.0 and now - last_telemetry_at <= 1.0
        draw_battery(battery_percent, telemetry_fresh)
        if telemetry_fresh:
            if is_uwb_task and visual_position is not None:
                display_x, display_y = position_to_display_xy(
                    *visual_position[:2], localization_source
                )
                telemetry_label.configure(
                    text=(
                        f"UWB-KF  X {display_x:.2f} m  Y {display_y:.2f} m\n"
                        f"Z {visual_position[2]:.2f} m"
                    ),
                    foreground="#166534",
                    background=SURFACE,
                    font=("TkDefaultFont", 10, "normal"),
                )
            elif not actual_position_known:
                telemetry_label.configure(
                    text=(
                        "遥测已连接\nMission Pad 定位不可用"
                        if mission_pad_enabled
                        else "遥测已连接\n实际定位不可用"
                    ),
                    foreground="#b45309",
                    background=SURFACE,
                    font=("TkDefaultFont", 10, "normal"),
                )
            else:
                display_x, display_y = position_to_display_xy(
                    *actual_position[:2],
                    "mission_pad" if mission_pad_enabled else localization_source,
                )
                telemetry_label.configure(
                    text=(
                        f"遥测已连接  X {display_x:.2f} m  Y {display_y:.2f} m\n"
                        f"{'Mission Pad' if mission_pad_enabled else '定位'} Z "
                        f"{actual_position[2]:.2f} m"
                    ),
                    foreground="#166534",
                    background=SURFACE,
                    font=("TkDefaultFont", 10, "normal"),
                )
        else:
            interrupted = battery_percent is not None
            telemetry_label.configure(
                text="遥测中断" if interrupted else "等待无人机遥测",
                foreground="#991b1b" if interrupted else TEXT_MUTED,
                background="#fee2e2" if interrupted else SURFACE,
                font=("TkDefaultFont", 12, "bold") if interrupted else ("TkDefaultFont", 10),
            )
        draw_fence()
        draw_altitude_fence()
        mission_pad_status = mission_pad_status_text(
            mission_pad_enabled,
            mission_pad_source,
            runtime_flight_state,
        )
        if is_uwb_task:
            rate_text = (
                "未知" if visual_update_rate_hz is None else f"{visual_update_rate_hz:.0f} Hz"
            )
            residual_text = "--" if uwb_residual_rms_m is None else f"{uwb_residual_rms_m:.3f} m"
            rejection_text = (
                "--" if uwb_fix_rejection_count is None else str(uwb_fix_rejection_count)
            )
            quality_labels = {
                "id": "ID",
                "geometry": "几何异常",
                "information": "信息退化",
                "covariance": "协方差过大",
                "residual": "残差异常",
                "redundancy": "冗余不一致",
                "insufficient_ranges": "链路不足",
                "solver": "解算失败",
                "unavailable": "不可用",
            }
            quality_text = quality_labels.get(
                uwb_fix_quality_reason or "unavailable",
                uwb_fix_quality_reason or "不可用",
            )
            if uwb_position_quality == "id":
                control_quality_text = "控制门：通过"
                quality_tag = "quality_pass"
            elif uwb_position_quality == "partial":
                los_text = (
                    "--"
                    if uwb_line_of_sight_count is None or uwb_last_measurement_count is None
                    else f"{uwb_line_of_sight_count}/{uwb_last_measurement_count}"
                )
                control_quality_text = f"部分链路与预测相合（LOS {los_text}），已校正"
                quality_tag = "quality_partial"
            else:
                los_text = (
                    "--"
                    if uwb_line_of_sight_count is None or uwb_last_measurement_count is None
                    else f"{uwb_line_of_sight_count}/{uwb_last_measurement_count}"
                )
                control_quality_text = f"NLOS/链路不足（LOS {los_text}），控制已截断"
                quality_tag = "quality_stop"
            control_tag = quality_tag
            geometry_text = (
                "--" if uwb_fix_geometry_condition is None else f"{uwb_fix_geometry_condition:.1f}"
            )
            calibration_text = "待重新标定" if uwb_anchor_calibration_dirty else "已标定"
            sample_text = (
                "等待数据" if visual_frame_count is None else f"累计 {visual_frame_count} 次"
            )
            configure_visual_status(
                [
                    f"飞行状态：{runtime_flight_state or '未知'}",
                    f"UWB 定位：{rate_text}，{sample_text}",
                    f"锁定状态：{'已锁定' if runtime_visual_lock else '未锁定'}",
                    f"解质量：{quality_text}，几何 {geometry_text} | {calibration_text}",
                    control_quality_text,
                    f"残差 {residual_text} | 解拒绝 {rejection_text}",
                ],
                {3: quality_tag, 4: control_tag},
            )
        elif visual_frame_count is None:
            map_status = "绘制中" if runtime_flight_state == "airborne" else "等待 airborne"
            configure_visual_status(
                [
                    f"飞行状态：{runtime_flight_state or '未知'}",
                    f"锁定状态：{'已锁定' if runtime_visual_lock else '未锁定'}"
                    f"{f' | {mission_pad_status}' if mission_pad_status else ''}",
                    f"地图状态：{map_status}",
                    "视觉状态：等待数据",
                ]
            )
        else:
            rate_text = (
                "未知" if visual_update_rate_hz is None else f"{visual_update_rate_hz:.0f} Hz"
            )
            map_status = "绘制中" if runtime_flight_state == "airborne" else "等待 airborne"
            configure_visual_status(
                [
                    f"飞行状态：{runtime_flight_state or '未知'}",
                    f"锁定状态：{'已锁定' if runtime_visual_lock else '未锁定'}"
                    f"{f' | {mission_pad_status}' if mission_pad_status else ''}",
                    f"地图状态：{map_status}",
                    f"视觉定位：{rate_text}，累计 {visual_frame_count} 帧",
                ]
            )
        root.after(max(1, int(args.interval * 1000)), tick)

    def close() -> None:
        nonlocal pending_land_exit, closing
        if closing:
            return
        close_height = (
            visual_position[2]
            if is_uwb_task and visual_position is not None
            else actual_position[2]
        )
        if args.task in {"quadrotor_hover", "quadrotor_uwb"} and close_height > max(
            0.10, fence["z_min"] + 0.03
        ):
            choice = confirm_airborne_exit()
            if choice is None:
                return
            if choice:
                pending_land_exit = True
                land_event = state.key_down("e")
                if land_event is not None:
                    publish(land_event)
                return
            for event in state.release_all():
                publish(event)
            closing = True
            root.destroy()
            return
        for event in state.release_all():
            publish(event)
        publish_session("stop")
        closing = True
        root.destroy()

    root.bind("<KeyPress>", press)
    root.bind("<KeyRelease>", release)
    root.protocol("WM_DELETE_WINDOW", close)
    session_generation += 1
    publish_session("start", initialization_id=session_generation)
    root.after(0, tick)
    root.update_idletasks()
    root.resizable(False, False)
    root.deiconify()
    root.focus_force()
    root.mainloop()


if __name__ == "__main__":
    main()
