# ruff: noqa: E501, B905
from __future__ import annotations

import argparse
import json
import logging
import math
import operator
import random
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from .evidence import Evidence, conditions, install_five_way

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
    value_input: str = ""
    automatic: bool = False
    component: str = ''
    hand: str = 'right'

    def __post_init__(self):
        if self.hand not in ('left', 'right'):
            raise ValueError('hand must be left or right')


def regression_outputs(config):
    profile = config.policy_config.get('profile')
    if profile not in ('drone_regression', 'gamepad_regression'):
        return []
    from ..joystick.regression import AXES
    drone = profile == 'drone_regression'
    existing = {r.component: r for r in config.outputs if r.component}
    result = []
    for axis in AXES[:3] if drone else AXES:
        target = 'drone_xyz' if drone else 'gamepad_xyz'
        result.append(existing.get(axis) or OutputSignal(axis, target, 1., value_input=axis, component=axis))
    return result


def match_command(name, candidates):
    """Prefer exact command names, then unique whole-token containment."""
    def tokens(text):
        return re.findall(r'[^\W_]+', text.casefold())
    def contains(a, b):
        return bool(b) and any(a[i:i+len(b)] == b for i in range(len(a)-len(b)+1))
    target = tokens(name)
    choices = [(key, tokens(key)) for key in candidates]
    exact = [key for key, parts in choices if parts == target]
    matches = exact or [key for key, parts in choices if contains(parts, target) or contains(target, parts)]
    return matches[0] if len(matches) == 1 else ''


def state_inputs(config):
    inputs = [m.signal for m in config.mappings]
    explicit = config.policy_config.get('state_inputs')
    if explicit is not None:
        return {s: k if k in inputs else '' for s,k in explicit.items()}
    names = dict.fromkeys([*inputs, *(o.signal for o in config.outputs if not o.automatic and not o.component)])
    return {s: match_command(s, inputs) for s in names}


def condition_states(config, source, target):
    """One display name per input, preferring this edge's output endpoint."""
    pairs = state_inputs(config)
    names = {m.signal: m.signal for m in config.mappings}
    if config.policy_config.get('profile') == 'claw':
        names['action_completed'] = 'action_completed'
    for state in [*pairs, target, source]:
        if pairs.get(state):
            names[pairs[state]] = state
    return list(dict.fromkeys([*names.values(), *(s for s,k in pairs.items() if not k)]))


def passthrough(config):
    return config.policy_type == 'classification_state_machine' and (
        config.policy_config.get('graph_enabled') is False or config.policy_config.get('enter_threshold') == 0)


def ambiguous_inputs(config):
    seen, duplicates = set(), set()
    for source in state_inputs(config).values():
        if source and source in seen:
            duplicates.add(source)
        seen.add(source)
    return sorted(duplicates)


def direct_state(config, scores):
    safe = config.policy_config.get('safe_class', 'idle')
    if not scores or ambiguous_inputs(config):
        return safe
    pairs = state_inputs(config)
    if pairs:
        scores = {key:v for key,v in scores.items() if key in pairs.values()}
        if not scores:
            return safe
    peak = max(scores.values())
    winners = [k for k,v in scores.items() if math.isclose(v, peak, abs_tol=1e-9)]
    if peak <= 0 or len(winners) != 1:
        return safe
    return next((s for s,k in pairs.items() if k == winners[0]), safe) if pairs else winners[0]


def state_scores(config, scores):
    states = state_inputs(config)
    if not scores or (not states and 'state_inputs' not in config.policy_config):
        return scores
    return {name: scores[source] for name, source in states.items() if source in scores}


