"""EMG-to-flight-control state-machine bridge."""

from .bridge import (
    ActionMapping,
    BridgeConfig,
    FixedAlphaEMA,
    OutputSignal,
    ProbabilitySmoother,
    StateMachine,
    build_policy,
    classify_mapped_payload,
    classify_payload,
    default_config,
    map_action,
)
from .presets import (
    PRESETS,
    PRESETS_DIR,
    PresetSpec,
    list_presets,
    load_preset,
    preset_path,
    resolve_preset,
)

__all__ = [
    "ActionMapping",
    "BridgeConfig",
    "FixedAlphaEMA",
    "OutputSignal",
    "PRESETS",
    "PRESETS_DIR",
    "PresetSpec",
    "ProbabilitySmoother",
    "StateMachine",
    "build_policy",
    "classify_mapped_payload",
    "classify_payload",
    "default_config",
    "list_presets",
    "load_preset",
    "map_action",
    "preset_path",
    "resolve_preset",
]
