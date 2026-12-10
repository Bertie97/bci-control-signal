"""Editor-owned persisted fence scene, never stored in the arm executor."""

import json
import os
from pathlib import Path

from .geometry import empty_scene, validate

DEFAULT_PATH = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "bci-control-sim/fence.json"
)


def load(path=DEFAULT_PATH):
    if not Path(path).exists():
        return empty_scene()
    return validate(json.loads(Path(path).read_text(encoding='utf-8')))


def save(scene, path=DEFAULT_PATH):
    scene = validate(scene)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(scene, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
    temporary.replace(path)