def sync_outputs(config, catalog, field_names=None, *, preview=False):
    from .control_profiles import ALIGN_BINDINGS, GAMEPAD_COMMANDS, sync_input_profile
    sync_input_profile(config)
    install_five_way(config)
    existing = {row.signal: row for row in config.outputs if not row.component}
    used = {row.color.lower() for row in existing.values() if row.color}
    palette = ['#167d8d', '#c74748', '#946b12', '#4776b4', '#9159aa', '#36864a', '#b85822', '#aa457e']
    rows = []
    for state, source in state_inputs(config).items():
        if preview:
            source = config.policy_config.get('state_inputs', {}).get(state, source)
        row = existing.get(state) or OutputSignal(state, '', 1., automatic=True)
        if not row.color:
            available = [color for color in palette if color not in used]
            if available:
                row.color = random.choice(available)
            else:
                while not row.color or row.color in used:
                    row.color = '#' + ''.join(f'{random.randint(40, 185):02x}' for _ in range(3))
            used.add(row.color)
        if row.automatic:
            match = match_command(state, catalog) or match_command(source, catalog)
            if not match and field_names:
                match = match_command(state, field_names) or match_command(source, field_names)
            if preview and not catalog and config.policy_config.get('profile') == 'input':
                match = 'IDLE' if source == 'idle' else source
            if preview and not catalog and config.policy_config.get('profile', '').startswith('drone_'):
                match = 'IDLE' if state == 'idle' else state
            if config.policy_config.get('profile') == 'gamepad_classification':
                match = 'control:' + GAMEPAD_COMMANDS[source] if source in GAMEPAD_COMMANDS else ''
            if config.policy_config.get('profile') == 'gamepad_regression':
                # Physical buttons must not inherit the five-way mode aliases.
                match = {'x': 'control:j7_ccw', 'b': 'control:j7_cw',
                         'l2': 'control:gripper_jog_open', 'r2': 'control:gripper_jog_close',
                         'l1': 'control:gripper_to_8900', 'r1': 'control:gripper_to_0'}.get(source, '')
            if state in config.policy_config.get('mode_actions', {}):
                match = config.policy_config['mode_actions'][state]
            elif config.policy_config.get('five_way'):
                if state in ('gripper_cycle', 'mode_next'):
                    match = 'control:gripper_cycle' if state == 'gripper_cycle' else 'mode_next'
                elif state == 'click' and not passthrough(config):
                    match = ''
            match = (field_names or {}).get(match,match)
            row.action, row.value = catalog.get(match, (match if preview and not catalog else '', 1.))
            if config.policy_config.get('profile') in ('gamepad_regression','gamepad_classification') and source in ALIGN_BINDINGS:
                # Alignment is a confirmed transaction, not an ordinary catalog command.
                match = row.action = ALIGN_BINDINGS[source]
            row.active = [match] if match else []
        rows.append(row)
    config.outputs = rows + regression_outputs(config)


