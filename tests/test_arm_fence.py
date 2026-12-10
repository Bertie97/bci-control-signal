import json
import time

import pytest

from bci_control_signal.fence.geometry import empty_scene, revision
from bci_control_signal.fence.store import load, save
from bci_control_signal.keyboard.arm_telemetry import decode_telemetry


def test_scene_save_load_is_explicit_and_invalid_file_is_not_silently_disabled(tmp_path):
    path = tmp_path / "fence.json"
    scene = empty_scene()
    scene["zones"] = [
        {
            "id": "b",
            "name": "box",
            "kind": "box",
            "color": "green",
            "pose_mm_deg": [0] * 6,
            "size_mm": [1000] * 3,
        }
    ]
    save(scene, path)
    assert load(path) == scene
    scene["enabled"] = True
    assert revision(load(path)) != revision(scene)
    path.write_text("{invalid")
    with pytest.raises(ValueError):
        load(path)


def test_fence_telemetry_validates_entire_enclosure():
    p = {
        "task": "arm_reach",
        "control_source": "source",
        "timestamp": time.time(),
        "event": "fence_status",
        "revision": "rev",
        "enabled": True,
        "boxes": [{"link": "base_link", "vertices_mm": [[0, 0, 0]] * 8}],
    }
    assert decode_telemetry(json.dumps(p), "source", "arm_reach")["enabled"]
    p["boxes"][0]["vertices_mm"][0] = [0, float("nan"), 0]
    with pytest.raises(ValueError):
        decode_telemetry(json.dumps(p), "source", "arm_reach")
