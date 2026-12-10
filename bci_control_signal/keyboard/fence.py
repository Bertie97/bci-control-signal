"""Pure helpers for the control-side safety fence display."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping


def fence_contains(fence: Mapping[str, float], x: float, y: float, z: float | None = None) -> bool:
    horizontal = fence["x_min"] <= x <= fence["x_max"] and fence["y_min"] <= y <= fence["y_max"]
    if z is None:
        return horizontal
    return horizontal and fence["z_min"] <= z <= fence["z_max"]


def fence_display_color(
    fence: Mapping[str, float],
    x: float,
    y: float,
    z: float | None = None,
    *,
    position_known: bool,
) -> str:
    if not position_known:
        return "#9ca3af"
    return "#7c3aed" if fence_contains(fence, x, y, z) else "#dc2626"


def adjust_xy_fence_handle(
    fence: MutableMapping[str, float],
    x: float,
    y: float,
    handle: tuple[str, ...],
    *,
    minimum_span: float = 0.05,
    limit_radius: float = 2.0,
) -> None:
    """Move one XY edge or corner while preserving a non-zero rectangle.

    ``handle`` is either an edge name (``x_min``, ``x_max``, ``y_min`` or
    ``y_max``) or a two-item corner tuple containing one X and one Y bound.
    Keeping this operation pure makes the GUI interaction easy to test and
    prevents an accidental drag from inverting the safety fence.
    """
    if minimum_span <= 0:
        raise ValueError("minimum_span must be positive")
    if limit_radius <= 0:
        raise ValueError("limit_radius must be positive")
    if len(handle) == 1:
        key = handle[0]
        if key == "x_min":
            fence[key] = max(-limit_radius, min(float(x), fence["x_max"] - minimum_span))
        elif key == "x_max":
            fence[key] = min(limit_radius, max(float(x), fence["x_min"] + minimum_span))
        elif key == "y_min":
            fence[key] = max(-limit_radius, min(float(y), fence["y_max"] - minimum_span))
        elif key == "y_max":
            fence[key] = min(limit_radius, max(float(y), fence["y_min"] + minimum_span))
        else:
            raise ValueError(f"unknown XY fence handle: {key}")
        return
    if len(handle) != 2:
        raise ValueError("XY fence handle must contain one edge or one corner")
    x_key, y_key = handle
    if x_key not in {"x_min", "x_max"} or y_key not in {"y_min", "y_max"}:
        raise ValueError(f"invalid XY fence corner: {handle}")
    adjust_xy_fence_handle(
        fence, x, y, (x_key,), minimum_span=minimum_span, limit_radius=limit_radius
    )
    adjust_xy_fence_handle(
        fence, x, y, (y_key,), minimum_span=minimum_span, limit_radius=limit_radius
    )
