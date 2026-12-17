"""Joystick serial frame parsing (9-byte binary & text) and WSAD+R / task-config mapping."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from ..keyboard.state import SignalEvent, SignalState

_KV_PATTERN = re.compile(r"([a-zA-Z_]+)\s*[:=]\s*([-+]?\d+(?:\.\d+)?)")


@dataclass(frozen=True)
class JoystickSample:
    """Normalized joystick state with X/Y in [-1.0, 1.0] and central button."""

    x: float
    y: float
    button: bool
    raw: str = ""


@dataclass(frozen=True)
class JoystickCommand:
    """Mapped joystick output for both 5-way arm TLS and task SignalState."""

    x: float
    y: float
    button: bool
    active_keys: tuple[str, ...]
    primary_action: str  # 'IDLE', 'W', 'A', 'S', 'D', 'R'


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _normalize_axis(
    raw_value: float,
    *,
    is_float_hint: bool,
    adc_max: float = 1023.0,
    center: float | None = None,
) -> float:
    if not math.isfinite(raw_value):
        return 0.0
    if is_float_hint and -1.05 <= raw_value <= 1.05:
        return _clamp(raw_value)
    if -1.0 <= raw_value < 0.0:
        return _clamp(raw_value)
    effective_max = 4095.0 if raw_value > adc_max and adc_max <= 1023.0 else adc_max
    mid = (effective_max / 2.0) if center is None else center
    half_span = max(mid, effective_max - mid, 1.0)
    return _clamp((raw_value - mid) / half_span)


def _parse_button(value: object, *, active_low: bool = False) -> bool:
    if isinstance(value, bool):
        pressed = value
    elif isinstance(value, (int, float)):
        pressed = int(round(value)) != 0
    else:
        text = str(value).strip().lower()
        pressed = text in {"1", "true", "on", "down", "pressed"}
    return (not pressed) if active_low else pressed


def parse_joystick_binary_frame(
    frame: bytes,
    *,
    adc_max: float = 1023.0,
    center: float | None = 512.0,
    button_active_low: bool = False,
) -> JoystickSample | None:
    """Parse a 9-byte 0xFF-framed binary joystick packet.

    Layout observed on USB serial joystick (9600 bps):
      [0]    0xFF header
      [1..2] X axis uint16 big-endian (0..1023, center ~512)
      [3..4] Y axis uint16 big-endian (0..1023, center ~512)
      [5..6] Z / auxiliary axis uint16 big-endian (0..1023, center ~512)
      [7]    button flags (non-zero when pressed)
      [8]    checksum = sum(frame[1:8]) & 0xFF
    """
    if len(frame) != 9 or frame[0] != 0xFF:
        return None
    if (sum(frame[1:8]) & 0xFF) != frame[8]:
        return None
    raw_x = (frame[1] << 8) | frame[2]
    raw_y = (frame[3] << 8) | frame[4]
    raw_btn = frame[7]
    return JoystickSample(
        x=_normalize_axis(float(raw_x), is_float_hint=False, adc_max=adc_max, center=center),
        y=_normalize_axis(float(raw_y), is_float_hint=False, adc_max=adc_max, center=center),
        button=_parse_button(raw_btn, active_low=button_active_low),
        raw=frame.hex(" "),
    )


def parse_joystick_frame(
    frame: bytes | str,
    *,
    adc_max: float = 1023.0,
    center: float | None = None,
    button_active_low: bool = False,
) -> JoystickSample | None:
    """Parse either a 9-byte binary packet or a text line into a JoystickSample."""
    if isinstance(frame, (bytes, bytearray)):
        return parse_joystick_binary_frame(
            bytes(frame),
            adc_max=adc_max,
            center=512.0 if center is None else center,
            button_active_low=button_active_low,
        )
    return parse_joystick_line(
        frame,
        adc_max=adc_max,
        center=center,
        button_active_low=button_active_low,
    )


def parse_joystick_line(
    line: str,
    *,
    adc_max: float = 1023.0,
    center: float | None = None,
    button_active_low: bool = False,
) -> JoystickSample | None:
    """Parse a text serial line into a normalized JoystickSample.

    Supports:
    - JSON objects: {"x": 512, "y": 512, "btn": 0}
    - Key-value pairs: X:512,Y:512,SW:1 or x=0.2 y=-0.8 btn=0
    - CSV / whitespace triples: 512,512,0 or 0.5 -0.4 1
    """
    text = line.strip()
    if not text:
        return None

    if text.startswith("{") and text.endswith("}"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        lowered = {str(k).lower(): v for k, v in payload.items()}
        if "x" not in lowered or "y" not in lowered:
            return None
        try:
            raw_x = float(lowered["x"])
            raw_y = float(lowered["y"])
        except (TypeError, ValueError):
            return None
        is_float = isinstance(lowered["x"], float) or isinstance(lowered["y"], float)
        raw_btn = next((lowered[k] for k in ("btn", "button", "sw", "key") if k in lowered), 0)
        return JoystickSample(
            x=_normalize_axis(raw_x, is_float_hint=is_float, adc_max=adc_max, center=center),
            y=_normalize_axis(raw_y, is_float_hint=is_float, adc_max=adc_max, center=center),
            button=_parse_button(raw_btn, active_low=button_active_low),
            raw=text,
        )

    kv_matches = _KV_PATTERN.findall(text)
    if kv_matches:
        kv = {k.lower(): v for k, v in kv_matches}
        x_str = kv.get("x") or kv.get("jx") or kv.get("ax")
        y_str = kv.get("y") or kv.get("jy") or kv.get("ay")
        if x_str is not None and y_str is not None:
            btn_str = next((kv[k] for k in ("btn", "button", "sw", "key", "k") if k in kv), "0")
            is_float = ("." in x_str) or ("." in y_str)
            return JoystickSample(
                x=_normalize_axis(
                    float(x_str), is_float_hint=is_float, adc_max=adc_max, center=center
                ),
                y=_normalize_axis(
                    float(y_str), is_float_hint=is_float, adc_max=adc_max, center=center
                ),
                button=_parse_button(btn_str, active_low=button_active_low),
                raw=text,
            )

    parts = [p for p in re.split(r"[\s,;]+", text) if p]
    if len(parts) >= 2:
        try:
            raw_x = float(parts[0])
            raw_y = float(parts[1])
        except ValueError:
            return None
        raw_btn = parts[2] if len(parts) >= 3 else "0"
        is_float = ("." in parts[0]) or ("." in parts[1])
        return JoystickSample(
            x=_normalize_axis(raw_x, is_float_hint=is_float, adc_max=adc_max, center=center),
            y=_normalize_axis(raw_y, is_float_hint=is_float, adc_max=adc_max, center=center),
            button=_parse_button(raw_btn, active_low=button_active_low),
            raw=text,
        )

    return None


DEFAULT_DEADZONE = 0.01


class JoystickMapper:
    """Map joystick X/Y + central button to WSAD + R and task SignalState events."""

    def __init__(
        self,
        *,
        deadzone: float = DEFAULT_DEADZONE,
        invert_x: bool = False,
        invert_y: bool = False,
        swap_xy: bool = False,
        up_key: str = "w",
        down_key: str = "s",
        left_key: str = "a",
        right_key: str = "d",
        button_key: str = "r",
    ):
        self.deadzone = _clamp(float(deadzone), 0.0, 0.95)
        self.invert_x = bool(invert_x)
        self.invert_y = bool(invert_y)
        self.swap_xy = bool(swap_xy)
        self.up_key = up_key.lower()
        self.down_key = down_key.lower()
        self.left_key = left_key.lower()
        self.right_key = right_key.lower()
        self.button_key = button_key.lower()

    def apply_inversion(self, x: float, y: float) -> tuple[float, float]:
        if self.swap_xy:
            x, y = y, x
        adj_x = -x if self.invert_x else x
        adj_y = -y if self.invert_y else y
        return _clamp(adj_x), _clamp(adj_y)

    def map_sample(self, sample: JoystickSample) -> JoystickCommand:
        x, y = self.apply_inversion(sample.x, sample.y)
        active: list[str] = []

        if sample.button:
            active.append(self.button_key)

        if y != 0 and abs(y) >= self.deadzone:
            active.append(self.up_key if y > 0 else self.down_key)

        if x != 0 and abs(x) >= self.deadzone:
            active.append(self.right_key if x > 0 else self.left_key)

        if sample.button:
            primary = self.button_key.upper()
        elif not active:
            primary = "IDLE"
        elif abs(y) >= abs(x):
            primary = self.up_key.upper() if y > 0 else self.down_key.upper()
        else:
            primary = self.right_key.upper() if x > 0 else self.left_key.upper()

        return JoystickCommand(
            x=x,
            y=y,
            button=sample.button,
            active_keys=tuple(active),
            primary_action=primary,
        )


class JoystickSignalBridge:
    """Drive a task's SignalState from JoystickCommand updates."""

    def __init__(self, task_mappings: dict[str, dict[str, object]]):
        self.state = SignalState(task_mappings)
        self._held_keys: set[str] = set()

    def apply(self, command: JoystickCommand, now: float | None = None) -> list[SignalEvent]:
        events: list[SignalEvent] = []
        desired = set(command.active_keys)

        for key in sorted(self._held_keys - desired):
            ev = self.state.key_up(key, now=now)
            if ev is not None:
                events.append(ev)

        for key in sorted(desired - self._held_keys):
            ev = self.state.key_down(key, now=now)
            if ev is not None:
                events.append(ev)

        self._held_keys = desired
        return events

    def release_all(self, now: float | None = None) -> tuple[SignalEvent, ...]:
        self._held_keys.clear()
        return self.state.release_all(now=now)
