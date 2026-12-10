# ruff: noqa: E501, B905
from __future__ import annotations

import argparse
import json
import logging
import math
import threading
import time
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("sm_bridge")

SMOOTHER_TYPES = {
    "classification_window",
    "classification_ema",
    "classification_ema_fixed",
    "classification_latest",
    "classification_passthrough",
}
POLICY_TYPES = {
    "classification_state_machine",
    "classification_hysteresis",
    "classification_hold",
    "none",
}
DEFAULT_OUTPUT_PROTOCOL_PATH = str(
    Path(__file__).resolve().parents[1] / "keyboard" / "tasks" / "quadrotor_hover.json"
)


@dataclass
class ActionMapping:
    name: str
    side: str
    signal: str
    input_field: str = "class"
    input_value: str = ""
    output_signal: str = ""
    output_active: list[str] = field(default_factory=list)
    output_value: float = 0.0
    output_template: dict[str, Any] = field(default_factory=dict)
    keyboard_key: str = ""
    input_mode: str = "lsl"
    input_mode_before_disabled: str = "lsl"
    stream_name: str = "BCIClassificationResult"
    stream_type: str = "BCIClassificationResult"
    stream_property: str = "type"
    color: str = ""

    def __post_init__(self) -> None:
        if self.side not in {"left", "right"}:
            raise ValueError("side must be left or right")
        if not self.name or not self.signal:
            raise ValueError("name and signal are required")
        if self.input_mode not in {"lsl", "keyboard", "disabled"}:
            raise ValueError("input_mode must be lsl, keyboard, or disabled")
        if self.input_mode_before_disabled not in {"lsl", "keyboard"}:
            raise ValueError("input_mode_before_disabled must be lsl or keyboard")


@dataclass
class OutputSignal:
    signal: str
    action: str
    value: float
    active: list[str] = field(default_factory=list)
    enabled: bool = True
    template: dict[str, Any] = field(default_factory=dict)
    color: str = ""