LATENCY_MULTIPLIERS = (1, 2, 5, 10)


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
    latency_multiplier: int = 2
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
            "regression_window_s": 0.20,
            "process_noise": 0.10,
            "measurement_noise": 0.05,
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

    tls: dict[str, Any] = field(default_factory=dict)

    @property
    def latency_window_s(self) -> tuple[float, float]:
        return -10 * self.latency_multiplier / 1000, 200 * self.latency_multiplier / 1000

    def validate(self) -> None:
        if type(self.latency_multiplier) is not int or self.latency_multiplier not in LATENCY_MULTIPLIERS:
            raise ValueError('延时容差必须为 x1、x2、x5 或 x10')
        from .tls_settings import validate_settings
        from .regression import validate_settings as validate_regression
        validate_regression(self.policy_config)
        validate_settings(self.tls)
        if not 0 < self.alpha <= 1:
            raise ValueError("alpha must be in (0, 1]")
        for name in ("stale_after_s", "input_rate_hz", "output_rate_hz"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if not (passthrough(self) or 0 <= self.exit_threshold <= self.enter_threshold <= 1):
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
        if 'latency_tolerance_ms' in data:
            legacy = data.pop('latency_tolerance_ms')
            if 'latency_multiplier' not in data:
                if legacy not in (100, 200, 500, 1000):
                    raise ValueError('无效的旧版延时容差')
                data['latency_multiplier'] = int(legacy) // 100
        for item in data.get("mappings", []):
            item.setdefault("input_mode_before_disabled", "lsl")
        data["mappings"] = [ActionMapping(**item) for item in data.get("mappings", [])]
        data["outputs"] = [OutputSignal(**item) for item in data.get("outputs", [])]
        result = cls(**data)
        result.validate()
        from .tls_settings import PATH_KEYS
        for key in PATH_KEYS:
            if key in result.tls:
                value = Path(result.tls[key]).expanduser()
                result.tls[key] = str(value if value.is_absolute() else Path(path).resolve().parent / value)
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
        coverage = self.window_s if self.evidence[0][0] <= start else max(0.0, now - covered_from)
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


class GraphStateMachine:
    """Evaluate outgoing edges independently; stale input always returns to safety."""

    comparisons = {'>': operator.gt, '<': operator.lt, '=': operator.eq, '≈': math.isclose,
                   '≥': operator.ge, '≤': operator.le, '≠': operator.ne,
                   '>=': operator.ge, '<=': operator.le}

    def __init__(self, config):
        self.current = self.safe_class = config.get('safe_class', 'idle')
        self.edges = []
        self.event_edges = []
        self.after_output = {}
        self.last_input = None
        self.levels = {}
        self.pressed_at = {}
        self.show_entry = False
        self.pending_release = None
        for edge in config['transitions']:
            rule = edge.get('condition_config', {})
            if rule.get('trigger'):
                if rule['trigger']['kind'] == 'after_output':
                    self.after_output.setdefault(edge['source'], edge['target'])
                    continue
                self.event_edges.append((edge['source'], edge['target'], rule['trigger']))
                continue
            window = WindowStateMachine(dict(config, window_s=rule.get('time_window_s', config.get('window_s', .1))))
            self.edges.append((edge['source'], edge['target'], rule.get('conditions', []), window))

    def observe(self, inputs, stamp, stale_after):
        """Consume raw samples in source time, never extrapolate a held key over silence."""
        if self.last_input is not None:
            if stamp < self.last_input:
                return
            if stamp - self.last_input > stale_after:
                self.update({}, stamp, stale=True)
        self.last_input = stamp
        ready = []
        for key in dict.fromkeys(r['input'] for _, _, r in self.event_edges):
            if key not in inputs:
                continue
            down = inputs[key] >= .5
            before = self.levels.get(key)
            self.levels[key] = down
            if before is False and down:
                self.pressed_at[key] = stamp
            start = self.pressed_at.get(key)
            if start is None:
                continue
            elapsed_us = round((stamp - start) * 1e6)
            for source, target, rule in self.event_edges:
                if source != self.current or rule['input'] != key:
                    continue
                kind = rule['kind']
                limit = round(rule.get('seconds', .3) * 1e6)
                released = before and not down
                if ((kind == 'press' and before is False and down) or
                    (kind == 'release' and released) or
                    (kind == 'short_release' and released and elapsed_us < limit) or
                    (kind == 'held' and before and elapsed_us >= limit)):
                    ready.append((kind == 'held', target, key if kind == 'held' and released else None))
            if not down:
                self.pressed_at.pop(key, None)
        if ready:
            _, self.current, self.pending_release = max(ready, key=lambda item: item[0])
            self.show_entry = True
            for _, _, _, window in self.edges:
                window._clear_candidate()

    def update(self, scores, now, *, stale):
        if not stale and scores and self.show_entry:
            self.show_entry = False
            return self.current
        if not stale and scores and self.pending_release is not None:
            key, self.pending_release = self.pending_release, None
            for source, target, rule in self.event_edges:
                if source == self.current and rule['input'] == key and rule['kind'] == 'release':
                    self.current = target
                    return target
        if not stale and scores and self.current in self.after_output:
            self.current = self.after_output[self.current]
            return self.current
        ready = []
        for source, target, rules, window in self.edges:
            if stale or not scores or source != self.current:
                window._clear_candidate()
                continue
            qualifies = False
            for i, rule in enumerate(rules):
                var = rule['variable']
                label = {'P_source': source, 'P_target': target}.get(var, rule.get('state'))
                value = window.window_coverage_s / max(window.window_s, 1e-12) if var == 'coverage' else scores.get(label)
                passed = value is not None and self.comparisons[rule['operator']](value, rule['threshold'])
                qualifies = passed if not i else (qualifies or passed) if rule.get('join') == 'or' else (qualifies and passed)
            if window._window_ready(target, qualifies, now):
                ready.append(target)
        if stale or not scores:
            self.current = self.safe_class
            self.last_input = None
            self.levels.clear()
            self.pressed_at.clear()
            self.show_entry = False
            self.pending_release = None
        elif ready:
            self.current = max(ready, key=lambda name: scores.get(name, 0.))
            for _, _, _, window in self.edges:
                window._clear_candidate()
        return self.current


class ProbabilityGraph(GraphStateMachine):
    def __init__(self, config):
        self.current = self.safe_class = config.get('safe_class', 'idle')
        self.inputs = config.get('state_inputs', {})
        self.windows = []
        self.entry_state = None
        self.return_edges = {(e['source'],e['target']) for e in config['transitions'] if e.get('return_to_entry')}
        self.after_output = {}
        self.last_input = None
        self.event_edges = True  # Request every timestamped input sample from both transports.
        self.emitted = False
        self.mode_idles = set(config.get('mode_idles', ()))
        self.wait_neutral = bool(self.mode_idles)
        self.claw = config.get('profile') == 'claw'
        self.click_consumed = False
        for edge in config['transitions']:
            a, b, rule = edge['source'], edge['target'], edge['condition_config']
            if rule.get('trigger', {}).get('kind') == 'after_output':
                self.after_output[a] = b
            else:
                rules = conditions(rule)
                kind = config.get('input_kind')
                if kind in ('probability','value'):
                    rules = [dict(r, variable=('V' if kind == 'value' else 'P') + r['variable'][1:]) for r in rules]
                self.windows.append((a, b, [Evidence(r, self.inputs.get(a,a), self.inputs.get(b,b)) for r in rules]))

    def observe(self, inputs, stamp, stale_after, *, values=None):
        if self.last_input is not None and stamp < self.last_input:
            return
        if self.last_input is not None and stamp-self.last_input > stale_after:
            self.update({}, stamp, stale=True)
        self.last_input = stamp
        self.evaluate(inputs, stamp, values)

    def evaluate(self, scores, stamp, values=None):
        ready = []
        self.observe_release(scores)
        if self.wait_neutral:
            if scores.get('idle', 0.) <= .5 or any(v >= .5 for k,v in scores.items() if k not in ('idle','action_completed')):
                return
            self.wait_neutral = False
        def named(raw):
            return {**raw, **{s:raw[k] for s,k in self.inputs.items() if k in raw},
                    **{s:float(self.current == s) for s,k in self.inputs.items() if not k}}
        prob_x = named(scores)
        value_x = named(values or {})
        for a,b,windows in self.windows:
            ok = False
            for i, w in enumerate(windows):
                scalar = w.rule['variable'].startswith('V_')
                raw = (values or {}) if scalar else scores
                passed = w.sample((value_x if scalar else prob_x) if w.rule['variable'].endswith('_X') else raw, stamp)
                ok = passed if not i else (ok or passed) if w.rule.get('join') == 'or' else (ok and passed)
            if self.claw and self.click_consumed and b in ('lift', 'put'):
                continue
            if a == self.current and ok and ((a,b) not in self.return_edges or b == self.entry_state):
                ready.append(b)
        if ready and self.current not in self.after_output:
            self.entry_state, self.current = self.current, max(ready, key=lambda n: prob_x.get(n, 0.))
            if self.claw and self.current in ('lift', 'put'):
                self.click_consumed = True
            if self.current in self.mode_idles:
                self.wait_neutral = not self.claw
                for _,_,windows in self.windows:
                    for w in windows:
                        w.history.clear()
            self.emitted = False

    def observe_release(self, scores):
        if scores.get('click', 1.) < .4:
            self.click_consumed = False

    def update(self, scores, now, *, stale):
        if stale or not scores:
            self.entry_state = None
            self.current = self.safe_class
            self.wait_neutral = bool(self.mode_idles)
            self.click_consumed = False
            self.last_input = None
            self.emitted = False
            for _,_,ws in self.windows:
                for w in ws:
                    w.history.clear()
        elif self.current in self.after_output and self.emitted:
            self.current = self.after_output[self.current]
        elif self.last_input is None:
            self.evaluate(scores, now)
        self.emitted = True
        return self.current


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
    policy_config['state_inputs'] = state_inputs(config)
    policy_config.setdefault("enter_threshold", config.enter_threshold)
    policy_config.setdefault("exit_threshold", config.exit_threshold)
    if (config.policy_type == "none" or passthrough(config) or
            (policy_config.get('mode_idles') and config.policy_type != 'classification_state_machine')):
        return None
    if config.policy_type == "classification_state_machine":
        if policy_config.get('graph_edited'):
            return ProbabilityGraph(policy_config)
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
    inputs=None,
) -> dict[str, Any]:
    item = next((mapping for mapping in mappings if mapping.signal == action), None)
    if item is None:
        raise KeyError(f"no mapping for action {action!r}")
    if isinstance(item, OutputSignal):
        output_signal, output_action, value, active, template = (
            item.signal,
            item.action,
            (inputs or {}).get(item.value_input, 0.) if item.value_input else item.value,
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
    if task.startswith('arm') or task == 'pneumatic_glove':
        payload['hand'] = getattr(item, 'hand', 'right')
    if output_action.startswith('action:'):
        payload.update(signal=output_action, active=[output_action], phase='update')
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
    state_callback: Any | None = None,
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
    outputs = [item for item in config.outputs if item.enabled and item.action]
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
    event_input = isinstance(policy, GraphStateMachine) and bool(policy.event_edges)
    if event_input:
        from pylsl import local_clock, proc_clocksync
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
                        options = {'processing_flags': proc_clocksync} if event_input else {}
                        inlets[source] = StreamInlet(streams[0], max_buflen=1, recover=False, **options)
                if source_groups and len(inlets) == len(source_groups):
                    report("connected", f"{len(inlets)}/{len(source_groups)} LSL")
                elif source_groups:
                    report("waiting", f"{len(inlets)}/{len(source_groups)} LSL")
                else:
                    report("connected", "keyboard")
                received_probabilities: list[dict[str, float]] = []
                events = []
                for source, inlet in tuple(inlets.items()):
                    sample = None
                    try:
                        if event_input:
                            for _ in range(512):
                                frame, stamp = inlet.pull_sample(timeout=0.)
                                if not frame:
                                    break
                                if not -.01 <= local_clock() - stamp <= config.stale_after_s:
                                    continue
                                sample = frame
                                values = decode_lsl_probabilities(frame[0] if len(frame) == 1 else frame, source_groups[source], classes)
                                events.append((stamp, {m.signal: values.get(m.signal, 0.) for m in source_groups[source]}))
                        else:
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
                if event_input:
                    keyboard = {m.signal: float(m.keyboard_key.lower() in {k.lower() for k in pressed}) for m in enabled_inputs if m.input_mode == 'keyboard'}
                    if keyboard:
                        events.append((local_clock(), keyboard))
                    for stamp, values in sorted(events, key=lambda entry: entry[0]):
                        policy.observe(values, stamp, config.stale_after_s)
                if received_probabilities:
                    received_lsl = {
                        name: max(item[name] for item in received_probabilities) for name in classes
                    }
                    sample_time = time.monotonic()
                    smoothed_values = tuple(received_lsl[name] for name in classes) if passthrough(config) else smoother.update(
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
            smoothed = latest_probabilities if isinstance(policy, ProbabilityGraph) else state_scores(config, latest_probabilities)
            stale = not smoothed
            if policy is None:
                action = direct_state(config, latest_probabilities)
            else:
                action = policy.update(smoothed, time.monotonic(), stale=stale)
            if state_callback is not None:
                state_callback(action)
            if stale or action == config.policy_config.get('safe_class', 'idle'):
                action = 'idle'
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
                            inputs=latest_probabilities,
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
    parser = argparse.ArgumentParser(
        description="EMG classification to BCIControlSignal state-machine bridge"
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--config", type=Path, help="Load an existing JSON configuration file")
    source_group.add_argument(
        "--preset",
        choices=['arm_6class'], help=argparse.SUPPRESS,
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
