"""Built-in state-machine bridge mapping presets."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .bridge import BridgeConfig

PRESETS_DIR = Path(__file__).resolve().parent / "presets"


@dataclass(frozen=True)
class PresetSpec:
    key: str
    zh_label: str
    en_label: str
    filename: str
    aliases: tuple[str, ...] = ()

    @property
    def path(self) -> Path:
        return PRESETS_DIR / self.filename

    def label(self, *, en: bool = False) -> str:
        return self.en_label if en else self.zh_label


PRESETS: tuple[PresetSpec, ...] = (
    PresetSpec(
        key="arm_6class",
        zh_label="机械臂 6 类（5 路控制 + idle）",
        en_label="Arm 6-class (5-key + idle)",
        filename="arm_6class.json",
        aliases=("arm", "arm_six", "arm_five"),
    ),
    PresetSpec(
        key="drone_4class",
        zh_label="无人机 4 类",
        en_label="Drone 4-class",
        filename="drone_4class.json",
        aliases=("drone", "drone_four", "quadrotor"),
    ),
    PresetSpec(
        key="glove_9class",
        zh_label="手套 9 类",
        en_label="Glove 9-class",
        filename="glove_9class.json",
        aliases=("glove", "glove_nine", "pneumatic_glove"),
    ),
    PresetSpec("gamepad_glove", "气动手套（双手手柄）", "Gamepad: left and right gloves", "gamepad_glove.json"),
)

_PRESET_INDEX: dict[str, PresetSpec] = {}
for _spec in PRESETS:
    _PRESET_INDEX[_spec.key] = _spec
    for _alias in _spec.aliases:
        _PRESET_INDEX[_alias] = _spec


def list_presets() -> tuple[PresetSpec, ...]:
    """Return all built-in SM bridge presets in display order."""
    return PRESETS


def preset_choices() -> tuple[str, ...]:
    """Return all accepted CLI preset names (keys and aliases)."""
    return tuple(_PRESET_INDEX)


def resolve_preset(name: str) -> PresetSpec:
    """Resolve a preset key or alias, raising ValueError if unknown."""
    normalized = str(name).strip().lower()
    if normalized not in _PRESET_INDEX:
        valid = ", ".join(spec.key for spec in PRESETS)
        raise ValueError(f"unknown sm-bridge preset {name!r}; expected one of: {valid}")
    return _PRESET_INDEX[normalized]


def preset_path(name: str) -> Path:
    """Return the JSON file path for a built-in preset."""
    return resolve_preset(name).path


def load_preset(name: str) -> BridgeConfig:
    """Load and validate a built-in preset configuration from its JSON file."""
    return BridgeConfig.load(preset_path(name))