@dataclass
class BridgeConfig:
    input_stream_name: str = "BCIClassificationResult"
    input_stream_type: str = "BCIClassificationResult"
    input_stream_property: str = "type"
    output_stream_name: str = "BCI Quadrotor Simulation Control"
    output_stream_type: str = "BCIControlSignal"
    output_protocol_path: str = DEFAULT_OUTPUT_PROTOCOL_PATH
    task: str = "quadrotor_hover"
    alpha: float = 0.20
    stale_after_s: float = 0.12
    enter_threshold: float = 0.60
    exit_threshold: float = 0.40
    action_hold_s: float = 0.10
    safe_between_actions_s: float = 0.10
    input_rate_hz: float = 20.0
    output_rate_hz: float = 20.0
    log_level: str = "INFO"
    mappings: list[ActionMapping] = field(default_factory=list)
    outputs: list[OutputSignal] = field(default_factory=list)
    smoother_type: str = "classification_ema_fixed"
    smoother_config: dict[str, Any] = field(
        default_factory=lambda: {
            "fixed_alpha": 0.20,
            "tau_s": 0.12,
            "window_s": 0.20,
            "max_hold_s": 0.06,
            "stale_after_s": 0.12,
            "fallback_class": "idle",
            "keyboard_transition_s": 0.20,
        }
    )
    policy_type: str = "classification_state_machine"
    policy_config: dict[str, Any] = field(
        default_factory=lambda: {
            "safe_class": "idle",
            "enter_threshold": 0.60,
            "exit_threshold": 0.40,
            "window_s": 0.10,
            "required_ratio": 0.80,
            "switch_threshold": 0.67,
            "margin": 0.15,
            "confirm_s": 0.08,
            "min_dwell_s": 0.10,
            "action_hold_s": 0.20,
            "safe_between_actions_s": 0.10,
            "transitions": [],
            "transition_positions": {},
        }
    )

    def validate(self) -> None:
        if not 0 < self.alpha <= 1:
            raise ValueError("alpha must be in (0, 1]")
        for name in ("stale_after_s", "input_rate_hz", "output_rate_hz"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if not 0 <= self.exit_threshold <= self.enter_threshold <= 1:
            raise ValueError("thresholds must satisfy 0 <= exit <= enter <= 1")
        if self.smoother_type not in SMOOTHER_TYPES:
            raise ValueError(f"unknown smoother type: {self.smoother_type}")
        if self.policy_type not in POLICY_TYPES:
            raise ValueError(f"unknown policy type: {self.policy_type}")
        keyboard_transition_s = float(self.smoother_config.get("keyboard_transition_s", 0.20))
        if not math.isfinite(keyboard_transition_s) or keyboard_transition_s <= 0:
            raise ValueError("keyboard_transition_s must be finite and positive")

    def save(self, path: str | Path) -> None:
        self.validate()
        Path(path).write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def load(cls, path: str | Path) -> BridgeConfig:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        data.pop("keyboard_enabled", None)
        for item in data.get("mappings", []):
            item.setdefault("input_mode_before_disabled", "lsl")
        data["mappings"] = [ActionMapping(**item) for item in data.get("mappings", [])]
        data["outputs"] = [OutputSignal(**item) for item in data.get("outputs", [])]
        if not data["outputs"]:
            data["outputs"] = default_config().outputs
        result = cls(**data)
        result.validate()
        return result


def default_config() -> BridgeConfig:
    mappings = [
        ActionMapping(
            "Forward",
            "left",
            "forward",
            input_value="forward",
            output_signal="forward",
            output_active=["forward"],
            output_value=1.0,
            keyboard_key="w",
            color="#167d8d",
        ),
        ActionMapping(
            "Idle",
            "left",
            "idle",
            input_value="idle",
            output_signal="idle",
            output_value=0.0,
            keyboard_key="s",
            color="#687580",
        ),
        ActionMapping(
            "Yaw left",
            "right",
            "yaw_left",
            input_value="yaw_left",
            output_signal="yaw_left",
            output_active=["yaw_left"],
            output_value=-1.0,
            keyboard_key="Left",
            color="#d65c5c",
        ),
        ActionMapping(
            "Yaw right",
            "right",
            "yaw_right",
            input_value="yaw_right",
            output_signal="yaw_right",
            output_active=["yaw_right"],
            output_value=1.0,
            keyboard_key="Right",
            color="#d19a24",
        ),
    ]
    outputs = [
        OutputSignal("forward", "body_velocity_x", 0.5, ["forward"], color="#167d8d"),
        OutputSignal("yaw_left", "yaw_rate", -0.8, ["yaw_left"], color="#d65c5c"),
        OutputSignal("yaw_right", "yaw_rate", 0.8, ["yaw_right"], color="#d19a24"),
    ]
    return BridgeConfig(mappings=mappings, outputs=outputs)


class FixedAlphaEMA:
    def __init__(self, alpha: float = 0.20) -> None:
        if not 0 < alpha <= 1:
            raise ValueError("alpha must be in (0, 1]")
        self.alpha = alpha
        self.value: tuple[float, ...] | None = None

    def update(self, values: Sequence[float]) -> tuple[float, ...]:
        current = tuple(float(v) for v in values)
        if not current or not all(math.isfinite(v) for v in current):
            raise ValueError("EMA values must be finite and non-empty")
        if self.value is None:
            self.value = current
        elif len(current) != len(self.value):
            raise ValueError("EMA vector length changed")
        else:
            self.value = tuple(
                old + self.alpha * (new - old) for old, new in zip(self.value, current)
            )
        return self.value

    def reset(self) -> None:
        self.value = None


class ProbabilitySmoother:
    """Runtime implementations of DataLink-FrontEnd's classification smoother menu."""

    def __init__(self, kind: str, config: dict[str, Any]) -> None:
        self.kind = kind
        self.config = config
        self.value: tuple[float, ...] | None = None
        self.last_at: float | None = None
        self.window: deque[tuple[float, tuple[float, ...]]] = deque()

    def update(self, values: Sequence[float], now: float) -> tuple[float, ...]:
        current = tuple(float(value) for value in values)
        if not current or not all(math.isfinite(value) for value in current):
            raise ValueError("smoother values must be finite and non-empty")
        if self.value is not None and len(current) != len(self.value):
            raise ValueError("smoother vector length changed")
        if self.kind == "classification_ema_fixed":
            alpha = float(self.config.get("fixed_alpha", 0.20))
        elif self.kind == "classification_ema":
            tau = float(self.config.get("tau_s", 0.12))
            dt = 0.0 if self.last_at is None else now - self.last_at
            alpha = 1.0 if self.last_at is None else 1.0 - math.exp(-max(0.0, dt) / tau)
        else:
            alpha = 1.0
        if self.kind == "classification_window":
            window_s = float(self.config.get("window_s", 0.20))
            self.window.append((now, current))
            while self.window and self.window[0][0] < now - window_s:
                self.window.popleft()
            self.value = tuple(
                sum(item[index] for _, item in self.window) / len(self.window)
                for index in range(len(current))
            )
        elif self.value is None or self.kind in {
            "classification_latest",
            "classification_passthrough",
        }:
            self.value = current
        elif self.kind in {"classification_ema", "classification_ema_fixed"}:
            self.value = tuple(
                old + alpha * (new - old) for old, new in zip(self.value, current, strict=True)
            )
        else:
            raise ValueError(f"unknown smoother type: {self.kind}")
        self.last_at = now
        return self.value

    def replace(self, values: Sequence[float], now: float) -> tuple[float, ...]:
        """Replace smoothing history for an authoritative one-hot override."""
        current = tuple(float(value) for value in values)
        if not current or not all(math.isfinite(value) for value in current):
            raise ValueError("smoother values must be finite and non-empty")
        self.value = current
        self.last_at = now
        self.window.clear()
        self.window.append((now, current))
        return current


class WindowStateMachine:
    """DataLink-compatible state machine with time-weighted evidence windows."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.safe_class = str(config.get("safe_class", "idle"))
        self.window_s = float(config.get("window_s", 0.10))
        self.required_ratio = float(config.get("required_ratio", 0.80))
        self.enter_threshold = float(config.get("enter_threshold", 0.60))
        self.exit_threshold = float(config.get("exit_threshold", 0.40))
        if not 0 <= self.exit_threshold < self.enter_threshold <= 1:
            raise ValueError("thresholds must satisfy 0 <= exit_threshold < enter_threshold <= 1")
        if self.window_s < 0:
            raise ValueError("window_s cannot be negative")
        if not 0 < self.required_ratio <= 1:
            raise ValueError("required_ratio must be in (0, 1]")
        self.current = self.safe_class
        self.candidate: str | None = None
        self.evidence: list[tuple[float, bool]] = []
        self.window_ratio = 0.0
        self.window_coverage_s = 0.0

    def update(self, probabilities: dict[str, float], now: float, *, stale: bool) -> str:
        if stale or not probabilities:
            self._set_current(self.safe_class)
            return self.current
        if self.current not in probabilities:
            self._set_current(self.safe_class)
        if self.current == self.safe_class:
            actions = [name for name in probabilities if name != self.safe_class]
            if not actions:
                self._clear_candidate()
                return self.current
            candidate = max(actions, key=lambda name: probabilities.get(name, 0.0))
            qualifies = probabilities.get(candidate, 0.0) >= self.enter_threshold
            if self._window_ready(candidate, qualifies, now):
                self._set_current(candidate)
            return self.current
        qualifies = probabilities.get(self.current, 0.0) <= self.exit_threshold
        if self._window_ready(self.safe_class, qualifies, now):
            self._set_current(self.safe_class)
        return self.current

    def _window_ready(self, candidate: str, qualifies: bool, now: float) -> bool:
        if self.candidate != candidate:
            self.candidate = candidate
            self.evidence.clear()
        if self.evidence and now < self.evidence[-1][0]:
            return False
        if self.evidence and now == self.evidence[-1][0]:
            self.evidence[-1] = (now, qualifies)
        else:
            self.evidence.append((now, qualifies))
        self.window_ratio, self.window_coverage_s = self._measure_window(now)
        if self.window_s == 0:
            return qualifies
        return (
            self.window_coverage_s + 1e-12 >= self.window_s
            and self.window_ratio + 1e-12 >= self.required_ratio
        )

    def _measure_window(self, now: float) -> tuple[float, float]:
        if not self.evidence:
            return 0.0, 0.0
        start = now - self.window_s
        while len(self.evidence) > 1 and self.evidence[1][0] <= start:
            self.evidence.pop(0)
        covered_from = max(start, self.evidence[0][0])
        coverage = max(0.0, now - covered_from)
        positive = 0.0
        for index, (observed_at, qualifies) in enumerate(self.evidence):
            next_at = self.evidence[index + 1][0] if index + 1 < len(self.evidence) else now
            segment_start = max(start, observed_at)
            segment_end = min(now, next_at)
            if qualifies and segment_end > segment_start:
                positive += segment_end - segment_start
        return (positive / coverage if coverage > 0 else 0.0), coverage

    def _clear_candidate(self) -> None:
        self.candidate = None
        self.evidence.clear()
        self.window_ratio = 0.0
        self.window_coverage_s = 0.0

    def _set_current(self, value: str) -> None:
        self.current = value
        self._clear_candidate()


class HysteresisPolicy:
    def __init__(self, config: dict[str, Any]) -> None:
        self.safe_class = str(config.get("safe_class", "idle"))
        self.current = self.safe_class
        self.since = 0.0
        self.candidate = self.safe_class
        self.candidate_since = 0.0
        self.config = config

    def update(self, probabilities: dict[str, float], now: float, *, stale: bool) -> str:
        if stale or not probabilities:
            self.current = self.safe_class
            return self.current
        best, confidence = max(probabilities.items(), key=lambda item: item[1])
        current_confidence = probabilities.get(self.current, 0.0)
        threshold = float(
            self.config.get(
                "enter_threshold" if self.current == self.safe_class else "switch_threshold",
                0.60,
            )
        )
        margin = float(self.config.get("margin", 0.15))
        eligible = confidence >= threshold and confidence - current_confidence >= margin
        if best == self.current or not eligible:
            self.candidate = self.safe_class
            if self.current != self.safe_class and current_confidence < float(
                self.config.get("exit_threshold", 0.35)
            ):
                self.current = self.safe_class
            return self.current
        if best != self.candidate:
            self.candidate, self.candidate_since = best, now
            return self.current
        if now - self.candidate_since >= float(
            self.config.get("confirm_s", 0.08)
        ) and now - self.since >= float(self.config.get("min_dwell_s", 0.10)):
            self.current, self.since = best, now
        return self.current


def build_policy(config: BridgeConfig) -> Any | None:
    policy_config = dict(config.policy_config)
    policy_config.setdefault("enter_threshold", config.enter_threshold)
    policy_config.setdefault("exit_threshold", config.exit_threshold)
    if config.policy_type == "none":
        return None
    if config.policy_type == "classification_state_machine":
        return WindowStateMachine(policy_config)
    if config.policy_type == "classification_hysteresis":
        return HysteresisPolicy(policy_config)
    if config.policy_type == "classification_hold":
        return StateMachine(
            safe_class=str(policy_config.get("safe_class", "idle")),
            enter_threshold=0.0,
            exit_threshold=0.0,
            action_hold_s=float(policy_config.get("action_hold_s", config.action_hold_s)),
            safe_between_actions_s=float(
                policy_config.get("safe_between_actions_s", config.safe_between_actions_s)
            ),
        )
    raise ValueError(f"unknown policy type: {config.policy_type}")


class StateMachine:
    """Hysteretic action state machine with a safe barrier between actions."""

    def __init__(
        self,
        *,
        safe_class: str = "idle",
        enter_threshold: float = 0.60,
        exit_threshold: float = 0.40,
        action_hold_s: float = 0.10,
        safe_between_actions_s: float = 0.10,
    ) -> None:
        self.safe_class = safe_class
        self.enter_threshold = enter_threshold
        self.exit_threshold = exit_threshold
        self.action_hold_s = action_hold_s
        self.safe_between_actions_s = safe_between_actions_s
        self.current = safe_class
        self._since = 0.0
        self._safe_until = 0.0

    def update(
        self, probabilities: dict[str, float], now: float | None = None, *, stale: bool = False
    ) -> str:
        now = time.monotonic() if now is None else now
        if stale or not probabilities:
            self.current = self.safe_class
            self._since = now
            self._safe_until = now + self.safe_between_actions_s
            return self.current
        candidate, confidence = max(probabilities.items(), key=lambda item: item[1])
        if self.current != self.safe_class:
            if candidate == self.current and confidence >= self.exit_threshold:
                return self.current
            if now - self._since < self.action_hold_s:
                return self.current
            self.current = self.safe_class
            self._since = now
            self._safe_until = now + self.safe_between_actions_s
            return self.current
        if (
            candidate == self.safe_class
            or confidence < self.enter_threshold
            or now < self._safe_until
        ):
            return self.safe_class
        self.current = candidate
        self._since = now
        return self.current

    def reset(self) -> None:
        self.current = self.safe_class
        self._since = 0.0
        self._safe_until = 0.0


def classify_payload(payload: Any, classes: Sequence[str]) -> dict[str, float]:
    if isinstance(payload, dict):
        for key in ("probabilities", "probs", "prediction"):
            if key in payload:
                payload = payload[key]
                break
        else:
            label = payload.get("class", payload.get("label", payload.get("action")))
            if isinstance(label, str):
                return {name: 1.0 if name == label else 0.0 for name in classes}
    if isinstance(payload, str):
        try:
            return classify_payload(json.loads(payload), classes)
        except json.JSONDecodeError:
            return {name: 1.0 if name == payload else 0.0 for name in classes}
    if isinstance(payload, Sequence) and not isinstance(payload, (bytes, bytearray)):
        values = tuple(float(v) for v in payload)
        if len(values) != len(classes) or not all(math.isfinite(v) and v >= 0 for v in values):
            raise ValueError("probability vector does not match configured classes")
        total = sum(values)
        if total <= 0:
            raise ValueError("probability vector must have positive sum")
        return dict(zip(classes, (v / total for v in values)))
    raise ValueError("unsupported decoder payload")


def classify_mapped_payload(payload: Any, mappings: Sequence[ActionMapping]) -> dict[str, float]:
    """Decode a payload using each input item's configured recognition field/value."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            pass
    if isinstance(payload, dict):
        for mapping in mappings:
            if payload.get(mapping.input_field) == mapping.input_value:
                return {
                    item.signal: 1.0 if item.signal == mapping.signal else 0.0 for item in mappings
                }
        probabilities = payload.get("probabilities", payload.get("probs"))
        if isinstance(probabilities, dict):
            values = {
                item.signal: float(probabilities.get(item.input_value, 0.0)) for item in mappings
            }
            total = sum(values.values())
            if total > 0:
                return {name: value / total for name, value in values.items()}
    return classify_payload(payload, tuple(item.signal for item in mappings))


def map_action(
    action: str,
    mappings: Sequence[ActionMapping | OutputSignal],
    *,
    task: str,
    source_id: str,
    sequence: int,
) -> dict[str, Any]:
    item = next((mapping for mapping in mappings if mapping.signal == action), None)
    if item is None:
        raise KeyError(f"no mapping for action {action!r}")
    if isinstance(item, OutputSignal):
        output_signal, output_action, value, active, template = (
            item.signal,
            item.action,
            item.value,
            item.active,
            item.template,
        )
    else:
        output_signal, output_action, value, active, template = (
            item.output_signal or action,
            "emg_decoder",
            item.output_value,
            item.output_active,
            item.output_template,
        )
    payload = {
        "task": task,
        "signal": output_signal,
        "action": output_action,
        "phase": "update",
        "value": value,
        "active": list(active),
        "source_id": source_id,
        "sequence": sequence,
        "timestamp": time.time(),
    }
    payload.update(template)
    return payload


def pull_latest_sample(inlet: Any, *, max_samples: int = 512) -> Any | None:
    """Drain an inlet without blocking and return only its newest complete sample."""
    if max_samples <= 0:
        raise ValueError("max_samples must be positive")
    latest = None
    for _ in range(max_samples):
        sample, _timestamp = inlet.pull_sample(timeout=0.0)
        if not sample:
            break
        latest = sample
    return latest


def hold_until_stale(
    values: dict[str, float], *, last_received: float, now: float, stale_after_s: float
) -> dict[str, float]:
    """Keep the most recent probabilities between source frames, then fail closed."""
    return values if now - last_received <= stale_after_s else {}


def keyboard_override(
    classes: Sequence[str], mappings: Sequence[ActionMapping], pressed: set[str]
) -> dict[str, float] | None:
    """Return equal probability for every active configured keyboard command."""
    pressed_folded = {key.casefold() for key in pressed}
    actions = {
        item.signal
        for item in mappings
        if item.input_mode == "keyboard"
        and item.keyboard_key
        and item.keyboard_key.casefold() in pressed_folded
    }
    if not actions:
        return None
    share = 1.0 / len(actions)
    return {name: share if name in actions else 0.0 for name in classes}


class KeyboardProbabilityMixer:
    """Blend keyboard priority over LSL with smooth S-curve transitions."""

    def __init__(self, transition_s: float = 0.20) -> None:
        self.transition_s = transition_s
        self._weights: dict[str, float] = {}
        self._start_weights: dict[str, float] = {}
        self._target_weights: dict[str, float] = {}
        self._transition_started_at = 0.0
        self.keyboard_total = 0.0
        self.keyboard_target_active = False

    def _interpolated_weights(self, now: float) -> dict[str, float]:
        if not self._target_weights:
            return dict(self._weights)
        progress = min(1.0, max(0.0, (now - self._transition_started_at) / self.transition_s))
        eased = progress * progress * (3.0 - 2.0 * progress)
        names = self._start_weights.keys() | self._target_weights.keys()
        values = {
            name: self._start_weights.get(name, 0.0)
            + eased * (self._target_weights.get(name, 0.0) - self._start_weights.get(name, 0.0))
            for name in names
        }
        if progress >= 1.0:
            values = dict(self._target_weights)
        return values

    def update(
        self,
        mappings: Sequence[ActionMapping],
        lsl_values: dict[str, float],
        pressed: set[str],
        now: float,
    ) -> dict[str, float]:
        enabled = [item for item in mappings if item.input_mode != "disabled"]
        signals = tuple(item.signal for item in enabled)
        current = self._interpolated_weights(now)
        target = keyboard_override(signals, enabled, pressed) or {signal: 0.0 for signal in signals}
        if target != self._target_weights:
            self._start_weights = current
            self._target_weights = target
            self._transition_started_at = now
            current = dict(self._start_weights)
        else:
            current = self._interpolated_weights(now)
        self._weights = current
        self.keyboard_total = min(1.0, sum(max(0.0, value) for value in current.values()))
        self.keyboard_target_active = any(value > 0.0 for value in target.values())
        lsl_share = 1.0 - self.keyboard_total
        mixed = {
            signal: max(0.0, current.get(signal, 0.0))
            + lsl_share * max(0.0, float(lsl_values.get(signal, 0.0)))
            for signal in signals
        }
        return {
            item.signal: mixed.get(item.signal, 0.0) if item.input_mode != "disabled" else 0.0
            for item in mappings
        }


def lsl_source_groups(
    mappings: Sequence[ActionMapping],
) -> dict[tuple[str, str, str], list[ActionMapping]]:
    """Build each outlet schema from LSL rows only; keyboard rows add no channel."""
    active_sources = {
        (item.stream_property, item.stream_name, item.stream_type)
        for item in mappings
        if item.input_mode == "lsl"
    }
    return {
        source: [
            item
            for item in mappings
            if (item.stream_property, item.stream_name, item.stream_type) == source
            and (
                item.input_mode == "lsl"
                or (item.input_mode == "disabled" and item.input_mode_before_disabled == "lsl")
            )
        ]
        for source in active_sources
    }


def decode_lsl_probabilities(
    payload: Any,
    mappings: Sequence[ActionMapping],
    signals: Sequence[str],
) -> dict[str, float]:
    """Decode with the outlet schema, then admit signals owned by this source."""
    decoded = classify_mapped_payload(payload, mappings)
    source_signals = {item.signal for item in mappings if item.input_mode == "lsl"}
    return {
        signal: decoded.get(signal, 0.0) if signal in source_signals else 0.0 for signal in signals
    }


def run(
    config: BridgeConfig,
    *,
    status_callback: Any | None = None,
    keyboard_provider: Any | None = None,
    input_callback: Any | None = None,
    stop_event: threading.Event | None = None,
) -> int:
    config.validate()
    logging.basicConfig(
        level=getattr(logging, config.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        from pylsl import StreamInfo, StreamInlet, StreamOutlet, resolve_byprop
    except ImportError as exc:
        raise RuntimeError("LSL runtime requires pylsl; install the project's lsl extra") from exc
    enabled_inputs = [item for item in config.mappings if item.input_mode != "disabled"]
    classes = tuple(item.signal for item in enabled_inputs)
    if "idle" not in classes:
        raise ValueError("an idle input signal is required as the safe class")
    outputs = [item for item in config.outputs if item.enabled]
    idle_output = OutputSignal("idle", "emg_decoder", 0.0, [])
    source_id = f"sm-bridge-{uuid.uuid4()}"
    source_groups = lsl_source_groups(config.mappings)
    inlets: dict[tuple[str, str, str], Any] = {}
    outlet = StreamOutlet(
        StreamInfo(
            config.output_stream_name,
            config.output_stream_type,
            1,
            config.output_rate_hz,
            "string",
            source_id,
        )
    )
    smoother_config = dict(config.smoother_config)
    smoother_config["fixed_alpha"] = config.alpha
    smoother = ProbabilitySmoother(config.smoother_type, smoother_config)
    keyboard_mixer = KeyboardProbabilityMixer(
        float(smoother_config.get("keyboard_transition_s", 0.20))
    )
    policy = build_policy(config)
    sequence = 0
    last_lsl_received = 0.0
    latest_smoothed_lsl: dict[str, float] = {}
    latest_probabilities: dict[str, float] = {}
    last_status: tuple[str, str] | None = None
    last_resolve: dict[tuple[str, str, str], float] = {}
    input_period = 1.0 / config.input_rate_hz
    output_period = 1.0 / config.output_rate_hz
    next_input_at = next_output_at = time.monotonic()

    def report(status: str, detail: str) -> None:
        nonlocal last_status
        current = (status, detail)
        if status_callback is not None and current != last_status:
            status_callback(status, detail)
        last_status = current

    try:
        while stop_event is None or not stop_event.is_set():
            now = time.monotonic()
            if now >= next_input_at:
                for source in source_groups:
                    if source in inlets:
                        continue
                    if now - last_resolve.get(source, float("-inf")) < 0.5:
                        continue
                    last_resolve[source] = now
                    stream_property, stream_value, expected_type = source
                    streams = resolve_byprop(stream_property, stream_value, timeout=0.05)
                    streams = [stream for stream in streams if stream.type() == expected_type]
                    if streams:
                        inlets[source] = StreamInlet(streams[0], max_buflen=1, recover=False)
                if source_groups and len(inlets) == len(source_groups):
                    report("connected", f"{len(inlets)}/{len(source_groups)} LSL")
                elif source_groups:
                    report("waiting", f"{len(inlets)}/{len(source_groups)} LSL")
                else:
                    report("connected", "keyboard")
                received_probabilities: list[dict[str, float]] = []
                for source, inlet in tuple(inlets.items()):
                    sample = None
                    try:
                        sample = pull_latest_sample(inlet)
                        if sample:
                            raw = sample[0] if len(sample) == 1 else sample
                            received_probabilities.append(
                                decode_lsl_probabilities(raw, source_groups[source], classes)
                            )
                    except Exception as exc:
                        LOGGER.warning("input stream decode failed: %s; sample=%r", exc, sample)
                        inlets.pop(source, None)
                        report("disconnected", str(exc))
                pressed = set(keyboard_provider() if keyboard_provider is not None else ())
                if received_probabilities:
                    received_lsl = {
                        name: max(item[name] for item in received_probabilities) for name in classes
                    }
                    sample_time = time.monotonic()
                    smoothed_values = smoother.update(
                        tuple(received_lsl[name] for name in classes), sample_time
                    )
                    latest_smoothed_lsl = dict(zip(classes, smoothed_values))
                    last_lsl_received = sample_time
                current_lsl = hold_until_stale(
                    latest_smoothed_lsl,
                    last_received=last_lsl_received,
                    now=time.monotonic(),
                    stale_after_s=config.stale_after_s,
                )
                mixed = keyboard_mixer.update(
                    enabled_inputs, current_lsl, pressed, time.monotonic()
                )
                if (
                    current_lsl
                    or keyboard_mixer.keyboard_total > 0.0
                    or keyboard_mixer.keyboard_target_active
                ):
                    latest_probabilities = {name: mixed.get(name, 0.0) for name in classes}
                else:
                    latest_probabilities = {}
                if input_callback is not None:
                    input_callback({name: latest_probabilities.get(name, 0.0) for name in classes})
                next_input_at += input_period
                if next_input_at < time.monotonic() - input_period:
                    next_input_at = time.monotonic()
            if now < next_output_at:
                time.sleep(max(0.0, min(next_input_at, next_output_at) - time.monotonic()))
                continue
            smoothed = latest_probabilities
            stale = not smoothed
            if policy is None:
                action = (
                    max(smoothed.items(), key=lambda item: item[1])[0]
                    if smoothed and not stale
                    else "idle"
                )
            else:
                action = policy.update(smoothed, time.monotonic(), stale=stale)
            selected_output = outputs if action != "idle" else [idle_output]
            if action != "idle" and not any(item.signal == action for item in outputs):
                selected_output = [idle_output]
                action = "idle"
            outlet.push_sample(
                [
                    json.dumps(
                        map_action(
                            action,
                            selected_output,
                            task=config.task,
                            source_id=source_id,
                            sequence=sequence,
                        ),
                        separators=(",", ":"),
                    )
                ]
            )
            sequence += 1
            next_output_at += output_period
            remaining = next_output_at - time.monotonic()
            if remaining > 0:
                time.sleep(max(0.0, min(next_input_at, next_output_at) - time.monotonic()))
            elif remaining < -output_period:
                next_output_at = time.monotonic()
    except KeyboardInterrupt:
        return 0
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    from .presets import load_preset, preset_choices

    parser = argparse.ArgumentParser(
        description="EMG classification to BCIControlSignal state-machine bridge"
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--config", type=Path, help="Load an existing JSON configuration file")
    source_group.add_argument(
        "--preset",
        choices=preset_choices(),
        help="Load a built-in mapping preset (arm_6class, drone_4class, glove_9class)",
    )
    parser.add_argument('--legacy-lsl',action='store_true',help='Use the original LSL flight-control bridge')
    parser.add_argument("--gui", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument(
        "--lang",
        choices=("ch", "en"),
        default="ch",
        help="startup GUI language: ch (Chinese) or en (English)",
    )
    args = parser.parse_args(argv)
    if args.config:
        config = BridgeConfig.load(args.config)
    elif args.preset:
        config = load_preset(args.preset)
    elif args.legacy_lsl:
        config = default_config()
    else:
        from .tls_runtime import default_tls_config

        config = default_tls_config()
    if not args.gui:
        if config.task == "arm_five":
            parser.error("Use sm-bridge-tls with explicit TLS endpoints for arm_five headless mode.")
        if not args.legacy_lsl and not args.config and not args.preset:
            parser.error("Use sm-bridge-tls with explicit TLS endpoints, or --legacy-lsl for LSL.")
        return run(config)
    from .qt_gui import show

    return show(config, args.lang)


if __name__ == "__main__":
    raise SystemExit(main())
