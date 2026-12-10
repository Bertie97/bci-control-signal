import pytest

from bci_control_signal.keyboard.fence import (
    adjust_xy_fence_handle,
    fence_contains,
    fence_display_color,
)

FENCE = {
    "x_min": -1.0,
    "x_max": 1.0,
    "y_min": -0.5,
    "y_max": 0.5,
    "z_min": 0.2,
    "z_max": 1.0,
}


def test_fence_contains_includes_boundary() -> None:
    assert fence_contains(FENCE, 1.0, 0.5, 1.0)
    assert not fence_contains(FENCE, 1.01, 0.0)
    assert not fence_contains(FENCE, 0.0, 0.0, 1.01)


def test_fence_color_reflects_actual_position_validity() -> None:
    assert fence_display_color(FENCE, 0.0, 0.0, 0.6, position_known=True) == "#7c3aed"
    assert fence_display_color(FENCE, 0.0, 0.0, 1.1, position_known=True) == "#dc2626"
    assert fence_display_color(FENCE, 0.0, 0.0, position_known=False) == "#9ca3af"


def test_corner_handle_changes_width_and_height_together() -> None:
    fence = dict(FENCE)
    adjust_xy_fence_handle(fence, 0.4, 0.6, ("x_max", "y_max"))

    assert fence["x_max"] == 0.4
    assert fence["y_max"] == 0.6
    assert fence["x_min"] < fence["x_max"]
    assert fence["y_min"] < fence["y_max"]


def test_corner_handle_preserves_minimum_span() -> None:
    fence = dict(FENCE)
    adjust_xy_fence_handle(fence, 2.0, 2.0, ("x_min", "y_min"))

    assert fence["x_max"] - fence["x_min"] == pytest.approx(0.05)
    assert fence["y_max"] - fence["y_min"] == pytest.approx(0.05)


def test_xy_drag_is_clamped_to_configured_radius() -> None:
    fence = dict(FENCE)

    adjust_xy_fence_handle(fence, -9.0, 9.0, ("x_min", "y_max"), limit_radius=2.0)

    assert fence["x_min"] == -2.0
    assert fence["y_max"] == 2.0
