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

__all__ = [
    "ActionMapping",
    "BridgeConfig",
    "FixedAlphaEMA",
    "OutputSignal",
    "ProbabilitySmoother",
    "StateMachine",
    "build_policy",
    "classify_mapped_payload",
    "classify_payload",
    "default_config",
    "map_action",
]
