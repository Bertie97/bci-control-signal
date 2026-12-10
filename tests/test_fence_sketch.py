import numpy as np
import pytest
from shapely import Polygon

from bci_control_signal.fence.sketch_geometry import outer_contour, primitive_points


def rect(a, b):
    return dict(kind="rectangle", points=[a, b])


def test_union_preserves_concavity_and_fills_only_inner_holes():
    outline = outer_contour([rect([0, 0], [100, 50]), rect([0, 0], [50, 100])])
    assert Polygon(outline).area == pytest.approx(7500)
    # Frame made of four overlapping bars: only the exterior is retained.
    frame = [
        rect([0, 0], [100, 10]),
        rect([0, 90], [100, 100]),
        rect([0, 0], [10, 100]),
        rect([90, 0], [100, 100]),
    ]
    assert Polygon(outer_contour(frame)).area == pytest.approx(10000)


def test_lines_form_closed_regions_and_open_external_lines_fail():
    points = [[0, 0], [100, 0], [0, 100]]
    lines = [
        dict(kind="line", points=[a, b])
        for a, b in zip(points, points[1:] + points[:1], strict=True)
    ]
    assert Polygon(outer_contour(lines)).area == pytest.approx(5000)
    with pytest.raises(ValueError, match="open"):
        outer_contour(lines[:-1])
    with pytest.raises(ValueError, match="open"):
        outer_contour(lines + [dict(kind="line", points=[[0, 0], [-10, -10]])])


def test_disconnected_or_point_connected_regions_are_not_bridged():
    for point in ([200, 0], [100, 100]):
        with pytest.raises(ValueError, match="disconnected"):
            outer_contour([rect([0, 0], [100, 100]), rect(point, [300, 300])])


@pytest.mark.parametrize("kind", ["rectangle", "ellipse", "rounded"])
def test_primitives_have_expected_bounds_and_valid_contours(kind):
    item = dict(kind=kind, points=[[-100, -50], [100, 50]])
    points = primitive_points(item)
    assert np.ptp(points, axis=0) == pytest.approx([200, 100])
    assert Polygon(outer_contour([item])).is_valid
    if kind == "ellipse":
        assert Polygon(points).area == pytest.approx(np.pi * 100 * 50, rel=0.002)


def test_bezier_pen_closed_curve_and_open_path():
    item = dict(
        kind="pen",
        closed=True,
        nodes=[
            dict(point=[0, 0], handle=[30, 0]),
            dict(point=[100, 100], handle=[0, 30]),
            dict(point=[0, 100], handle=[0, 0]),
        ],
    )
    points = primitive_points(item)
    assert len(points) > 3
    assert Polygon(outer_contour([item])).is_valid
    item["closed"] = False
    with pytest.raises(ValueError, match="open"):
        outer_contour([item])


def test_curve_boundary_limit_and_protocol_validation():
    from bci_control_signal.fence.geometry import validate

    angles = np.linspace(0, 2 * np.pi, 256, endpoint=False)
    points = np.column_stack((100 * np.cos(angles), 100 * np.sin(angles))).tolist()
    z = dict(
        id="z",
        name="curve",
        kind="extrusion",
        color="green",
        pose_mm_deg=[0] * 6,
        height_mm=[100],
        polygon_mm=points,
    )
    validate(dict(version=1, enabled=False, zones=[z]))
    z["polygon_mm"] = points + [points[0]]
    with pytest.raises(ValueError, match="256"):
        validate(dict(version=1, enabled=False, zones=[z]))
