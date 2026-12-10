"""Direct 3D editing: real projection, surface picks, anchored extrusion, no sends."""

import copy
from types import SimpleNamespace

import numpy as np
import pytest
from matplotlib.figure import Figure

from bci_control_signal.fence.geometry import rotation, validate
from bci_control_signal.fence.interaction import GraphicalEditing, cap_faces, ray_hit
from bci_control_signal.fence.sketch_geometry import box_to_extrusion


def zone(kind="extrusion"):
    z = dict(
        id="z", name="Zone", kind=kind, color="green", pose_mm_deg=[0.0, 0.0, 500.0, 0.0, 0.0, 0.0]
    )
    if kind == "sphere":
        z["radius_mm"] = [100.0]
    else:
        z.update(
            height_mm=[200.0],
            polygon_mm=[[-100.0, -100.0], [100.0, -100.0], [100.0, 100.0], [-100.0, 100.0]],
        )
    return z


def editor(z):
    ed = GraphicalEditing()
    fig = Figure(figsize=(8, 6))
    ed.ax = fig.add_subplot(111, projection="3d")
    ed.ax.set(xlim=(-500, 500), ylim=(-500, 500), zlim=(0, 1000))
    ed.ax.set_box_aspect((1, 1, 1))
    ed.scene = dict(version=1, enabled=False, zones=[z])
    ed.selected = "z"
    ed.drag = None
    ed.list = SimpleNamespace(selection_set=lambda _: None)
    ed.select = lambda: None
    ed.draw = lambda: None
    ed.canvas = SimpleNamespace(draw_idle=lambda: None)
    return ed


def event(ed, xy, button=1):
    return SimpleNamespace(inaxes=ed.ax, button=button, x=float(xy[0]), y=float(xy[1]))


def test_screen_plane_translation_matches_mouse_at_oblique_view():
    ed = editor(zone())
    ed.ax.view_init(35, 68)
    center = np.array(ed.scene["zones"][0]["pose_mm_deg"][:3])
    start = ed.project(center)
    ed.pointer_down(event(ed, start))
    assert ed.drag["action"] == "move"
    ed.pointer_move(event(ed, start + [40, -25]))
    moved = ed.scene["zones"][0]["pose_mm_deg"][:3]
    assert ed.project(moved) == pytest.approx(start + [40, -25])
    validate(ed.scene)
    ed.pointer_up(None)
    assert ed.drag is None


def test_top_drag_anchors_bottom_and_changes_height():
    ed = editor(zone())
    start = ed.project([50, 0, 600])
    ed.pointer_down(event(ed, start))
    assert ed.drag["action"] == "height"
    before = copy.deepcopy(ed.scene["zones"][0])
    ed.pointer_move(event(ed, start + ed.drag["vector"]))
    after = ed.scene["zones"][0]
    assert after["height_mm"][0] == pytest.approx(300)
    assert after["pose_mm_deg"][2] - after["height_mm"][0] / 2 == pytest.approx(
        before["pose_mm_deg"][2] - before["height_mm"][0] / 2
    )


def test_sphere_radius_and_empty_space_orbit():
    ed = editor(zone("sphere"))
    # Ray intersection selection uses the frontmost actual surface.
    center = ed.project([0, 0, 500])
    start = center + [20, 0]
    ed.pointer_down(event(ed, start))
    assert ed.drag["action"] == "radius"
    ed.pointer_move(event(ed, start + [20, 0]))
    assert ed.scene["zones"][0]["radius_mm"][0] > 100
    assert ed.scene["zones"][0]["pose_mm_deg"][:3] == [0, 0, 500]
    before = copy.deepcopy(ed.scene)
    ed.pointer_up(None)
    ed.pointer_down(event(ed, [0, 0]))
    assert ed.drag["action"] == "orbit"
    view = ed.ax.azim
    ed.pointer_move(event(ed, [30, 20]))
    assert ed.ax.azim != view
    assert ed.scene == before


def test_rotated_concave_cap_pick_excludes_missing_quadrant():
    z = zone()
    z["polygon_mm"] = [[-100, -100], [100, -100], [100, 0], [0, 0], [0, 100], [-100, 100]]
    z["pose_mm_deg"][3:] = [30, 20, 40]
    r = rotation(z["pose_mm_deg"][3:])
    center = np.array(z["pose_mm_deg"][:3])
    assert ray_hit(z, center + r @ [-50, 50, 500], -r[:, 2])[1] == "height"
    assert ray_hit(z, center + r @ [50, 50, 500], -r[:, 2]) is None
    assert len(cap_faces(z)) == 8


def test_box_migration_preserves_dimensions_and_pose():
    old = dict(
        id="z",
        kind="box",
        color="green",
        name="box",
        size_mm=[200, 300, 400],
        pose_mm_deg=[1, 2, 3, 10, 20, 30],
    )
    converted = box_to_extrusion(old)
    assert converted["height_mm"] == [400]
    assert converted["pose_mm_deg"] == old["pose_mm_deg"]
    assert np.ptp(converted["polygon_mm"], axis=0).tolist() == [200, 300]
    assert old["kind"] == "box"


def test_top_down_height_drag_has_usable_fallback():
    ed = editor(zone())
    ed.ax.view_init(90, 0)
    start = ed.project([60, 0, 600])
    ed.pointer_down(event(ed, start))
    assert ed.drag["action"] == "height"
    ed.pointer_move(event(ed, start + [0, 30]))
    z = ed.scene["zones"][0]
    assert z["height_mm"][0] > 200
    assert z["pose_mm_deg"][2] - z["height_mm"][0] / 2 == pytest.approx(400)


def test_nearest_surface_wins_and_outside_axes_can_orbit():
    ed = editor(zone("sphere"))
    ed.selected = None
    near = copy.deepcopy(ed.scene["zones"][0])
    near["id"] = "near"
    origin = ed.unproject(ed.project([0, 0, 500]), -100)
    direction = origin - np.array([0, 0, 500])
    near["pose_mm_deg"][:3] = (
        np.array([0, 0, 500]) + direction / np.linalg.norm(direction) * 250
    ).tolist()
    ed.scene["zones"].append(near)
    start = ed.project([0, 0, 500])
    ed.pointer_down(event(ed, start))
    assert ed.drag["original"]["id"] == "near"
    blank = event(ed, [0, 0])
    blank.inaxes = None
    ed.pointer_down(blank)
    assert ed.drag["action"] == "orbit"
