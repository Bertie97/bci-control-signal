import json
import time

import numpy as np
import pytest

from bci_control_signal.keyboard.arm_workspace import decode_workspace, draw_section


def payload(**changes):
    return json.dumps(
        dict(
            control_source="keys",
            task="arm_reach",
            timestamp=time.time(),
            safe_gap=0.02,
            section=dict(
                version=1,
                model="RM75",
                resolution=0.01,
                z_origin=-0.01,
                clearance=[[0.03, -0.01], [0.04, 0.01]],
                occupied=[[1, 0], [1, 1]],
            ),
        )
        | changes
    )


def test_workspace_decode_and_binding():
    s, clearance, occupied, gap = decode_workspace(payload(), "keys", "arm_reach")
    assert s["model"] == "RM75"
    assert gap == 0.02
    np.testing.assert_equal(occupied, [[True, False], [True, True]])
    assert clearance[0, 0] == 0.03
    for changes in [
        dict(control_source="other"),
        dict(task="drone"),
        dict(timestamp=time.time() - 4),
        dict(safe_gap=-1),
    ]:
        with pytest.raises(ValueError):
            decode_workspace(payload(**changes), "keys", "arm_reach")


def test_workspace_rejects_bad_grid():
    for grid in [[[float("nan")]], [], [1, 2], [[1]]]:
        p = json.loads(payload())
        p["section"]["clearance"] = grid
        with pytest.raises(ValueError):
            decode_workspace(json.dumps(p), "keys", "arm_reach")


class Canvas:
    def __init__(self):
        self.rectangles = []
        self.text = []

    def winfo_width(self):
        return 460

    def winfo_height(self):
        return 460

    def delete(self, *args):
        self.rectangles.clear()
        self.text.clear()

    def create_rectangle(self, *args, **kwargs):
        self.rectangles.append((args, kwargs))

    def create_text(self, *args, **kwargs):
        self.text.append(kwargs["text"])

    def create_line(self, *args, **kwargs):
        pass

    def create_oval(self, *args, **kwargs):
        pass


def test_section_mirrors_radius_and_erodes_once():
    c = Canvas()
    data = decode_workspace(payload(), "keys", "arm_reach")
    draw_section(c, data, 0.02)
    blue = [r for r in c.rectangles if r[1]["fill"] == "#3b82f6"]
    assert len(blue) == 4  # Two reachable cells, mirrored across r=0.
    draw_section(c, data, 0.05)
    assert all(r[1]["fill"] == "#cbd5e1" for r in c.rectangles)
    assert any("等待应用新值" in t for t in c.text)
    draw_section(c, None, 0.02)
    assert not c.rectangles
    assert any("等待" in t for t in c.text)


def test_live_position_validation_and_display():
    data = decode_workspace(payload(position=[0.33603, -0.010373, 0.094648]), "keys", "arm_reach")
    assert data[0]["position"] == [0.33603, -0.010373, 0.094648]
    c = Canvas()
    draw_section(c, data, 0.02)
    assert any("x=0.336" in t and "y=-0.010" in t and "z=0.095" in t for t in c.text)
    for position in [[0, 0], [0, 0, float("nan")], "invalid"]:
        with pytest.raises(ValueError):
            decode_workspace(payload(position=position), "keys", "arm_reach")
    data = decode_workspace(payload(), "keys", "arm_reach")
    draw_section(c, data, 0.02)
    assert any("No live position" in t for t in c.text)


def test_section_language_keeps_receiver_gap_distinct_from_request():
    c = Canvas()
    data = decode_workspace(payload(), 'keys', 'arm_reach')
    applied = data[3]
    for requested, state in [(applied, 'Synced'), (applied + 0.01, 'Pending')]:
        draw_section(c, data, requested, 'en')
        assert f'Receiver clearance {applied * 1000:.1f} mm · {state}' in c.text
    draw_section(c, None, applied, 'en')
    assert c.text == ['Waiting for workspace\nStart bci-arm-realman']
