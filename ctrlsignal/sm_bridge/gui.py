from __future__ import annotations

import json
import math
import re
import sys
import threading
import time
import tkinter as tk
from collections import deque
from collections.abc import Callable
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk
from typing import Any

from ctrlsignal.branding import horizontal_brand
from ctrlsignal.version import VERSION_STRING

from .bridge import (
    ActionMapping,
    BridgeConfig,
    KeyboardProbabilityMixer,
    OutputSignal,
    default_config,
    lsl_source_groups,
)
from .monitor import LSLValueMonitor, StreamSpec

BG, SURFACE, SURFACE_ALT = "#edf1f4", "#ffffff", "#f5f7f8"
TEXT, MUTED, ACCENT = "#17212b", "#687580", "#167d8d"
BUTTON, BUTTON_HOVER, TRACK = "#e2e9ec", "#d5e1e4", "#dce5e8"
ACTION_COLORS = ("#167d8d", "#d65c5c", "#d19a24", "#687580", "#4776b4", "#9b6ab0")

I18N = {
    "zh": {
        "title": "肌电信号到飞控信号桥接",
        "subtitle": "EMG / LSL -> 固定 alpha EMA -> 状态机 -> 飞控信号",
        "input": "输入",
        "output": "输出",
        "add": "添加动作",
        "add_input": "添加信号",
        "configure": "配置",
        "delete": "删除动作",
        "delete_input": "删除信号",
        "smoothing": "平滑方法",
        "alpha": "固定 alpha EMA",
        "strategy": "控制策略",
        "parameters": "可控参数",
        "restore": "恢复默认值",
        "connected": "输入流已接入",
        "waiting": "等待输入流",
        "disconnected": "输入流已断开",
        "stopped": "桥接未启动",
        "logging": "运行日志",
        "load": "导入配置",
        "save": "保存配置",
        "start": "启动桥接",
        "terminate": "终止桥接",
        "terminating": "正在终止",
        "close": "关闭",
        "language": "EN",
        "lsl": "LSL",
        "keyboard": "键盘",
        "disabled": "停用",
        "signal_column": "信号",
        "action_column": "动作",
        "configuration_column": "配置",
        "input_plot": "输入概率",
        "output_plot": "输出 LSL 实际活动",
        "curve_color": "曲线颜色",
        "input_mode": "输入来源",
        "stream_select": "选择当前 LSL 信号",
        "stream_refresh": "刷新 LSL 信号",
        "stream_empty": "未发现 LSL 信号",
        "stream_field": "识别关键字段名",
        "stream_value": "识别关键字段值",
        "stream_resolve_by": "LSL 解析依据",
        "keyboard_capture": "点击后按下要绑定的按键",
        "apply": "应用",
        "cancel": "取消",
        "enabled": "启用",
        "keyboard_hint": "按键以触发键盘信号",
        "keyboard_received": "接收到键盘信号：{signal}（{key}）",
        "input_period_ms": "输入周期 (ms)",
        "output_period_ms": "输出周期 (ms)",
        "frequency_hz": "频率 (Hz)",
        "keyboard_transition_s": "键盘过渡 (s)",
        "output_action": "协议动作",
        "output_value": "输出值",
        "output_protocol": "输出协议",
        "protocol_load_failed": "输出协议载入失败",
        "probability_values": "LSL 实际概率：{lsl} | 最终输入概率：{final}",
        "transition_graph": "状态转移图",
        "transition_weight": "转移权重",
        "transition_invalid": "请选择有效的转移起点和终点",
    },
    "en": {
        "title": "EMG to Flight-Control Signal Bridge",
        "subtitle": "EMG / LSL -> Fixed-alpha EMA -> StateMachine -> Flight Control",
        "input": "Input",
        "output": "Output",
        "add": "Add action",
        "add_input": "Add signal",
        "configure": "Configure",
        "delete": "Delete action",
        "delete_input": "Delete signal",
        "smoothing": "Smoothing",
        "alpha": "Fixed-alpha EMA",
        "strategy": "Control strategy",
        "parameters": "Parameters",
        "restore": "Restore defaults",
        "connected": "Input stream connected",
        "waiting": "Waiting for input stream",
        "disconnected": "Input stream disconnected",
        "stopped": "Bridge not started",
        "logging": "Runtime log",
        "load": "Import config",
        "save": "Save config",
        "start": "Start bridge",
        "terminate": "Stop bridge",
        "terminating": "Stopping",
        "close": "Close",
        "language": "中文",
        "lsl": "LSL",
        "keyboard": "Keyboard",
        "disabled": "Disabled",
        "signal_column": "Signal",
        "action_column": "Action",
        "configuration_column": "Configuration",
        "input_plot": "Input Probability",
        "output_plot": "Actual output LSL activity",
        "curve_color": "Curve color",
        "input_mode": "Input source",
        "stream_select": "Select current LSL stream",
        "stream_refresh": "Refresh LSL streams",
        "stream_empty": "No LSL streams found",
        "stream_field": "Recognition key field",
        "stream_value": "Recognition key value",
        "stream_resolve_by": "Resolve LSL by",
        "keyboard_capture": "Click, then press the key to bind",
        "apply": "Apply",
        "cancel": "Cancel",
        "enabled": "Enabled",
        "keyboard_hint": "Press a key to trigger the keyboard signal",
        "keyboard_received": "Keyboard signal received: {signal} ({key})",
        "input_period_ms": "Input period (ms)",
        "output_period_ms": "Output period (ms)",
        "frequency_hz": "Frequency (Hz)",
        "keyboard_transition_s": "Keyboard transition (s)",
        "output_action": "Protocol action",
        "output_value": "Output value",
        "output_protocol": "Output protocol",
        "protocol_load_failed": "Failed to load output protocol",
        "probability_values": "Actual LSL: {lsl} | Final input: {final}",
        "transition_graph": "State transition graph",
        "transition_weight": "Transition weight",
        "transition_invalid": "Choose valid transition source and target",
    },
}

SMOOTHERS = {
    "classification_window": {"zh": "滑动时间窗", "en": "Sliding window"},
    "classification_ema": {"zh": "概率 EMA（实际 dt）", "en": "EMA (elapsed dt)"},
    "classification_ema_fixed": {"zh": "概率 EMA（固定 alpha）", "en": "Fixed-alpha EMA"},
    "classification_latest": {"zh": "最新值保持", "en": "Latest value"},
    "classification_passthrough": {"zh": "完全不平滑", "en": "Passthrough"},
}
POLICIES = {
    "classification_state_machine": {"zh": "状态机", "en": "State machine"},
    "classification_hysteresis": {"zh": "高级滞回", "en": "Advanced hysteresis"},
    "classification_hold": {"zh": "保持积分器", "en": "Hold integrator"},
    "none": {"zh": "直接映射", "en": "Direct mapping"},
}

SMOOTHER_PARAMETERS = {
    "classification_window": ("smoother_window_s", "max_hold_s", "stale_after_s"),
    "classification_ema": ("tau_s", "stale_after_s"),
    "classification_ema_fixed": ("fixed_alpha", "stale_after_s"),
    "classification_latest": ("stale_after_s",),
    "classification_passthrough": ("stale_after_s",),
}
POLICY_PARAMETERS = {
    "classification_state_machine": (
        "enter_threshold",
        "exit_threshold",
        "policy_window_s",
        "required_ratio",
    ),
    "classification_hysteresis": (
        "enter_threshold",
        "switch_threshold",
        "exit_threshold",
        "margin",
        "confirm_s",
        "min_dwell_s",
    ),
    "classification_hold": ("action_hold_s", "safe_between_actions_s"),
    "none": (),
}
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def resolve_output_protocol_path(path: str | Path) -> Path:
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        return candidate
    project_path = PROJECT_ROOT / candidate
    return project_path if project_path.exists() else candidate.resolve()


def load_output_protocol(path: str | Path) -> tuple[str, str, dict[str, tuple[str, float]]]:
    resolved = resolve_output_protocol_path(path)
    data = json.loads(resolved.read_text(encoding="utf-8"))
    mappings = data.get("mappings")
    if not isinstance(mappings, dict) or not mappings:
        raise ValueError("protocol mappings must be a non-empty object")
    catalog: dict[str, tuple[str, float]] = {}
    for raw in mappings.values():
        if not isinstance(raw, dict):
            raise ValueError("protocol mapping entries must be objects")
        signal, action = raw.get("signal"), raw.get("action")
        value = raw.get("value")
        if not isinstance(signal, str) or not signal or not isinstance(action, str) or not action:
            raise ValueError("protocol mappings require signal and action strings")
        if not isinstance(value, (int, float)):
            raise ValueError("protocol mapping values must be numeric")
        definition = (action, float(value))
        if signal in catalog and catalog[signal] != definition:
            raise ValueError(f"conflicting protocol definition for signal: {signal}")
        catalog[signal] = definition
    stream_name = data.get("stream_name")
    stream_type = data.get("stream_type")
    if not isinstance(stream_name, str) or not stream_name:
        raise ValueError("protocol stream_name must be a non-empty string")
    if not isinstance(stream_type, str) or not stream_type:
        raise ValueError("protocol stream_type must be a non-empty string")
    return stream_name, stream_type, catalog


def discover_lsl_streams(timeout: float = 0.2) -> list[dict[str, str]]:
    """Return a stable, user-facing snapshot of all currently visible LSL outlets."""
    try:
        from pylsl import resolve_streams
    except ImportError:
        return []
    try:
        streams = resolve_streams(wait_time=timeout)
    except Exception:
        return []
    result = []
    seen: set[tuple[str, str, str, str]] = set()
    for stream in streams:
        try:
            item = {
                "name": str(stream.name()),
                "type": str(stream.type()),
                "source_id": str(stream.source_id()),
                "channels": str(stream.channel_count()),
                "nominal_srate": str(float(stream.nominal_srate())),
            }
        except Exception:
            continue
        key = tuple(item.values())
        if key not in seen:
            seen.add(key)
            result.append(item)
    return sorted(result, key=lambda item: (item["name"], item["type"], item["source_id"]))


def adopt_lsl_rate(config: BridgeConfig, streams: list[dict[str, str]]) -> float | None:
    """Use the first configured regular-rate LSL source as the default bridge clock."""
    for mapping in config.mappings:
        if mapping.input_mode != "lsl":
            continue
        stream = next(
            (
                candidate
                for candidate in streams
                if candidate.get(mapping.stream_property) == mapping.stream_name
                and candidate["type"] == mapping.stream_type
            ),
            None,
        )
        if stream is None:
            continue
        rate_hz = float(stream.get("nominal_srate", "0"))
        if rate_hz > 0:
            config.input_rate_hz = rate_hz
            config.output_rate_hz = rate_hz
            return rate_hz
    return None


def rounded_points(x1: float, y1: float, x2: float, y2: float, radius: float) -> list[float]:
    radius = max(0.0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    return [
        x1 + radius,
        y1,
        x2 - radius,
        y1,
        x2,
        y1,
        x2,
        y1 + radius,
        x2,
        y2 - radius,
        x2,
        y2,
        x2 - radius,
        y2,
        x1 + radius,
        y2,
        x1,
        y2,
        x1,
        y2 - radius,
        x1,
        y1 + radius,
        x1,
        y1,
    ]


class RoundedPanel(tk.Canvas):
    def __init__(self, parent: tk.Misc, *, radius: int = 12, padding: int = 16) -> None:
        super().__init__(parent, background=BG, highlightthickness=0, borderwidth=0)
        self.radius, self.padding = radius, padding
        self.active = False
        self.content = tk.Frame(self, background=SURFACE, borderwidth=0)
        self.shape = self.create_polygon(
            rounded_points(0, 0, 100, 80, radius), smooth=True, fill=SURFACE, outline=""
        )
        self.window = self.create_window(padding, padding, anchor="nw", window=self.content)
        self.bind("<Configure>", self._resize)

    def set_active(self, active: bool) -> None:
        self.active = active
        self.itemconfigure(
            self.shape,
            outline=ACCENT if active else "",
            width=3 if active else 0,
        )

    def _resize(self, event: tk.Event[Any]) -> None:
        self.coords(
            self.shape, *rounded_points(1, 1, event.width - 1, event.height - 1, self.radius)
        )
        self.coords(self.window, self.padding, self.padding)
        self.itemconfigure(
            self.window,
            width=max(1, event.width - 2 * self.padding),
            height=max(1, event.height - 2 * self.padding),
        )


class RoundedButton(tk.Canvas):
    def __init__(
        self,
        parent: tk.Misc,
        *,
        text: str,
        command: Callable[[], None],
        width: int = 128,
        height: int = 42,
        fill: str = BUTTON,
        hover: str = BUTTON_HOVER,
        foreground: str = TEXT,
    ) -> None:
        super().__init__(
            parent,
            width=width,
            height=height,
            background=parent.cget("background"),
            highlightthickness=0,
            borderwidth=0,
            cursor="hand2",
            takefocus=True,
        )
        self.command, self.normal_fill, self.hover_fill, self.enabled = command, fill, hover, True
        self.normal_foreground = foreground
        self.shape = self.create_polygon(
            rounded_points(1, 1, width - 1, height - 1, 10), smooth=True, fill=fill, outline=""
        )
        self.label = self.create_text(
            width / 2, height / 2, text=text, fill=foreground, font=("TkDefaultFont", 11, "bold")
        )
        self.bind("<Enter>", lambda _: self._paint(self.hover_fill))
        self.bind("<Leave>", lambda _: self._paint(self.normal_fill))
        self.bind("<Button-1>", lambda _: self.invoke())
        self.bind("<Return>", lambda _: self.invoke())
        self.bind("<space>", lambda _: self.invoke())

    def _paint(self, color: str) -> None:
        if self.enabled:
            self.itemconfigure(self.shape, fill=color)

    def configure_text(self, value: str) -> None:
        self.itemconfigure(self.label, text=value)

    def set_colors(self, fill: str, hover: str, foreground: str = TEXT) -> None:
        self.normal_fill, self.hover_fill = fill, hover
        self.normal_foreground = foreground
        self.itemconfigure(self.shape, fill=fill)
        self.itemconfigure(self.label, fill=foreground)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        self.itemconfigure(self.shape, fill=self.normal_fill if enabled else "#dfe4e6")
        self.itemconfigure(self.label, fill=self.normal_foreground if enabled else "#98a2a8")

    def invoke(self) -> None:
        if self.enabled:
            self.command()


class FlatTextButton(tk.Label):
    def __init__(
        self,
        parent: tk.Misc,
        *,
        text: str,
        command: Callable[[], None],
        foreground: str = ACCENT,
    ) -> None:
        super().__init__(
            parent,
            text=text,
            foreground=foreground,
            activeforeground=foreground,
            background=parent.cget("background"),
            borderwidth=0,
            highlightthickness=0,
            cursor="hand2",
            takefocus=True,
            padx=4,
            pady=3,
        )
        self.command = command
        self.bind("<Button-1>", lambda _event: self.invoke())
        self.bind("<Return>", lambda _event: self.invoke())
        self.bind("<space>", lambda _event: self.invoke())

    def invoke(self) -> None:
        self.command()


class ToolTip:
    def __init__(self, widget: tk.Widget, text: str | Callable[[], str]) -> None:
        self.widget, self.text = widget, text
        self.window: tk.Toplevel | None = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _show(self, _event: tk.Event[Any] | None = None) -> None:
        value = self.text() if callable(self.text) else self.text
        if not value or self.window is not None:
            return
        window = tk.Toplevel(self.widget)
        window.overrideredirect(True)
        window.configure(background=TEXT)
        tk.Label(
            window,
            text=value,
            justify="left",
            background=TEXT,
            foreground="white",
            padx=8,
            pady=5,
        ).pack()
        x = self.widget.winfo_rootx()
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        window.geometry(f"+{x}+{y}")
        self.window = window

    def _hide(self, _event: tk.Event[Any] | None = None) -> None:
        if self.window is not None:
            self.window.destroy()
            self.window = None


class IconTabButton(tk.Canvas):
    """Rounded icon tab using packaged Font Awesome assets."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        icon: str,
        command: Callable[[], None],
        tooltip: str,
    ) -> None:
        super().__init__(
            parent,
            width=82,
            height=42,
            background=parent.cget("background"),
            highlightthickness=0,
            borderwidth=0,
            cursor="hand2",
            takefocus=True,
        )
        self.icon, self.command, self.active = icon, command, False
        self.shape = self.create_polygon(
            rounded_points(1, 1, 81, 41, 14), smooth=True, fill=BUTTON, outline=""
        )
        icon_path = Path(__file__).with_name("assets") / f"{icon}-dark.png"
        active_path = Path(__file__).with_name("assets") / f"{icon}-white.png"
        self._images = {
            False: tk.PhotoImage(file=icon_path),
            True: tk.PhotoImage(file=active_path),
        }
        self.icon_item = self.create_image(41, 21, image=self._images[False])
        self.bind("<Button-1>", lambda _event: self.invoke())
        self.bind("<Return>", lambda _event: self.invoke())
        self.bind("<space>", lambda _event: self.invoke())
        self.tooltip = ToolTip(self, tooltip)

    def set_active(self, active: bool) -> None:
        self.active = active
        self.itemconfigure(self.shape, fill=ACCENT if active else BUTTON)
        self.itemconfigure(self.icon_item, image=self._images[active])

    def invoke(self) -> None:
        self.command()


class RoundedScale(tk.Canvas):
    def __init__(self, parent: tk.Misc, variable: tk.DoubleVar) -> None:
        super().__init__(
            parent,
            height=34,
            background=SURFACE,
            highlightthickness=0,
            borderwidth=0,
            cursor="hand2",
        )
        self.variable = variable
        self._trace_id = variable.trace_add("write", self._variable_changed)
        self.bind("<Configure>", self._draw)
        self.bind("<Button-1>", self._set)
        self.bind("<B1-Motion>", self._set)
        self.bind("<Destroy>", self._remove_trace)

    def _variable_changed(self, *_args: Any) -> None:
        if self.winfo_exists():
            self._draw()

    def _remove_trace(self, _event: tk.Event[Any]) -> None:
        try:
            self.variable.trace_remove("write", self._trace_id)
        except tk.TclError:
            pass

    def _set(self, event: tk.Event[Any]) -> None:
        track_end = max(15, self.winfo_width() - 48)
        width = max(1, track_end - 14)
        self.variable.set(min(1.0, max(0.01, (event.x - 14) / width)))
        self._draw()

    def _draw(self, _event: tk.Event[Any] | None = None) -> None:
        self.delete("all")
        width, y = max(1, self.winfo_width()), 17
        track_end = max(15, width - 48)
        self.create_polygon(
            rounded_points(12, y - 4, track_end, y + 4, 4),
            smooth=True,
            fill=TRACK,
            outline="",
        )
        x = 14 + max(1, track_end - 14) * self.variable.get()
        self.create_polygon(
            rounded_points(12, y - 4, x, y + 4, 4), smooth=True, fill=ACCENT, outline=""
        )
        self.create_oval(x - 9, y - 9, x + 9, y + 9, fill=ACCENT, outline="")
        self.create_text(
            width - 4,
            y,
            text=f"{self.variable.get():.2f}",
            anchor="e",
            fill=TEXT,
            font=("TkDefaultFont", 9, "bold"),
        )


class RoundedScrollbar(tk.Canvas):
    def __init__(self, parent: tk.Misc, *, command: Callable[..., Any]) -> None:
        super().__init__(
            parent,
            width=12,
            background=SURFACE_ALT,
            highlightthickness=0,
            borderwidth=0,
            cursor="hand2",
        )
        self.command, self.first, self.last, self.drag_offset = command, 0.0, 1.0, 0.0
        self.bind("<Configure>", self._draw)
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)

    def set(self, first: str | float, last: str | float) -> None:
        self.first, self.last = float(first), float(last)
        self._draw()

    def _thumb(self) -> tuple[float, float]:
        height = max(1, self.winfo_height())
        start = 2 + self.first * (height - 4)
        return start, min(height - 2, max(start + 28, 2 + self.last * (height - 4)))

    def _draw(self, _event: tk.Event[Any] | None = None) -> None:
        self.delete("all")
        height = max(1, self.winfo_height())
        self.create_polygon(
            rounded_points(3, 2, 9, height - 2, 3), smooth=True, fill=TRACK, outline=""
        )
        start, end = self._thumb()
        self.create_polygon(
            rounded_points(2, start, 10, end, 4), smooth=True, fill="#9fb5bb", outline=""
        )

    def _press(self, event: tk.Event[Any]) -> None:
        start, end = self._thumb()
        if start <= event.y <= end:
            self.drag_offset = event.y - start
        else:
            self.command("scroll", -1 if event.y < start else 1, "pages")

    def _drag(self, event: tk.Event[Any]) -> None:
        height, span = max(1, self.winfo_height() - 4), self.last - self.first
        first = min(1.0 - span, max(0.0, (event.y - self.drag_offset - 2) / height))
        self.command("moveto", first)


class RealtimeCurve(tk.Canvas):
    def __init__(self, parent: tk.Misc, *, samples: int = 140) -> None:
        super().__init__(
            parent,
            height=92,
            background=SURFACE_ALT,
            highlightthickness=0,
            borderwidth=0,
        )
        self.samples = samples
        self.colors: dict[str, str] = {}
        self.history: dict[str, deque[float]] = {}
        self.bind("<Configure>", self._draw)

    def configure_series(self, series: dict[str, str]) -> None:
        self.colors = dict(series)
        self.history = {
            name: self.history.get(name, deque([0.0] * self.samples, maxlen=self.samples))
            for name in series
        }
        self._draw()

    def append(self, values: dict[str, float]) -> None:
        for name, history in self.history.items():
            history.append(min(1.0, max(0.0, float(values.get(name, 0.0)))))
        self._draw()

    def _draw(self, _event: tk.Event[Any] | None = None) -> None:
        self.delete("all")
        width, height = max(2, self.winfo_width()), max(2, self.winfo_height())
        left, top, right, bottom = 28, 8, width - 8, height - 18
        for value in (0.0, 0.5, 1.0):
            y = bottom - value * (bottom - top)
            self.create_line(left, y, right, y, fill="#dce4e6", width=1)
            self.create_text(
                left - 5, y, text=f"{value:g}", anchor="e", fill=MUTED, font=("TkDefaultFont", 8)
            )
        for name, history in self.history.items():
            values = tuple(history)
            if len(values) < 2:
                continue
            span = max(1, len(values) - 1)
            points: list[float] = []
            for index, value in enumerate(values):
                points.extend(
                    (
                        left + index / span * (right - left),
                        bottom - value * (bottom - top),
                    )
                )
            self.create_line(*points, fill=self.colors[name], width=2, smooth=True)


class StateTransitionEditor(tk.Canvas):
    """Small, direct-manipulation editor for policy transition definitions."""

    LAYOUT_ITERATIONS = 96
    LAYOUT_STEPS_PER_FRAME = 3
    LAYOUT_FRAME_MS = 16
    NODE_REPULSION = 14000.0
    NODE_CLEARANCE = 104.0
    EDGE_SPRING = 0.0025
    EDGE_LENGTH = 210.0
    NODE_HALF_WIDTH = 38.0
    NODE_HALF_HEIGHT = 22.0
    NODE_VIEW_PADDING = 2.0
    NODE_DRAG_MODIFIER_MASK = 0x0008 if sys.platform == "darwin" else 0x0004

    CONDITION_VARIABLES = (
        ("P_source", "转移源状态概率P_source", "Source state probability P_source"),
        ("P_target", "转移目标状态概率P_target", "Target state probability P_target"),
        ("P_X", "状态X概率P_X", "State X probability P_X"),
        ("coverage", "信号覆盖率", "Signal coverage"),
    )
    CONDITION_OPERATORS = (">", "<", "=", "≈", "≥", "≤", "≠")
    CONDITION_JOINS = (("and", "且", "AND"), ("or", "或", "OR"))

    def __init__(
        self,
        parent: tk.Misc,
        config: BridgeConfig,
        lang_getter: Callable[[], str],
        parameter_vars: dict[str, tk.Variable] | None = None,
    ) -> None:
        super().__init__(
            parent, height=250, background=SURFACE_ALT, highlightthickness=0, borderwidth=0
        )
        self.config, self.lang_getter = config, lang_getter
        self.parameter_vars = parameter_vars or {}
        self.nodes: dict[str, tuple[float, float]] = {}
        self.node_items: dict[str, int] = {}
        self.edge_items: dict[int, dict[str, Any]] = {}
        self.selected_edge: int | None = None
        self.drag: dict[str, Any] | None = None
        self.editor: tk.Entry | None = None
        self.condition_window: tk.Toplevel | None = None
        self.condition_rows: list[dict[str, Any]] = []
        self.condition_edge_index: int | None = None
        self._topology_signature: tuple[Any, ...] | None = None
        self._layout_job: str | None = None
        self._layout_state: dict[str, Any] | None = None
        self._last_canvas_width: float | None = None
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Double-Button-1>", self._double_click)
        self.bind("<Configure>", lambda _event: self.redraw())

    def _signals(self) -> list[str]:
        return [item.signal for item in self.config.mappings]

    def _default_condition(self, target: str) -> str:
        threshold = self.config.policy_config.get("enter_threshold", 0.60)
        ratio = self.config.policy_config.get("required_ratio", 0.80)
        window = self.config.policy_config.get("window_s", 0.10)
        return f"P_{target} >= {float(threshold):.2f} & R_{float(window):g}s >= {float(ratio):.2f}"

    def _default_condition_config(self, source: str, target: str) -> dict[str, Any]:
        threshold = self.config.policy_config.get("enter_threshold", 0.60)
        if source != self._safe_class() and target == self._safe_class():
            threshold = self.config.policy_config.get("exit_threshold", 0.40)
        variable = "P_target" if source == self._safe_class() else "P_source"
        return {
            "time_window_s": float(self.config.policy_config.get("window_s", 0.10)),
            "conditions": [
                {
                    "join": "and",
                    "variable": variable,
                    "state": target if variable == "P_target" else source,
                    "operator": "≥" if source == self._safe_class() else "≤",
                    "threshold": float(threshold),
                }
            ],
        }

    def _default_exit_condition(self, source: str) -> str:
        threshold = self.config.policy_config.get("exit_threshold", 0.40)
        ratio = self.config.policy_config.get("required_ratio", 0.80)
        window = self.config.policy_config.get("window_s", 0.10)
        return f"P_{source} <= {float(threshold):.2f} & R_{float(window):g}s >= {float(ratio):.2f}"

    def _safe_class(self) -> str:
        return str(self.config.policy_config.get("safe_class", "idle"))

    def _canvas_size(self) -> tuple[float, float]:
        width = float(self.winfo_width())
        height = float(self.winfo_height())
        if width <= 1:
            width = float(self.winfo_reqwidth())
        if height <= 1:
            height = float(self.winfo_reqheight())
        return (
            max(width, 2 * (self.NODE_HALF_WIDTH + self.NODE_VIEW_PADDING)),
            max(height, 2 * (self.NODE_HALF_HEIGHT + self.NODE_VIEW_PADDING)),
        )

    def _clamp_node_position(
        self,
        x: float,
        y: float,
        width: float | None = None,
        height: float | None = None,
    ) -> tuple[float, float]:
        if width is None or height is None:
            width, height = self._canvas_size()
        min_x = self.NODE_HALF_WIDTH + self.NODE_VIEW_PADDING
        min_y = self.NODE_HALF_HEIGHT + self.NODE_VIEW_PADDING
        return (
            min(width - min_x, max(min_x, x)),
            min(height - min_y, max(min_y, y)),
        )

    def _ensure_nodes(self) -> None:
        signals = self._signals()
        saved = self.config.policy_config.setdefault("transition_positions", {})
        width, height = self._canvas_size()
        transitions = self._transitions()
        degrees = {signal: 0 for signal in signals}
        for edge in transitions:
            if edge["source"] in degrees and edge["target"] in degrees:
                degrees[edge["source"]] += 1
                degrees[edge["target"]] += 1
        ranked = sorted(signals, key=lambda signal: (-degrees[signal], signal))
        for _index, signal in enumerate(signals):
            position = saved.get(signal)
            if isinstance(position, (list, tuple)) and len(position) == 2:
                self.nodes[signal] = (float(position[0]), float(position[1]))
            else:
                rank = ranked.index(signal)
                if rank == 0:
                    self.nodes[signal] = (width / 2, height / 2)
                else:
                    angle = 2 * math.pi * (rank - 1) / max(1, len(signals) - 1)
                    radius = min(width, height) * 0.32
                    self.nodes[signal] = (
                        width / 2 + radius * math.cos(angle),
                        height / 2 + radius * math.sin(angle),
                    )
            self.nodes[signal] = self._clamp_node_position(*self.nodes[signal], width, height)
        for signal in list(self.nodes):
            if signal not in signals:
                self.nodes.pop(signal)
                saved.pop(signal, None)
        for signal in signals:
            saved[signal] = [self.nodes[signal][0], self.nodes[signal][1]]

    def _spring_pairs(self, positions: dict[str, tuple[float, float]]) -> list[tuple[str, str]]:
        edge_pairs = [
            (edge["source"], edge["target"])
            for edge in self._transitions()
            if edge["source"] in positions and edge["target"] in positions
        ]
        return list(dict.fromkeys(tuple(sorted(pair)) for pair in edge_pairs))

    def _layout_iteration(
        self,
        positions: dict[str, tuple[float, float]],
        signals: list[str],
        spring_pairs: list[tuple[str, str]],
        locked: set[str],
        width: float,
        height: float,
    ) -> float:
        """Advance the two-force model: node repulsion and weak edge attraction."""
        forces = {signal: [0.0, 0.0] for signal in signals}
        for index, left in enumerate(signals):
            for right_index, right in enumerate(signals[index + 1 :], start=index + 1):
                dx = positions[right][0] - positions[left][0]
                dy = positions[right][1] - positions[left][1]
                raw_distance = math.hypot(dx, dy)
                if raw_distance < 1e-6:
                    angle = 2 * math.pi * (index + right_index + 1) / max(2, len(signals))
                    unit_x, unit_y = math.cos(angle), math.sin(angle)
                else:
                    unit_x, unit_y = dx / raw_distance, dy / raw_distance
                distance = max(12.0, raw_distance)
                overlap_boost = 0.30 * max(0.0, self.NODE_CLEARANCE - distance)
                force = self.NODE_REPULSION / (distance * distance) + overlap_boost
                fx, fy = force * unit_x, force * unit_y
                forces[left][0] -= fx
                forces[left][1] -= fy
                forces[right][0] += fx
                forces[right][1] += fy
        for left, right in spring_pairs:
            dx = positions[right][0] - positions[left][0]
            dy = positions[right][1] - positions[left][1]
            distance = max(1.0, math.hypot(dx, dy))
            force = self.EDGE_SPRING * max(0.0, distance - self.EDGE_LENGTH)
            fx, fy = force * dx / distance, force * dy / distance
            forces[left][0] += fx
            forces[left][1] += fy
            forces[right][0] -= fx
            forces[right][1] -= fy
        maximum_displacement = 0.0
        for signal in signals:
            if signal in locked:
                continue
            x, y = positions[signal]
            fx, fy = forces[signal]
            move_x = max(-18.0, min(18.0, fx))
            move_y = max(-18.0, min(18.0, fy))
            positions[signal] = self._clamp_node_position(x + move_x, y + move_y, width, height)
            maximum_displacement = max(maximum_displacement, math.hypot(move_x, move_y))
        return maximum_displacement

    def _cancel_layout(self) -> None:
        if self._layout_job is not None:
            try:
                self.after_cancel(self._layout_job)
            except tk.TclError:
                pass
        self._layout_job = None
        self._layout_state = None

    def _start_elastic_layout(self, width: float, height: float) -> None:
        self._cancel_layout()
        signals = self._signals()
        if len(signals) < 2:
            return
        safe = self._safe_class()
        locked = {safe} if safe in signals else set()
        positions = {
            signal: self._clamp_node_position(x, y, width, height)
            for signal, (x, y) in self.nodes.items()
        }
        self._layout_state = {
            "positions": positions,
            "signals": signals,
            "spring_pairs": self._spring_pairs(positions),
            "locked": locked,
            "width": width,
            "height": height,
            "iteration": 0,
        }
        self._layout_job = self.after(self.LAYOUT_FRAME_MS, self._animate_layout)

    def _animate_layout(self) -> None:
        self._layout_job = None
        state = self._layout_state
        if state is None or not self.winfo_exists():
            return
        width, height = self._canvas_size()
        state["width"], state["height"] = width, height
        for signal, (x, y) in state["positions"].items():
            state["positions"][signal] = self._clamp_node_position(x, y, width, height)
        maximum_displacement = 0.0
        for _step in range(self.LAYOUT_STEPS_PER_FRAME):
            maximum_displacement = max(
                maximum_displacement,
                self._layout_iteration(
                    state["positions"],
                    state["signals"],
                    state["spring_pairs"],
                    state["locked"],
                    state["width"],
                    state["height"],
                ),
            )
            state["iteration"] += 1
            if state["iteration"] >= self.LAYOUT_ITERATIONS:
                break
        self.nodes.update(state["positions"])
        self._persist_positions()
        self._render_graph(self._transitions())
        if state["iteration"] < self.LAYOUT_ITERATIONS and maximum_displacement > 0.02:
            self._layout_job = self.after(self.LAYOUT_FRAME_MS, self._animate_layout)
        else:
            self._layout_state = None
            self._center_nodes_horizontally()
            self._render_graph(self._transitions())

    def _center_nodes_horizontally(self) -> None:
        """Translate the whole graph without changing its shape or vertical position."""
        if not self.nodes or self.drag is not None:
            return
        width, _height = self._canvas_size()
        xs = [x for x, _y in self.nodes.values()]
        offset = width / 2 - (min(xs) + max(xs)) / 2
        self.nodes = {signal: (x + offset, y) for signal, (x, y) in self.nodes.items()}
        if self._layout_state is not None:
            self._layout_state["positions"].update(self.nodes)
        self._persist_positions()

    def _persist_positions(self) -> None:
        saved = self.config.policy_config.setdefault("transition_positions", {})
        for signal, (x, y) in self.nodes.items():
            saved[signal] = [x, y]

    def _transitions(self) -> list[dict[str, Any]]:
        transitions = self.config.policy_config.setdefault("transitions", [])
        valid = set(self._signals())
        safe = self._safe_class()
        transitions[:] = [
            edge
            for edge in transitions
            if isinstance(edge, dict)
            and edge.get("source") in valid
            and edge.get("target") in valid
            and edge.get("source") != edge.get("target")
        ]
        if not transitions and self._signals():
            transitions.extend(
                {
                    "source": source,
                    "target": target,
                    "condition": (
                        self._default_condition(target)
                        if source == safe
                        else self._default_exit_condition(source)
                    ),
                    "condition_config": self._default_condition_config(source, target),
                    "weight": 1.0,
                }
                for signal in self._signals()
                if signal != safe
                for source, target in ((safe, signal), (signal, safe))
            )
        for edge in transitions:
            if not edge.get("condition") or "R_" not in str(edge.get("condition")):
                edge["condition"] = (
                    self._default_condition(edge["target"])
                    if edge["source"] == safe
                    else self._default_exit_condition(edge["source"])
                )
            edge.setdefault(
                "condition_config", self._default_condition_config(edge["source"], edge["target"])
            )
        return transitions

    def redraw(self) -> None:
        if not self.winfo_exists():
            return
        columns = max(1, math.ceil(math.sqrt(max(1, len(self._signals())))))
        rows = math.ceil(max(1, len(self._signals())) / columns)
        desired_height = max(250, 70 + rows * 95)
        if int(self.cget("height")) != desired_height:
            self.configure(height=desired_height)
        transitions = self._transitions()
        topology_signature = (
            tuple(self._signals()),
            tuple((edge.get("source"), edge.get("target")) for edge in transitions),
        )
        layout_changed = topology_signature != self._topology_signature
        self._topology_signature = topology_signature
        self._ensure_nodes()
        width, _height = self._canvas_size()
        if width != self._last_canvas_width:
            self._center_nodes_horizontally()
            self._last_canvas_width = width
        if layout_changed:
            self._start_elastic_layout(*self._canvas_size())
        self._render_graph(transitions)

    def _render_graph(self, transitions: list[dict[str, Any]]) -> None:
        self.delete("all")
        self.node_items.clear()
        self.edge_items.clear()
        for index, edge in enumerate(transitions):
            source, target = edge["source"], edge["target"]
            if source not in self.nodes or target not in self.nodes:
                continue
            points, curved = self._edge_geometry(source, target, transitions)
            item = self.create_line(
                *points, arrow=tk.LAST, fill=ACCENT, width=3, smooth=curved, tags=("edge",)
            )
            self.edge_items[item] = {"index": index, "source": source, "target": target}
        colors = {
            item.signal: item.color or action_color(index)
            for index, item in enumerate(self.config.mappings)
        }
        for signal, (x, y) in self.nodes.items():
            self.node_items[signal] = self.create_oval(
                x - self.NODE_HALF_WIDTH,
                y - self.NODE_HALF_HEIGHT,
                x + self.NODE_HALF_WIDTH,
                y + self.NODE_HALF_HEIGHT,
                fill=colors[signal],
                outline=TEXT,
                width=1,
                tags=("node",),
            )
            self.create_text(x, y, text=signal, fill="#ffffff", width=120, tags=("node_label",))

    def _edge_geometry(
        self, source: str, target: str, transitions: list[dict[str, Any]]
    ) -> tuple[tuple[float, ...], bool]:
        x1, y1 = self.nodes[source]
        x2, y2 = self.nodes[target]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        reverse = any(
            other.get("source") == target and other.get("target") == source for other in transitions
        )
        if not reverse:
            start = (x1 + dx / length * 40, y1 + dy / length * 40)
            end = (x2 - dx / length * 40, y2 - dy / length * 40)
            return (*start, *end), False
        bend = 52.0
        control = (
            (x1 + x2) / 2 - dy / length * bend,
            (y1 + y2) / 2 + dx / length * bend,
        )
        start_dx, start_dy = control[0] - x1, control[1] - y1
        end_dx, end_dy = x2 - control[0], y2 - control[1]
        start_len = math.hypot(start_dx, start_dy) or 1.0
        end_len = math.hypot(end_dx, end_dy) or 1.0
        start = (x1 + start_dx / start_len * 40, y1 + start_dy / start_len * 40)
        end = (x2 - end_dx / end_len * 40, y2 - end_dy / end_len * 40)
        return (*start, *control, *end), True

    def _node_at(self, x: float, y: float, *, exclude: str | None = None) -> str | None:
        return next(
            (
                name
                for name, (nx, ny) in self.nodes.items()
                if name != exclude
                if (x - nx) ** 2 + (y - ny) ** 2 <= 42**2
            ),
            None,
        )

    def _edge_at(self, x: float, y: float) -> int | None:
        best, distance = None, 24.0
        transitions = self._transitions()
        for item, data in self.edge_items.items():
            points, curved = self._edge_geometry(data["source"], data["target"], transitions)
            if curved:
                x1, y1, cx, cy, x2, y2 = points
                distance_now = min(
                    math.hypot(
                        x - ((1 - t) ** 2 * x1 + 2 * (1 - t) * t * cx + t**2 * x2),
                        y - ((1 - t) ** 2 * y1 + 2 * (1 - t) * t * cy + t**2 * y2),
                    )
                    for t in (i / 20 for i in range(21))
                )
            else:
                x1, y1, x2, y2 = points
                dx, dy = x2 - x1, y2 - y1
                length2 = dx * dx + dy * dy or 1.0
                ratio = min(1.0, max(0.0, ((x - x1) * dx + (y - y1) * dy) / length2))
                distance_now = math.hypot(x - (x1 + ratio * dx), y - (y1 + ratio * dy))
            if distance_now < distance:
                best, distance = item, distance_now
        return best

    def _press(self, event: tk.Event[Any]) -> None:
        node = self._node_at(event.x, event.y)
        edge = self._edge_at(event.x, event.y)
        if edge is not None:
            self.selected_edge = edge
            self.itemconfigure(edge, fill="#d65c5c", width=5)
        if node is not None:
            self._cancel_layout()
            node_x, node_y = self.nodes[node]
            mode = "node" if self._node_drag_modifier_active(event) else "edge"
            self.drag = {
                "mode": mode,
                "node": node,
                "start": (event.x, event.y),
                "origin": (node_x, node_y),
                "offset": (node_x - event.x, node_y - event.y),
                "edge_index": self.edge_items[edge]["index"] if edge is not None else None,
                "moved": False,
            }

    def _node_drag_modifier_active(self, event: tk.Event[Any]) -> bool:
        return bool(int(getattr(event, "state", 0)) & self.NODE_DRAG_MODIFIER_MASK)

    def _drag(self, event: tk.Event[Any]) -> None:
        if self.drag is None:
            return
        node = self.drag["node"]
        start_x, start_y = self.drag["start"]
        moved = math.hypot(event.x - start_x, event.y - start_y) > 10
        if self.drag["mode"] == "node":
            if not self._node_drag_modifier_active(event):
                return
            self.drag["moved"] = bool(self.drag["moved"] or moved)
            offset_x, offset_y = self.drag["offset"]
            self.nodes[node] = self._clamp_node_position(event.x + offset_x, event.y + offset_y)
            self._persist_positions()
            self._render_graph(self._transitions())
            return
        self.drag["moved"] = bool(self.drag["moved"] or moved)
        candidate = self._node_at(event.x, event.y, exclude=node)
        if candidate is not None and moved:
            self.drag["target"] = candidate
        else:
            self.drag.pop("target", None)

    def _release(self, event: tk.Event[Any]) -> None:
        if self.drag is None:
            return
        node = self.drag["node"]
        mode = self.drag["mode"]
        moved = bool(self.drag["moved"])
        if mode == "edge":
            target = self.drag.get("target") or self._node_at(event.x, event.y, exclude=node)
        else:
            target = None
        if moved and target is not None:
            transitions = self._transitions()
            safe = self._safe_class()
            edge_index = self.drag.get("edge_index")
            if isinstance(edge_index, int) and edge_index < len(transitions):
                index = edge_index
                edge = transitions[index]
                new_source, new_target = edge["source"], edge["target"]
                if new_source == node:
                    new_source = target
                elif new_target == node:
                    new_target = target
                if new_source != new_target:
                    edge["source"], edge["target"] = new_source, new_target
            else:
                if not any(
                    edge["source"] == node and edge["target"] == target for edge in transitions
                ):
                    transitions.append(
                        {
                            "source": node,
                            "target": target,
                            "condition": (
                                self._default_condition(target)
                                if node == safe
                                else self._default_exit_condition(node)
                            ),
                            "condition_config": self._default_condition_config(node, target),
                            "weight": 1.0,
                        }
                    )
        self._persist_positions()
        self.drag = None
        self.redraw()
        if moved and mode == "node":
            self._start_elastic_layout(*self._canvas_size())

    def _double_click(self, event: tk.Event[Any]) -> None:
        edge = self._edge_at(event.x, event.y)
        if edge is None or edge not in self.edge_items:
            return
        index = self.edge_items[edge]["index"]
        transitions = self._transitions()
        if index >= len(transitions):
            return
        self._open_condition_window(index)

    def _condition_config(self, edge: dict[str, Any]) -> dict[str, Any]:
        config = edge.get("condition_config")
        if isinstance(config, dict) and isinstance(config.get("conditions"), list):
            return {
                "time_window_s": float(config.get("time_window_s", 0.10)),
                "conditions": [dict(row) for row in config["conditions"] if isinstance(row, dict)],
            }
        return self._default_condition_config(str(edge["source"]), str(edge["target"]))

    def _open_condition_window(self, index: int) -> None:
        transitions = self._transitions()
        if index >= len(transitions):
            return
        if self.condition_window is not None and self.condition_window.winfo_exists():
            self.condition_window.destroy()
        edge = transitions[index]
        window = self.condition_window = tk.Toplevel(self)
        window.title("转移条件" if self.lang_getter() == "zh" else "Transition condition")
        window.configure(background=SURFACE)
        window.transient(self.winfo_toplevel())
        window.grab_set()
        self.condition_edge_index = index
        # Compatibility handle for callers that used the old inline editor API.
        self.editor = tk.Entry(window)
        self.condition_rows = []
        body = tk.Frame(window, background=SURFACE, padx=14, pady=12)
        body.pack(fill="both", expand=True)
        transition_text = f"{edge['source']} → {edge['target']}"
        tk.Label(
            body,
            text=(
                f"转移配置：{transition_text}"
                if self.lang_getter() == "zh"
                else f"Transition: {transition_text}"
            ),
            background=SURFACE,
            foreground=TEXT,
            font=("TkDefaultFont", 13, "bold"),
        ).grid(row=0, column=0, columnspan=7, sticky="w", pady=(0, 12))
        tk.Label(
            body,
            text="时间窗口 (s)" if self.lang_getter() == "zh" else "Time window (s)",
            background=SURFACE,
            foreground=TEXT,
        ).grid(row=1, column=0, sticky="w", pady=(0, 8))
        config = self._condition_config(edge)
        window_var = tk.StringVar(value=str(config["time_window_s"]))
        self._condition_entry(body, window_var, width=10).grid(
            row=1, column=1, sticky="w", pady=(0, 8)
        )
        rows_frame = tk.Frame(body, background=SURFACE)
        rows_frame.grid(row=2, column=0, columnspan=7, sticky="ew")
        for column, text in (
            (1, "条件变量" if self.lang_getter() == "zh" else "Variable"),
            (2, "状态" if self.lang_getter() == "zh" else "State"),
            (3, "关系" if self.lang_getter() == "zh" else "Operator"),
            (4, "阈值" if self.lang_getter() == "zh" else "Threshold"),
        ):
            tk.Label(
                rows_frame,
                text=text,
                background=SURFACE,
                foreground=MUTED,
            ).grid(row=0, column=column, sticky="w", padx=3, pady=(0, 2))

        def add_row(row_data: dict[str, Any] | None = None) -> None:
            row_data = row_data or {
                "join": "and",
                "variable": "P_target",
                "state": edge["target"],
                "operator": "≥",
                "threshold": 0.60,
            }
            row_index = len(self.condition_rows)
            grid_row = row_index + 1
            variable_key = str(row_data.get("variable", "P_target"))
            variable_label = next(
                (
                    zh if self.lang_getter() == "zh" else en
                    for key, zh, en in self.CONDITION_VARIABLES
                    if key == variable_key
                ),
                variable_key,
            )
            join_key = str(row_data.get("join", "and"))
            join_label = next(
                (
                    zh if self.lang_getter() == "zh" else en
                    for key, zh, en in self.CONDITION_JOINS
                    if key == join_key
                ),
                join_key,
            )
            values = {
                key: tk.StringVar(value=str(row_data.get(key, default)))
                for key, default in (
                    ("join", "and"),
                    ("variable", "P_target"),
                    ("state", edge["target"]),
                    ("operator", "≥"),
                    ("threshold", 0.60),
                )
            }
            values["variable"].set(variable_label)
            values["join"].set(join_label)
            if row_index:
                self._condition_menu(
                    rows_frame,
                    values["join"],
                    tuple(
                        zh if self.lang_getter() == "zh" else en
                        for _key, zh, en in self.CONDITION_JOINS
                    ),
                    width=6,
                ).grid(row=grid_row, column=0, padx=3, pady=3)
            self._condition_menu(
                rows_frame,
                values["variable"],
                tuple(
                    zh if self.lang_getter() == "zh" else en
                    for _key, zh, en in self.CONDITION_VARIABLES
                ),
                width=12,
            ).grid(row=grid_row, column=1, padx=3, pady=3)
            self._condition_menu(
                rows_frame,
                values["state"],
                tuple(self._signals()),
                width=10,
            ).grid(row=grid_row, column=2, padx=3, pady=3)
            self._condition_menu(
                rows_frame,
                values["operator"],
                self.CONDITION_OPERATORS,
                width=5,
            ).grid(row=grid_row, column=3, padx=3, pady=3)
            self._condition_entry(rows_frame, values["threshold"], width=10).grid(
                row=grid_row, column=4, padx=3, pady=3
            )
            self.condition_rows.append(values)

        for row in config["conditions"] or [{}]:
            add_row(row)
        FlatTextButton(
            body,
            text="+ 添加条件" if self.lang_getter() == "zh" else "+ Add condition",
            command=add_row,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 10))
        buttons = tk.Frame(body, background=SURFACE)
        buttons.grid(row=4, column=0, columnspan=7, sticky="e")
        FlatTextButton(
            buttons, text="取消" if self.lang_getter() == "zh" else "Cancel", command=window.destroy
        ).pack(side="right", padx=(6, 0))
        FlatTextButton(
            buttons,
            text="确定" if self.lang_getter() == "zh" else "Apply",
            command=lambda: self._commit_condition_dialog(window_var),
        ).pack(side="right")
        window.bind("<Escape>", lambda _event: window.destroy())

    @staticmethod
    def _condition_entry(parent: tk.Misc, variable: tk.StringVar, *, width: int) -> tk.Entry:
        return tk.Entry(
            parent,
            textvariable=variable,
            width=width,
            background=SURFACE,
            foreground=TEXT,
            insertbackground=TEXT,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
        )

    @staticmethod
    def _condition_menu(
        parent: tk.Misc,
        variable: tk.StringVar,
        values: tuple[str, ...],
        *,
        width: int,
    ) -> tk.OptionMenu:
        menu = tk.OptionMenu(parent, variable, *values)
        menu.configure(
            width=width,
            background=SURFACE,
            activebackground=SURFACE_ALT,
            foreground=TEXT,
            activeforeground=TEXT,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
        )
        menu["menu"].configure(
            background=SURFACE,
            activebackground=SURFACE_ALT,
            foreground=TEXT,
            activeforeground=TEXT,
        )
        return menu

    def _commit_condition_dialog(self, window_var: tk.StringVar) -> None:
        if self.condition_edge_index is None:
            return
        try:
            window_s = float(window_var.get())
            if not math.isfinite(window_s) or window_s <= 0:
                raise ValueError
            rows = []
            for values in self.condition_rows:
                threshold = float(values["threshold"].get())
                if not math.isfinite(threshold):
                    raise ValueError
                join = next(
                    (
                        key
                        for key, zh, en in self.CONDITION_JOINS
                        if values["join"].get() in {zh, en}
                    ),
                    "and",
                )
                variable = next(
                    (
                        key
                        for key, zh, en in self.CONDITION_VARIABLES
                        if values["variable"].get() in {zh, en}
                    ),
                    values["variable"].get(),
                )
                rows.append(
                    {
                        "join": join,
                        "variable": variable,
                        "state": values["state"].get(),
                        "operator": values["operator"].get(),
                        "threshold": threshold,
                    }
                )
        except (TypeError, ValueError):
            return
        transitions = self._transitions()
        if self.condition_edge_index >= len(transitions):
            return
        edge = transitions[self.condition_edge_index]
        edge["condition_config"] = {"time_window_s": window_s, "conditions": rows}
        edge["condition"] = self._serialize_condition(edge, edge["condition_config"])
        self._apply_condition_to_policy(edge, edge["condition"])
        if self.condition_window is not None:
            self.condition_window.destroy()
        self.condition_window = None
        self.condition_edge_index = None
        self.editor = None
        self.redraw()

    def _commit_condition_from_event(self, index: int) -> str:
        self._commit_condition(index)
        return "break"

    def _commit_condition(self, index: int) -> None:
        if self.editor is None:
            return
        condition = self.editor.get().strip()
        if condition:
            transitions = self._transitions()
            if index < len(transitions):
                edge = transitions[index]
                edge["condition"] = condition
                edge["condition_config"] = self._parse_legacy_condition(edge, condition)
                self._apply_condition_to_policy(edge, condition)
        if self.condition_window is not None:
            self.condition_window.destroy()
            self.condition_window = None
        else:
            self.editor.destroy()
        self.editor = None
        self.redraw()

    def _parse_legacy_condition(self, edge: dict[str, Any], condition: str) -> dict[str, Any]:
        config = self._default_condition_config(edge["source"], edge["target"])
        match = re.search(r"R_(\d+(?:\.\d+)?)s", condition)
        if match:
            config["time_window_s"] = float(match.group(1))
        rows = []
        for part in condition.split("&"):
            parsed = re.fullmatch(r"\s*P_(\S+)\s*(>=|<=|>|<|=|≈|≠)\s*([+-]?\d+(?:\.\d+)?)\s*", part)
            if parsed:
                rows.append(
                    {
                        "join": "and",
                        "variable": "P_X",
                        "state": parsed.group(1),
                        "operator": parsed.group(2),
                        "threshold": float(parsed.group(3)),
                    }
                )
        if rows:
            config["conditions"] = rows
        return config

    def _serialize_condition(self, edge: dict[str, Any], config: dict[str, Any]) -> str:
        terms = []
        for row in config.get("conditions", []):
            variable = row.get("variable", "P_target")
            if variable in {"P_X", "coverage"}:
                variable = f"P_{row.get('state', edge['target'])}" if variable == "P_X" else "R"
            terms.append(
                f"{variable} {row.get('operator', '>=')} {float(row.get('threshold', 0.0)):g}"
            )
        expression = " & ".join(terms) or "P_target >= 0.60"
        window = float(config.get("time_window_s", 0.10))
        return f"{expression} & R_{window:g}s >= 0.80"

    def _apply_condition_to_policy(self, edge: dict[str, Any], condition: str) -> None:
        """Project an edited graph formula into the active policy parameters."""
        match = re.fullmatch(
            r"P_(?P<signal>[^\s]+)\s*(?P<operator>>=|<=|≥|≤)\s*"
            r"(?P<threshold>0(?:\.\d+)?|1(?:\.0+)?)\s*&\s*"
            r"R_(?P<window>\d+(?:\.\d+)?)s\s*>=\s*"
            r"(?P<ratio>0(?:\.\d+)?|1(?:\.0+)?)",
            condition,
        )
        if match is None:
            return
        safe = self._safe_class()
        source, target = edge.get("source"), edge.get("target")
        expected = target if source == safe else source if target == safe else None
        if expected is None or match.group("signal") != expected:
            return
        threshold = float(match.group("threshold"))
        window = float(match.group("window"))
        ratio = float(match.group("ratio"))
        if window < 0 or not 0 < ratio <= 1:
            return
        if source == safe:
            self.config.policy_config["enter_threshold"] = threshold
            self.config.enter_threshold = threshold
            if "enter_threshold" in self.parameter_vars:
                self.parameter_vars["enter_threshold"].set(threshold)
        else:
            self.config.policy_config["exit_threshold"] = threshold
            self.config.exit_threshold = threshold
            if "exit_threshold" in self.parameter_vars:
                self.parameter_vars["exit_threshold"].set(threshold)
        self.config.policy_config["window_s"] = window
        self.config.policy_config["required_ratio"] = ratio
        if "policy_window_s" in self.parameter_vars:
            self.parameter_vars["policy_window_s"].set(window)
        if "required_ratio" in self.parameter_vars:
            self.parameter_vars["required_ratio"].set(ratio)

    def _draw_condition_label(self, edge: dict[str, Any], target: str, x: float, y: float) -> None:
        condition = str(edge.get("condition", self._default_condition(target)))
        operator = "<=" if "<=" in condition else ">="
        threshold = condition.split(operator, 1)[1].split("&", 1)[0].strip()
        ratio = (
            condition.split("R_", 1)[1].split(">=", 1)[-1].strip() if "R_" in condition else "0.80"
        )
        window = condition.split("R_", 1)[1].split("s", 1)[0] if "R_" in condition else "0.10"
        self.create_text(x - 38, y - 7, text="P", fill=TEXT, font=("TkDefaultFont", 9, "bold"))
        self.create_text(
            x - 31,
            y - 1,
            text=target,
            fill=TEXT,
            font=("TkDefaultFont", 6),
            anchor="w",
        )
        self.create_text(
            x - 12,
            y - 7,
            text=f" {operator.replace('<=', '≤').replace('>=', '≥')} {threshold}",
            fill=TEXT,
            font=("TkDefaultFont", 9, "bold"),
            anchor="w",
        )
        self.create_text(x - 38, y + 8, text="R", fill=TEXT, font=("TkDefaultFont", 9, "bold"))
        self.create_text(
            x - 31, y + 14, text=f"{window}s", fill=TEXT, font=("TkDefaultFont", 6), anchor="w"
        )
        self.create_text(
            x - 12,
            y + 8,
            text=f" ≥ {ratio}",
            fill=TEXT,
            font=("TkDefaultFont", 9, "bold"),
            anchor="w",
        )


def action_color(index: int) -> str:
    return ACTION_COLORS[index % len(ACTION_COLORS)]


def normalize_key(key: str) -> str:
    return key.upper() if len(key) == 1 and key.isalpha() else key


def combine_input_probabilities(
    mixer: KeyboardProbabilityMixer,
    mappings: list[ActionMapping],
    lsl_values: dict[str, float],
    pressed: set[str],
    now: float,
) -> dict[str, float]:
    """Display the same S-curve keyboard/LSL blend consumed by the bridge."""
    return mixer.update(mappings, lsl_values, pressed, now)


class BridgeGUI:
    def __init__(self, config: BridgeConfig | None = None, *, lang: str = "ch") -> None:
        self.config = config or default_config()
        adopt_lsl_rate(self.config, discover_lsl_streams())
        if lang not in {"ch", "en"}:
            raise ValueError("lang must be 'ch' or 'en'")
        self.lang = "zh" if lang == "ch" else "en"
        self._protocol_load_error = ""
        try:
            (
                self.protocol_stream_name,
                self.protocol_stream_type,
                self.output_protocol_catalog,
            ) = load_output_protocol(self.config.output_protocol_path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self.protocol_stream_name = self.config.output_stream_name
            self.protocol_stream_type = self.config.output_stream_type
            self.output_protocol_catalog = {
                output.signal: (output.action, output.value) for output in self.config.outputs
            }
            self._protocol_load_error = str(exc)
        self.pressed_keys: set[str] = set()
        self.keyboard_panel_active = False
        self.input_mixer = KeyboardProbabilityMixer(
            float(self.config.smoother_config.get("keyboard_transition_s", 0.20))
        )
        self._inline_editor: tk.Widget | None = None
        self.bridge_stop_event: threading.Event | None = None
        self.bridge_thread: threading.Thread | None = None
        self.bridge_running = False
        self._last_probability_log_at = 0.0
        self.keyboard_focus_entry: tk.Entry | None = None
        self.connection_status = ("stopped", "")
        self.monitors = {
            "input": LSLValueMonitor(
                self._input_monitor_specs,
                lambda: [item.signal for item in self.config.mappings],
                event_callback=self._schedule_input_monitor_event,
            ),
            "output": LSLValueMonitor(
                self._output_monitor_specs,
                lambda: [item.signal for item in self.config.outputs],
                output=True,
            ),
        }
        self.root = tk.Tk()
        self.rate_vars = {
            "input": tk.DoubleVar(value=self.config.input_rate_hz),
            "output": tk.DoubleVar(value=self.config.output_rate_hz),
        }
        self.root.geometry("1120x780")
        self.root.minsize(880, 660)
        self.root.configure(background=BG)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        self._build_header()
        self._build_content()
        self._build_footer()
        self._bind_content_scroll(self.content_frame)
        self.root.bind_all("<KeyPress>", self._on_key_press, add="+")
        self.root.bind_all("<KeyRelease>", self._on_key_release, add="+")
        self.root.bind_all("<FocusOut>", lambda _event: self.pressed_keys.clear(), add="+")
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._refresh()
        if self._protocol_load_error:
            self._append_log(
                f"{I18N[self.lang]['protocol_load_failed']}: {self._protocol_load_error}"
            )

    def _label(self, parent: tk.Misc, text: str = "", **kwargs: Any) -> tk.Label:
        kwargs.setdefault("foreground", TEXT)
        return tk.Label(
            parent,
            text=text,
            background=parent.cget("background"),
            borderwidth=0,
            **kwargs,
        )

    def _build_header(self) -> None:
        header = tk.Frame(self.root, background=BG, padx=24, pady=18)
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.columnconfigure(0, weight=1)
        self.title_label = self._label(header, font=("TkDefaultFont", 20, "bold"), anchor="w")
        self.title_label.grid(row=0, column=0, sticky="w")
        brand = tk.Frame(header, background=BG)
        brand.grid(row=0, column=3, rowspan=2, sticky="e", padx=(10, 0))
        self.logo_label = horizontal_brand(brand, background=BG)
        self.logo_label.pack(anchor="e")
        self.version_label = self._label(brand, f"v{VERSION_STRING}", foreground=MUTED, anchor="e")
        self.version_label.pack(anchor="e", pady=(2, 0))
        self.subtitle_label = self._label(header, foreground=MUTED, anchor="w")
        self.subtitle_label.grid(row=1, column=0, columnspan=5, sticky="w", pady=(4, 0))
        self.status_label = self._label(
            header,
            foreground=MUTED,
            font=("TkDefaultFont", 11, "bold"),
            anchor="e",
        )
        self.status_label.grid(row=0, column=1, rowspan=2, sticky="e", padx=(16, 12))
        self.language_button = RoundedButton(
            header, text="EN", command=self._toggle_language, width=86
        )
        self.language_button.grid(row=0, column=2, rowspan=2, padx=(8, 0))

    def _build_content(self) -> None:
        self.content_viewport = tk.Canvas(
            self.root,
            background=BG,
            highlightthickness=0,
            borderwidth=0,
        )
        self.content_viewport.grid(row=1, column=0, sticky="nsew")
        self.content_scrollbar = RoundedScrollbar(self.root, command=self.content_viewport.yview)
        self.content_scrollbar.grid(row=1, column=1, sticky="ns", padx=(0, 6), pady=(0, 24))
        self.content_viewport.configure(yscrollcommand=self.content_scrollbar.set)
        content = tk.Frame(self.content_viewport, background=BG, padx=24)
        self.content_frame = content
        self.content_window = self.content_viewport.create_window(0, 0, anchor="nw", window=content)
        content.bind("<Configure>", self._update_content_scrollregion)
        self.content_viewport.bind("<Configure>", self._resize_content_width)
        self.content_viewport.bind("<MouseWheel>", self._scroll_content)
        content.columnconfigure((0, 1), weight=1, uniform="actions")
        content.rowconfigure(0, weight=0, minsize=370)
        content.rowconfigure(1, weight=0, minsize=320)
        content.rowconfigure(2, weight=0, minsize=132)
        self.action_panels, self.listboxes, self.config_listboxes = {}, {}, {}
        self.keyboard_hints: dict[str, tk.Label] = {}
        self.dot_listboxes, self.curves, self.curve_labels = {}, {}, {}
        self.enabled_labels: dict[str, tk.Label] = {}
        self.column_labels, self.action_buttons = {}, {}
        self.rate_labels: dict[str, tk.Label] = {}
        self.rate_entries: dict[str, tk.Entry] = {}
        for column, side in enumerate(("input", "output")):
            panel = RoundedPanel(content)
            panel.grid(row=0, column=column, sticky="nsew", padx=(0, 8) if column == 0 else (8, 0))
            panel.content.columnconfigure(0, weight=1)
            panel.content.rowconfigure(1, weight=1, minsize=118)
            self.action_panels[side] = panel
            panel.bind(
                "<Button-1>", lambda _event, s=side: self._activate_keyboard_panel(s), add="+"
            )
            panel.content.bind(
                "<Button-1>", lambda _event, s=side: self._activate_keyboard_panel(s), add="+"
            )
            heading = self._label(panel.content, font=("TkDefaultFont", 13, "bold"), anchor="w")
            heading.grid(row=0, column=0, sticky="ew", pady=(0, 12))
            if side == "output":
                self.protocol_button = FlatTextButton(
                    panel.content,
                    text="",
                    command=self._choose_output_protocol,
                )
                self.protocol_button.grid(row=0, column=1, sticky="e", pady=(0, 12))
                self.protocol_tooltip = ToolTip(
                    self.protocol_button,
                    lambda: str(resolve_output_protocol_path(self.config.output_protocol_path)),
                )
            list_frame = tk.Frame(panel.content, background=SURFACE_ALT)
            list_frame.grid(row=1, column=0, columnspan=2, sticky="nsew")
            list_frame.columnconfigure(1, weight=2, uniform="table")
            list_frame.columnconfigure(2, weight=5, uniform="table")
            list_frame.rowconfigure(1, weight=1)
            signal_heading = self._label(
                list_frame, foreground=MUTED, font=("TkDefaultFont", 9, "bold"), anchor="w"
            )
            config_heading = self._label(
                list_frame, foreground=MUTED, font=("TkDefaultFont", 9, "bold"), anchor="w"
            )
            enabled_heading = self._label(
                list_frame,
                foreground=MUTED,
                font=("TkDefaultFont", 9, "bold"),
                anchor="center",
            )
            enabled_heading.grid(row=0, column=0, sticky="ew", padx=(6, 0), pady=(8, 2))
            signal_heading.grid(row=0, column=1, sticky="ew", padx=(2, 6), pady=(8, 2))
            config_heading.grid(row=0, column=2, sticky="ew", padx=6, pady=(8, 2))
            self.enabled_labels[side] = enabled_heading
            self.column_labels[side] = (signal_heading, config_heading)

            def make_listbox(parent: tk.Misc = list_frame) -> tk.Listbox:
                return tk.Listbox(
                    parent,
                    background=SURFACE_ALT,
                    foreground=TEXT,
                    selectbackground="#d9ecef",
                    selectforeground=TEXT,
                    borderwidth=0,
                    highlightthickness=0,
                    activestyle="none",
                    font=("TkDefaultFont", 12),
                    exportselection=False,
                )

            listbox = make_listbox()
            config_listbox = make_listbox()
            dot_listbox = make_listbox()
            dot_listbox.configure(
                width=4,
                justify="center",
                takefocus=False,
                cursor="hand2",
                font=("TkDefaultFont", 13),
            )
            config_listbox.configure(foreground=MUTED)
            scrollbar = RoundedScrollbar(
                list_frame,
                command=lambda *args, s=side: self._scroll_table(s, *args),
            )
            listbox.configure(yscrollcommand=scrollbar.set)
            dot_listbox.bind("<Button-1>", lambda event, s=side: self._toggle_enabled_at(s, event))
            listbox.bind(
                "<Double-Button-1>",
                lambda event, s=side: self._request_name_edit(s, event),
            )
            config_listbox.bind("<Double-Button-1>", lambda _event, s=side: self._configure_item(s))
            for current in (dot_listbox, listbox, config_listbox):
                current.bind(
                    "<<ListboxSelect>>",
                    lambda _event, s=side: self._synchronize_selection(s),
                )
                current.bind("<MouseWheel>", lambda event, s=side: self._wheel_table(s, event))
            dot_listbox.grid(row=1, column=0, sticky="ns", padx=(8, 0), pady=(2, 10))
            listbox.grid(row=1, column=1, sticky="nsew", padx=(2, 4), pady=(2, 10))
            config_listbox.grid(row=1, column=2, sticky="nsew", padx=4, pady=(2, 10))
            scrollbar.grid(row=1, column=3, sticky="ns", padx=(2, 6), pady=(2, 8))
            self.listboxes[side] = listbox
            self.config_listboxes[side] = config_listbox
            self.dot_listboxes[side] = dot_listbox

            curve_label = self._label(
                panel.content, foreground=MUTED, font=("TkDefaultFont", 9, "bold"), anchor="w"
            )
            curve_label.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 5))
            curve = RealtimeCurve(panel.content)
            curve.grid(row=3, column=0, columnspan=2, sticky="ew")
            self.curve_labels[side], self.curves[side] = curve_label, curve
            row = tk.Frame(panel.content, background=SURFACE)
            row.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(14, 0))
            add = RoundedButton(row, text="", command=lambda s=side: self._add(s))
            configure = RoundedButton(
                row,
                text="",
                command=lambda s=side: self._configure_item(s),
                width=104,
            )
            delete = RoundedButton(
                row,
                text="",
                command=lambda s=side: self._delete(s),
                fill="#f3e2e4",
                hover="#ecd2d6",
                foreground="#a83f45",
            )
            add.pack(side="left", padx=(0, 10))
            configure.pack(side="left", padx=(0, 10))
            delete.pack(side="left")
            self.action_buttons[side] = (add, configure, delete)
            rate_entry = tk.Entry(
                row,
                textvariable=self.rate_vars[side],
                width=7,
                justify="center",
                relief="flat",
                background=SURFACE_ALT,
                foreground=TEXT,
                insertbackground=TEXT,
                highlightthickness=0,
            )
            rate_entry.pack(side="right")
            rate_label = self._label(row, foreground=MUTED)
            rate_label.pack(side="right", padx=(8, 6))
            self.rate_labels[side] = rate_label
            self.rate_entries[side] = rate_entry
            if side == "input":
                hint = self._label(panel.content, foreground=ACCENT, anchor="e")
                hint.grid(row=0, column=1, sticky="e", pady=(0, 12))
                self.keyboard_hints[side] = hint
                self.keyboard_focus_entry = tk.Entry(
                    panel.content,
                    width=1,
                    relief="flat",
                    borderwidth=0,
                    highlightthickness=0,
                    background=SURFACE,
                    foreground=SURFACE,
                    takefocus=False,
                )
                self.keyboard_focus_entry.place(x=1, y=1, width=1, height=1)
                self.keyboard_focus_entry.bind("<KeyPress>", self._on_key_press)
                self.keyboard_focus_entry.bind("<KeyRelease>", self._on_key_release)
        self.options_panel = RoundedPanel(content, padding=18)
        self.options_panel.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=16)
        options = self.options_panel.content
        options.columnconfigure((1, 3), weight=1)
        self.smoothing_label = self._label(options, font=("TkDefaultFont", 12, "bold"), anchor="w")
        self.smoothing_label.grid(row=0, column=0, sticky="w")
        self.smoother_display = tk.StringVar()
        self.smoother_menu = tk.OptionMenu(
            options,
            self.smoother_display,
            "",
        )
        self._style_menu(self.smoother_menu)
        self.smoother_menu.grid(row=0, column=1, sticky="ew", padx=(12, 24))
        self.strategy_label = self._label(options, font=("TkDefaultFont", 12, "bold"), anchor="w")
        self.strategy_label.grid(row=0, column=2, sticky="w")
        self.policy_display = tk.StringVar()
        self.policy_menu = tk.OptionMenu(
            options,
            self.policy_display,
            "",
        )
        self._style_menu(self.policy_menu)
        self.policy_menu.grid(row=0, column=3, sticky="ew", padx=(12, 0))

        self.parameter_frame = tk.Frame(options, background=SURFACE_ALT, padx=14, pady=12)
        self.parameter_frame.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(16, 0))
        self.parameter_frame.columnconfigure(1, weight=1)
        self.parameter_label = self._label(
            self.parameter_frame,
            font=("TkDefaultFont", 11, "bold"),
        )
        self.parameter_label.grid(row=0, column=0, sticky="nw", padx=(0, 14), pady=(3, 0))
        self.parameter_vars = {
            "keyboard_transition_s": tk.DoubleVar(
                value=float(self.config.smoother_config.get("keyboard_transition_s", 0.20))
            ),
            "fixed_alpha": tk.DoubleVar(
                value=float(self.config.smoother_config.get("fixed_alpha", self.config.alpha))
            ),
            "stale_after_s": tk.DoubleVar(value=self.config.stale_after_s),
            "tau_s": tk.DoubleVar(value=float(self.config.smoother_config.get("tau_s", 0.12))),
            "max_hold_s": tk.DoubleVar(
                value=float(self.config.smoother_config.get("max_hold_s", 0.06))
            ),
            "enter_threshold": tk.DoubleVar(value=self.config.enter_threshold),
            "exit_threshold": tk.DoubleVar(value=self.config.exit_threshold),
            "smoother_window_s": tk.DoubleVar(
                value=float(self.config.smoother_config.get("window_s", 0.20))
            ),
            "policy_window_s": tk.DoubleVar(
                value=float(self.config.policy_config.get("window_s", 0.10))
            ),
            "required_ratio": tk.DoubleVar(
                value=float(self.config.policy_config.get("required_ratio", 0.80))
            ),
            "switch_threshold": tk.DoubleVar(
                value=float(self.config.policy_config.get("switch_threshold", 0.67))
            ),
            "margin": tk.DoubleVar(value=float(self.config.policy_config.get("margin", 0.15))),
            "confirm_s": tk.DoubleVar(
                value=float(self.config.policy_config.get("confirm_s", 0.08))
            ),
            "min_dwell_s": tk.DoubleVar(
                value=float(self.config.policy_config.get("min_dwell_s", 0.10))
            ),
            "action_hold_s": tk.DoubleVar(
                value=float(self.config.policy_config.get("action_hold_s", 0.20))
            ),
            "safe_between_actions_s": tk.DoubleVar(
                value=float(self.config.policy_config.get("safe_between_actions_s", 0.10))
            ),
        }
        self.parameter_fields = tk.Frame(self.parameter_frame, background=SURFACE_ALT)
        self.parameter_fields.grid(row=0, column=1, sticky="ew")
        self.restore_button = RoundedButton(
            self.parameter_frame,
            text="",
            command=self._restore_defaults,
            width=118,
            height=36,
        )
        self.restore_button.grid(row=0, column=2, sticky="ne", padx=(14, 0))

        self.transition_panel = RoundedPanel(content, padding=14)
        self.transition_panel.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=16)
        self.transition_panel.content.columnconfigure(0, weight=1)
        self.transition_label = self._label(
            self.transition_panel.content, font=("TkDefaultFont", 11, "bold"), anchor="w"
        )
        self.transition_label.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.transition_editor = StateTransitionEditor(
            self.transition_panel.content,
            self.config,
            lambda: self.lang,
            self.parameter_vars,
        )
        self.transition_editor.grid(row=1, column=0, sticky="ew")

        self.log_panel = RoundedPanel(content)
        self.log_panel.grid(row=2, column=0, columnspan=2, sticky="nsew")
        self.log_panel.content.columnconfigure(0, weight=1)
        self.log_panel.content.rowconfigure(1, weight=1)
        self.log_label = self._label(
            self.log_panel.content, font=("TkDefaultFont", 12, "bold"), anchor="w"
        )
        self.log_label.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self.log_text = tk.Text(
            self.log_panel.content,
            height=3,
            background=SURFACE_ALT,
            foreground=TEXT,
            borderwidth=0,
            highlightthickness=0,
            padx=12,
            pady=10,
            state="disabled",
        )
        self.log_text.grid(row=1, column=0, sticky="nsew")
        self.log_scrollbar = RoundedScrollbar(self.log_panel.content, command=self.log_text.yview)
        self.log_scrollbar.grid(row=1, column=1, sticky="ns", padx=(6, 0))
        self.log_text.configure(yscrollcommand=self.log_scrollbar.set)
        self.log_text.bind("<MouseWheel>", self._scroll_log)

    def _build_footer(self) -> None:
        footer = tk.Frame(self.root, background=BG, padx=24, pady=12)
        footer.grid(row=2, column=0, columnspan=2, sticky="ew")
        footer.columnconfigure(0, weight=1)
        controls = tk.Frame(footer, background=BG)
        controls.grid(row=0, column=1, sticky="e")
        self.start_button = RoundedButton(
            controls,
            text="",
            command=self._start_or_stop,
            width=150,
            fill=ACCENT,
            hover="#126b79",
            foreground="#ffffff",
        )
        self.load_button = RoundedButton(controls, text="", command=self._load)
        self.save_button = RoundedButton(controls, text="", command=self._save)
        self.close_button = RoundedButton(controls, text="", command=self._close, width=92)
        self.start_button.pack(side="left", padx=(0, 10))
        self.load_button.pack(side="left", padx=(0, 10))
        self.save_button.pack(side="left", padx=(0, 10))
        self.close_button.pack(side="left")

    def _update_content_scrollregion(self, _event: tk.Event[Any]) -> None:
        try:
            first, last = self.content_viewport.yview()
        except tk.TclError:
            first, last = 0.0, 1.0
        self.content_viewport.configure(scrollregion=self.content_viewport.bbox("all"))
        # Recomputing the region during a child resize can otherwise reset the
        # canvas to the top while the user is scrolling through the page.
        if first > 0.0:
            self.content_viewport.yview_moveto(1.0 if last >= 0.999 else first)

    def _resize_content_width(self, event: tk.Event[Any]) -> None:
        self.content_viewport.itemconfigure(self.content_window, width=event.width)

    def _scroll_content(self, event: tk.Event[Any]) -> str:
        self.content_viewport.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _scroll_log(self, event: tk.Event[Any]) -> str:
        self.log_text.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _bind_content_scroll(self, widget: tk.Misc) -> None:
        if isinstance(widget, (tk.Listbox, tk.Text)):
            return
        widget.bind("<MouseWheel>", self._scroll_content, add="+")
        for child in widget.winfo_children():
            self._bind_content_scroll(child)

    @staticmethod
    def _style_menu(menu: tk.OptionMenu) -> None:
        menu.configure(
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            background=SURFACE_ALT,
            activebackground=BUTTON_HOVER,
            anchor="w",
            padx=10,
        )
        menu["menu"].configure(borderwidth=0)

    def _color_dot_button(
        self,
        parent: tk.Misc,
        variable: tk.StringVar,
        *,
        dialog: tk.Toplevel,
    ) -> FlatTextButton:
        button = FlatTextButton(
            parent,
            text="●",
            foreground=variable.get(),
            command=lambda: choose_color(),
        )
        button.configure(font=("TkDefaultFont", 19), width=2)

        def choose_color() -> None:
            chosen = colorchooser.askcolor(
                color=variable.get(), title=I18N[self.lang]["curve_color"], parent=dialog
            )[1]
            if chosen:
                variable.set(chosen)
                button.configure(foreground=chosen, activeforeground=chosen)

        button.command = choose_color
        return button

    def _refresh(self) -> None:
        text = I18N[self.lang]
        self.root.title(text["title"])
        self.title_label.configure(text=text["title"])
        self.subtitle_label.configure(text=text["subtitle"])
        self.language_button.configure_text(text["language"])
        self._show_status(*self.connection_status, log=False)
        for side in ("input", "output"):
            self.action_panels[side].content.grid_slaves(row=0, column=0)[0].configure(
                text=text[side]
            )
            self.action_buttons[side][0].configure_text(
                text["add_input"] if side == "input" else text["add"]
            )
            self.action_buttons[side][1].configure_text(text["configure"])
            self.action_buttons[side][2].configure_text(
                text["delete_input"] if side == "input" else text["delete"]
            )
            self.rate_labels[side].configure(text=text["frequency_hz"])
            self.listboxes[side].delete(0, tk.END)
            self.config_listboxes[side].delete(0, tk.END)
            self.dot_listboxes[side].delete(0, tk.END)
            self.column_labels[side][0].configure(
                text=text["signal_column"] if side == "input" else text["action_column"]
            )
            self.column_labels[side][1].configure(text=text["configuration_column"])
            self.enabled_labels[side].configure(text=text["enabled"])
            if side == "input":
                for index, item in enumerate(self.config.mappings):
                    if not item.color:
                        item.color = action_color(index)
                    stream_contract = (
                        f"{item.stream_property}={item.stream_name}"
                        if item.stream_property == "type" and item.stream_name == item.stream_type
                        else f"type={item.stream_type} · {item.stream_property}={item.stream_name}"
                    )
                    source = (
                        f"LSL · {stream_contract} · {item.input_field}={item.input_value}"
                        if item.input_mode == "lsl"
                        else f"{text['keyboard']} · {item.keyboard_key}"
                        if item.input_mode == "keyboard"
                        else text["disabled"]
                    )
                    self.listboxes[side].insert(tk.END, f"  {item.signal}")
                    self.config_listboxes[side].insert(tk.END, source)
                    self.dot_listboxes[side].insert(
                        tk.END, "○" if item.input_mode == "disabled" else "●"
                    )
                    self.dot_listboxes[side].itemconfigure(
                        index, foreground=item.color, selectforeground=item.color
                    )
                    self.listboxes[side].itemconfigure(
                        index, foreground=item.color, selectforeground=item.color
                    )
            else:
                for index, item in enumerate(self.config.outputs):
                    if not item.color:
                        item.color = action_color(index)
                    self.listboxes[side].insert(tk.END, f"  {item.signal}")
                    self.config_listboxes[side].insert(
                        tk.END,
                        f"{self.config.output_stream_type} · {item.action} · {item.value:g}",
                    )
                    self.dot_listboxes[side].insert(tk.END, "●" if item.enabled else "○")
                    self.dot_listboxes[side].itemconfigure(
                        index, foreground=item.color, selectforeground=item.color
                    )
                    self.listboxes[side].itemconfigure(
                        index, foreground=item.color, selectforeground=item.color
                    )
            configured = self.config.mappings if side == "input" else self.config.outputs
            self.curves[side].configure_series({item.signal: item.color for item in configured})
            self.curve_labels[side].configure(text=text[f"{side}_plot"])
        self.smoothing_label.configure(text=text["smoothing"])
        self.strategy_label.configure(text=text["strategy"])
        self.parameter_label.configure(text=text["parameters"])
        self.transition_label.configure(text=text["transition_graph"])
        self._set_transition_visibility()
        self.restore_button.configure_text(text["restore"])
        self.log_label.configure(text=text["logging"])
        self._refresh_start_button()
        self.load_button.configure_text(text["load"])
        self.save_button.configure_text(text["save"])
        self.close_button.configure_text(text["close"])
        self.protocol_button.configure(
            text=f"{text['output_protocol']}: {Path(self.config.output_protocol_path).name}"
        )
        self._refresh_menus()
        self._rebuild_parameter_fields()
        self._refresh_keyboard_hint()
        self._refresh_action_button_states()

    def _toggle_language(self) -> None:
        self.lang = "en" if self.lang == "zh" else "zh"
        self._refresh()

    def _input_monitor_specs(self) -> dict[StreamSpec, list[ActionMapping]]:
        return {
            StreamSpec(*source): mappings
            for source, mappings in lsl_source_groups(self.config.mappings).items()
        }

    def _output_monitor_specs(self) -> dict[StreamSpec, None]:
        return {
            StreamSpec(
                "name",
                self.config.output_stream_name,
                self.config.output_stream_type,
            ): None
        }

    def _update_curves(self) -> None:
        lsl_values = self.monitors["input"].snapshot(stale_after_s=self.config.stale_after_s)
        pressed = set(self.pressed_keys) if self.keyboard_panel_active else set()
        now = time.monotonic()
        try:
            transition_s = self.parameter_vars["keyboard_transition_s"].get()
            if transition_s > 0:
                self.input_mixer.transition_s = transition_s
        except tk.TclError:
            pass
        final_values = combine_input_probabilities(
            self.input_mixer,
            self.config.mappings,
            lsl_values,
            pressed,
            now,
        )
        self.curves["input"].append(final_values)
        if now - self._last_probability_log_at >= 0.5:
            self._last_probability_log_at = now

            def format_values(values: dict[str, float]) -> str:
                return ", ".join(
                    f"{item.signal}={values.get(item.signal, 0.0):.3f}"
                    for item in self.config.mappings
                )

            self._append_log(
                I18N[self.lang]["probability_values"].format(
                    lsl=format_values(lsl_values),
                    final=format_values(final_values),
                )
            )
        self.curves["output"].append(
            self.monitors["output"].snapshot(
                stale_after_s=max(0.25, 3.0 / self.config.output_rate_hz)
            )
        )
        self.root.after(50, self._update_curves)

    def _schedule_input_monitor_event(self, state: str, detail: str) -> None:
        self.root.after(0, self._show_input_monitor_event, state, detail)

    def _show_input_monitor_event(self, state: str, detail: str) -> None:
        labels = {
            "zh": {
                "connected": "LSL 输入已连接",
                "waiting": "等待 LSL 输入",
                "error": "LSL 输入解码失败",
            },
            "en": {
                "connected": "LSL input connected",
                "waiting": "Waiting for LSL input",
                "error": "LSL input decode failed",
            },
        }
        self._append_log(f"{labels[self.lang][state]}: {detail}")

    def _close(self) -> None:
        if self.bridge_stop_event is not None:
            self.bridge_stop_event.set()
        for monitor in self.monitors.values():
            monitor.close()
        self.root.destroy()

    def _scroll_table(self, side: str, *args: Any) -> None:
        for widget in (
            self.dot_listboxes[side],
            self.listboxes[side],
            self.config_listboxes[side],
        ):
            widget.yview(*args)

    def _wheel_table(self, side: str, event: tk.Event[Any]) -> str:
        direction = -1 if event.delta > 0 else 1
        self._scroll_table(side, "scroll", direction, "units")
        return "break"

    def _synchronize_selection(self, side: str) -> None:
        dots = self.dot_listboxes[side]
        primary, configuration = self.listboxes[side], self.config_listboxes[side]
        focused = self._focus_path()
        source = (
            configuration
            if focused == str(configuration)
            else dots
            if focused == str(dots)
            else primary
        )
        selection = source.curselection()
        if not selection:
            self._refresh_action_button_states(side)
            return
        for widget in (dots, primary, configuration):
            if widget is not source:
                widget.selection_clear(0, tk.END)
                widget.selection_set(selection[0])
                widget.see(selection[0])
        self._refresh_action_button_states(side)

    def _refresh_action_button_states(self, side: str | None = None) -> None:
        sides = (side,) if side is not None else ("input", "output")
        for current in sides:
            selected = self._selected_index(current) is not None
            self.action_buttons[current][1].set_enabled(selected)
            self.action_buttons[current][2].set_enabled(selected)

    def _selected_index(self, side: str) -> int | None:
        for widget in (
            self.dot_listboxes[side],
            self.listboxes[side],
            self.config_listboxes[side],
        ):
            selection = widget.curselection()
            if selection:
                return int(selection[0])
        return None

    def _select_smoother(self, label: str) -> None:
        self.config.smoother_type = next(
            key for key, value in SMOOTHERS.items() if value[self.lang] == label
        )
        self._rebuild_parameter_fields()

    def _select_policy(self, label: str) -> None:
        self.config.policy_type = next(
            key for key, value in POLICIES.items() if value[self.lang] == label
        )
        self._rebuild_parameter_fields()
        self._set_transition_visibility()

    def _set_transition_visibility(self) -> None:
        if self.config.policy_type == "classification_state_machine":
            self.options_panel.grid_configure(columnspan=1, padx=(0, 8))
            self.transition_panel.grid_configure(row=1, column=1, padx=(8, 0), pady=16)
            self.transition_panel.grid()
            self.transition_editor.redraw()
        else:
            self.transition_panel.grid_remove()
            self.options_panel.grid_configure(columnspan=2, padx=(0, 0))

    def _refresh_menus(self) -> None:
        for widget, variable, choices, selected, callback in (
            (
                self.smoother_menu,
                self.smoother_display,
                SMOOTHERS,
                self.config.smoother_type,
                self._select_smoother,
            ),
            (
                self.policy_menu,
                self.policy_display,
                POLICIES,
                self.config.policy_type,
                self._select_policy,
            ),
        ):
            menu = widget["menu"]
            menu.delete(0, "end")
            for labels in choices.values():
                label = labels[self.lang]
                menu.add_command(label=label, command=tk._setit(variable, label, callback))
            variable.set(choices[selected][self.lang])

    def _rebuild_parameter_fields(self) -> None:
        for widget in self.parameter_fields.winfo_children():
            widget.destroy()
        columns = 3 if self.config.policy_type == "classification_state_machine" else 5
        for column in range(columns):
            self.parameter_fields.columnconfigure(column, weight=0, uniform="parameters")
        names = ["keyboard_transition_s", *SMOOTHER_PARAMETERS[self.config.smoother_type]]
        names.extend(
            name for name in POLICY_PARAMETERS[self.config.policy_type] if name not in names
        )
        for index, name in enumerate(names):
            block = tk.Frame(self.parameter_fields, background=SURFACE_ALT)
            block.grid(
                row=index // columns,
                column=index % columns,
                padx=3,
                pady=(0, 6),
                sticky="w",
            )
            label = I18N[self.lang].get(
                name, name.removeprefix("smoother_").removeprefix("policy_")
            )
            self._label(block, text=label, foreground=MUTED, font=("TkDefaultFont", 9)).pack()
            if name == "fixed_alpha":
                self.scale = RoundedScale(block, self.parameter_vars[name])
                self.scale.configure(width=96)
                self.scale.pack(pady=(3, 0))
                continue
            tk.Entry(
                block,
                textvariable=self.parameter_vars[name],
                width=9,
                justify="center",
                relief="flat",
                background=SURFACE,
                foreground=TEXT,
                insertbackground=TEXT,
                highlightthickness=0,
            ).pack(pady=(3, 0))

    def _restore_defaults(self) -> None:
        defaults = default_config()
        values = {
            "keyboard_transition_s": defaults.smoother_config["keyboard_transition_s"],
            "fixed_alpha": defaults.smoother_config["fixed_alpha"],
            "stale_after_s": defaults.stale_after_s,
            "tau_s": defaults.smoother_config["tau_s"],
            "max_hold_s": defaults.smoother_config["max_hold_s"],
            "enter_threshold": defaults.enter_threshold,
            "exit_threshold": defaults.exit_threshold,
            "smoother_window_s": defaults.smoother_config["window_s"],
            "policy_window_s": defaults.policy_config["window_s"],
            "required_ratio": defaults.policy_config["required_ratio"],
            "switch_threshold": defaults.policy_config["switch_threshold"],
            "margin": defaults.policy_config["margin"],
            "confirm_s": defaults.policy_config["confirm_s"],
            "min_dwell_s": defaults.policy_config["min_dwell_s"],
            "action_hold_s": defaults.policy_config["action_hold_s"],
            "safe_between_actions_s": defaults.policy_config["safe_between_actions_s"],
        }
        for name, value in values.items():
            self.parameter_vars[name].set(value)
        self.rate_vars["input"].set(defaults.input_rate_hz)
        self.rate_vars["output"].set(defaults.output_rate_hz)

    def _sync_parameter_vars(self) -> None:
        defaults = default_config()
        values = {
            "keyboard_transition_s": self.config.smoother_config.get(
                "keyboard_transition_s", defaults.smoother_config["keyboard_transition_s"]
            ),
            "fixed_alpha": self.config.smoother_config.get("fixed_alpha", self.config.alpha),
            "stale_after_s": self.config.stale_after_s,
            "tau_s": self.config.smoother_config.get("tau_s", defaults.smoother_config["tau_s"]),
            "max_hold_s": self.config.smoother_config.get(
                "max_hold_s", defaults.smoother_config["max_hold_s"]
            ),
            "enter_threshold": self.config.enter_threshold,
            "exit_threshold": self.config.exit_threshold,
            "smoother_window_s": self.config.smoother_config.get(
                "window_s", defaults.smoother_config["window_s"]
            ),
            "policy_window_s": self.config.policy_config.get(
                "window_s", defaults.policy_config["window_s"]
            ),
            "required_ratio": self.config.policy_config.get(
                "required_ratio", defaults.policy_config["required_ratio"]
            ),
            "switch_threshold": self.config.policy_config.get(
                "switch_threshold", defaults.policy_config["switch_threshold"]
            ),
            "margin": self.config.policy_config.get("margin", defaults.policy_config["margin"]),
            "confirm_s": self.config.policy_config.get(
                "confirm_s", defaults.policy_config["confirm_s"]
            ),
            "min_dwell_s": self.config.policy_config.get(
                "min_dwell_s", defaults.policy_config["min_dwell_s"]
            ),
            "action_hold_s": self.config.policy_config.get(
                "action_hold_s", defaults.policy_config["action_hold_s"]
            ),
            "safe_between_actions_s": self.config.policy_config.get(
                "safe_between_actions_s", defaults.policy_config["safe_between_actions_s"]
            ),
        }
        for name, value in values.items():
            self.parameter_vars[name].set(value)
        self.rate_vars["input"].set(self.config.input_rate_hz)
        self.rate_vars["output"].set(self.config.output_rate_hz)

    def _activate_keyboard_panel(self, side: str) -> None:
        """A blank-panel click arms global key capture for keyboard sources."""
        self.keyboard_panel_active = side == "input"
        if not self.keyboard_panel_active:
            self.pressed_keys.clear()
        for current_side, panel in self.action_panels.items():
            panel.set_active(self.keyboard_panel_active and current_side == "input")
        self._refresh_keyboard_hint()
        if self.keyboard_panel_active:
            if self.keyboard_focus_entry is not None:
                self.keyboard_focus_entry.focus_force()
            else:
                self.root.focus_force()

    def _on_key_press(self, event: tk.Event[Any]) -> None:
        if not self.keyboard_panel_active or self._inline_editor is not None:
            return
        self.pressed_keys.add(normalize_key(event.keysym))

    def _on_key_release(self, event: tk.Event[Any]) -> None:
        self.pressed_keys.discard(normalize_key(event.keysym))

    def _log_keyboard_signals(self) -> None:
        if self.keyboard_panel_active:
            for key in sorted(self.pressed_keys):
                mapping = next(
                    (
                        item
                        for item in self.config.mappings
                        if item.input_mode == "keyboard"
                        and item.keyboard_key
                        and item.keyboard_key.casefold() == key.casefold()
                    ),
                    None,
                )
                signal = mapping.signal if mapping is not None else "(unmapped)"
                self._append_log(
                    I18N[self.lang]["keyboard_received"].format(signal=signal, key=key)
                )
        try:
            period_ms = 1000.0 / self.rate_vars["input"].get()
        except (tk.TclError, ZeroDivisionError):
            period_ms = 1000.0 / self.config.input_rate_hz
        self.root.after(max(1, round(max(period_ms, 1.0))), self._log_keyboard_signals)

    def _refresh_keyboard_hint(self) -> None:
        hint = self.keyboard_hints.get("input")
        if hint is not None:
            hint.configure(
                text=I18N[self.lang]["keyboard_hint"] if self.keyboard_panel_active else ""
            )

    def _request_name_edit(self, side: str, event: tk.Event[Any]) -> str:
        if side == "output":
            return self._request_output_action_edit(event)
        return self._request_inline_edit(side, event)

    def _request_inline_edit(self, side: str, event: tk.Event[Any]) -> str:
        listbox = self.listboxes[side]
        index = listbox.nearest(event.y)
        if index < 0:
            return "break"
        listbox.selection_clear(0, tk.END)
        listbox.selection_set(index)
        self._synchronize_selection(side)
        self.root.after_idle(lambda s=side, i=index: self._begin_inline_edit_at(s, i))
        return "break"

    def _begin_inline_edit_at(self, side: str, index: int) -> None:
        if side == "output":
            self._begin_output_action_select_at(index)
            return
        listbox = self.listboxes[side]
        bbox = listbox.bbox(index)
        if bbox is None:
            return
        if self._inline_editor is not None:
            self._commit_inline_edit(self._inline_editor)
        items = self.config.mappings if side == "input" else self.config.outputs
        if not 0 <= index < len(items):
            return
        current = items[index].signal
        editor = tk.Entry(
            listbox.master,
            font=("TkDefaultFont", 12),
            background=SURFACE,
            foreground=TEXT,
            insertbackground=TEXT,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
        )
        editor.insert(0, current)
        editor.select_range(0, tk.END)
        self._place_list_editor(editor, listbox, bbox)
        self._inline_editor = editor
        editor._sm_side = side  # type: ignore[attr-defined]
        editor._sm_index = index  # type: ignore[attr-defined]
        editor.bind("<Return>", lambda _event, e=editor: self._commit_inline_edit(e))
        editor.bind("<Escape>", lambda _event, e=editor: self._cancel_inline_edit(e))
        editor.bind(
            "<FocusOut>",
            lambda _event, e=editor: self.root.after(80, self._commit_if_focus_left, e),
        )
        # Create after double-click dispatch and focus once after placement so
        # Aqua/Tk gives the first key to the Chinese IME composition session.
        self.root.after_idle(editor.focus_set)

    @staticmethod
    def _place_list_editor(
        editor: tk.Widget,
        listbox: tk.Listbox,
        bbox: tuple[int, int, int, int],
    ) -> None:
        editor.update_idletasks()
        height = max(editor.winfo_reqheight(), bbox[3] + 6)
        x = listbox.winfo_x() + bbox[0] + 2
        y = listbox.winfo_y() + bbox[1] - max(0, (height - bbox[3]) // 2)
        editor.place(
            x=x,
            y=y,
            width=max(1, listbox.winfo_width() - 4),
            height=height,
        )
        editor.lift()

    def _request_output_action_edit(self, event: tk.Event[Any]) -> str:
        listbox = self.listboxes["output"]
        index = listbox.nearest(event.y)
        bbox = listbox.bbox(index)
        if bbox is None or not bbox[1] <= event.y < bbox[1] + bbox[3]:
            return "break"
        listbox.selection_clear(0, tk.END)
        listbox.selection_set(index)
        self._synchronize_selection("output")
        self.root.after_idle(lambda i=index: self._begin_output_action_select_at(i))
        return "break"

    def _begin_output_action_select_at(self, index: int) -> None:
        listbox = self.listboxes["output"]
        bbox = listbox.bbox(index)
        if bbox is None or not 0 <= index < len(self.config.outputs):
            return
        if self._inline_editor is not None:
            self._commit_inline_edit(self._inline_editor)
        item = self.config.outputs[index]
        values = tuple(mapping.signal for mapping in self.config.mappings)
        if not values:
            return
        parent = listbox.master
        editor = ttk.Combobox(
            parent,
            values=values,
            state="readonly",
            font=("TkDefaultFont", 12),
        )
        editor.set(item.signal if item.signal in values else values[0])
        self._place_list_editor(editor, listbox, bbox)
        self._inline_editor = editor
        editor._sm_side = "output"  # type: ignore[attr-defined]
        editor._sm_index = index  # type: ignore[attr-defined]
        editor._sm_output_selector = True  # type: ignore[attr-defined]
        editor.bind("<<ComboboxSelected>>", lambda _event, e=editor: self._commit_inline_edit(e))
        editor.bind("<Return>", lambda _event, e=editor: self._commit_inline_edit(e))
        editor.bind("<Escape>", lambda _event, e=editor: self._cancel_inline_edit(e))
        editor.bind(
            "<FocusOut>",
            lambda _event, e=editor: self.root.after(80, self._commit_if_focus_left, e),
        )
        self.root.after_idle(editor.focus_set)

    def _commit_if_focus_left(self, editor: tk.Widget) -> None:
        if self._inline_editor is not editor:
            return
        editor_path = str(editor)
        focused = self._focus_path()
        if focused == editor_path or focused.startswith(f"{editor_path}."):
            return
        self._commit_inline_edit(editor)

    def _focus_path(self) -> str:
        try:
            return str(self.root.tk.call("focus"))
        except tk.TclError:
            return ""

    def _commit_inline_edit(self, editor: tk.Widget | None = None) -> str:
        editor = editor or self._inline_editor
        if editor is None or self._inline_editor is not editor:
            return "break"
        side = getattr(editor, "_sm_side", "input")
        index = int(getattr(editor, "_sm_index", -1))
        value = editor.get().strip()
        editor.destroy()
        self._inline_editor = None
        items = self.config.mappings if side == "input" else self.config.outputs
        if (
            value
            and 0 <= index < len(items)
            and not any(item.signal == value for item in items if item is not items[index])
        ):
            items[index].signal = value
            if side == "input":
                items[index].name = value
                if not items[index].input_value:
                    items[index].input_value = value
            elif getattr(editor, "_sm_output_selector", False):
                items[index].active = [value]
                if value in self.output_protocol_catalog:
                    action, output_value = self.output_protocol_catalog[value]
                    items[index].action = action
                    items[index].value = output_value
        self._refresh()
        return "break"

    def _cancel_inline_edit(self, editor: tk.Widget | None = None) -> str:
        editor = editor or self._inline_editor
        if editor is not None and self._inline_editor is editor:
            editor.destroy()
            self._inline_editor = None
            self._refresh()
        return "break"

    def _toggle_input_enabled(self, side: str) -> None:
        index = self._selected_index(side)
        if index is None:
            return
        self._toggle_enabled(side, index)

    def _toggle_enabled_at(self, side: str, event: tk.Event[Any]) -> str:
        checkbox_list = self.dot_listboxes[side]
        index = checkbox_list.nearest(event.y)
        items = self.config.mappings if side == "input" else self.config.outputs
        bbox = checkbox_list.bbox(index)
        if (
            not 0 <= index < len(items)
            or bbox is None
            or not bbox[1] <= event.y < bbox[1] + bbox[3]
        ):
            return "break"
        for listbox in (
            checkbox_list,
            self.listboxes[side],
            self.config_listboxes[side],
        ):
            listbox.selection_clear(0, tk.END)
            listbox.selection_set(index)
        self._toggle_enabled(side, index)
        return "break"

    def _toggle_enabled(self, side: str, index: int) -> None:
        if side == "input":
            item = self.config.mappings[index]
            if item.input_mode == "disabled":
                item.input_mode = item.input_mode_before_disabled
            else:
                item.input_mode_before_disabled = item.input_mode
                item.input_mode = "disabled"
        else:
            item = self.config.outputs[index]
            item.enabled = not item.enabled
        self._refresh()

    def _add(self, side: str) -> None:
        if side == "input":
            index = len(self.config.mappings) + 1
            signal = f"new_signal_{index}"
            while any(item.signal == signal for item in self.config.mappings):
                index += 1
                signal = f"new_signal_{index}"
            self.config.mappings.append(
                ActionMapping(
                    signal,
                    "left",
                    signal,
                    input_value=signal,
                    color=action_color(len(self.config.mappings)),
                )
            )
            self._refresh()
            self.listboxes[side].selection_set(tk.END)
            self._synchronize_selection(side)
            self.root.after_idle(
                lambda: self._begin_inline_edit_for_index(side, len(self.config.mappings) - 1)
            )
            return
        available = [
            mapping.signal
            for mapping in self.config.mappings
            if not any(item.signal == mapping.signal for item in self.config.outputs)
        ]
        if not available:
            return
        signal = available[0]
        default_action = next(iter(self.output_protocol_catalog.values()))
        action, value = self.output_protocol_catalog.get(signal, default_action)
        self.config.outputs.append(
            OutputSignal(
                signal,
                action,
                value,
                [signal],
                color=action_color(len(self.config.outputs)),
            )
        )
        self._refresh()
        self.listboxes[side].selection_set(tk.END)
        self._synchronize_selection(side)
        self.root.after_idle(
            lambda: self._begin_inline_edit_for_index(side, len(self.config.outputs) - 1)
        )

    def _begin_inline_edit_for_index(self, side: str, index: int) -> None:
        listbox = self.listboxes[side]
        listbox.selection_clear(0, tk.END)
        listbox.selection_set(index)
        listbox.see(index)
        self.root.after_idle(lambda s=side, i=index: self._begin_inline_edit_at(s, i))

    def _configure_item(self, side: str) -> None:
        selection = self._selected_index(side)
        if selection is None:
            return
        if side == "input":
            self._activate_keyboard_panel("output")
            self._configure_input(selection)
            return
        self._configure_output(selection)

    def _choose_output_protocol(self) -> None:
        current = resolve_output_protocol_path(self.config.output_protocol_path)
        path = filedialog.askopenfilename(
            parent=self.root,
            initialdir=str(current.parent if current.parent.exists() else PROJECT_ROOT),
            filetypes=[("JSON", "*.json")],
        )
        if not path:
            return
        try:
            stream_name, stream_type, catalog = load_output_protocol(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            messagebox.showerror(
                "sm_bridge",
                f"{I18N[self.lang]['protocol_load_failed']}: {exc}",
                parent=self.root,
            )
            return
        self.config.output_protocol_path = path
        self.protocol_stream_name = stream_name
        self.protocol_stream_type = stream_type
        self.output_protocol_catalog = catalog
        for output in self.config.outputs:
            definition = catalog.get(output.signal)
            if definition is not None:
                output.action, output.value = definition
        self._refresh()

    def _configure_input(self, selection: int) -> None:
        item = self.config.mappings[selection]
        text = I18N[self.lang]
        dialog = tk.Toplevel(self.root)
        dialog.title(text["input_mode"])
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.configure(background=BG)
        dialog.resizable(False, False)
        body = tk.Frame(dialog, background=BG, padx=18, pady=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, minsize=238)
        source_mode = (
            item.input_mode_before_disabled if item.input_mode == "disabled" else item.input_mode
        )
        mode_var = tk.StringVar(value=source_mode)

        tab_row = tk.Frame(body, background=BG)
        tab_row.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        tab_row.columnconfigure(0, weight=1)
        tab_group = tk.Frame(tab_row, background=BG)
        tab_group.grid(row=0, column=0)
        lsl_tab = IconTabButton(
            tab_group,
            icon="lsl",
            command=lambda: select_tab("lsl"),
            tooltip=text["lsl"],
        )
        keyboard_tab = IconTabButton(
            tab_group,
            icon="keyboard",
            command=lambda: select_tab("keyboard"),
            tooltip=text["keyboard"],
        )
        lsl_tab.grid(row=0, column=0, padx=(0, 5))
        keyboard_tab.grid(row=0, column=1, padx=(5, 0))

        content_panel = RoundedPanel(body, radius=18, padding=16)
        content_panel.configure(width=570, height=238)
        content_panel.grid(row=1, column=0, sticky="nsew")
        content = content_panel.content
        content.columnconfigure(0, weight=1, minsize=538)
        content.rowconfigure(0, weight=1, minsize=206)
        lsl_frame = tk.Frame(content, background=SURFACE)
        keyboard_frame = tk.Frame(content, background=SURFACE)
        for frame in (lsl_frame, keyboard_frame):
            frame.columnconfigure(1, weight=1)
            frame.grid(row=0, column=0, sticky="nsew")

        stream_var = tk.StringVar()
        property_var = tk.StringVar(value=item.stream_property or "name")
        streams = discover_lsl_streams()
        stream_by_label = {
            f"{stream['name']} | {stream['type']} | {stream['source_id'] or '-'}": stream
            for stream in streams
        }
        labels = list(stream_by_label) or [text["stream_empty"]]
        current_label = next(
            (
                label
                for label, stream in stream_by_label.items()
                if stream.get(item.stream_property, stream["name"]) == item.stream_name
                and stream["type"] == item.stream_type
            ),
            labels[0],
        )
        stream_var.set(current_label)
        self._label(lsl_frame, text=text["stream_select"]).grid(row=0, column=0, sticky="w", pady=5)
        stream_menu = tk.OptionMenu(lsl_frame, stream_var, *labels)
        self._style_menu(stream_menu)
        stream_menu.grid(row=0, column=1, sticky="ew", padx=(12, 0), pady=5)

        def stream_tooltip_text() -> str:
            stream = stream_by_label.get(stream_var.get())
            if stream is None:
                return stream_var.get()
            return "\n".join(
                (
                    f"name: {stream['name']}",
                    f"type: {stream['type']}",
                    f"source_id: {stream['source_id'] or '-'}",
                    f"channels: {stream['channels']}",
                    f"nominal_srate: {stream['nominal_srate']} Hz",
                )
            )

        stream_menu.tooltip = ToolTip(stream_menu, stream_tooltip_text)  # type: ignore[attr-defined]
        self._label(lsl_frame, text=text["stream_resolve_by"]).grid(
            row=1, column=0, sticky="w", pady=5
        )
        property_menu = tk.OptionMenu(lsl_frame, property_var, "name", "type", "source_id")
        self._style_menu(property_menu)
        property_menu.grid(row=1, column=1, sticky="ew", padx=(12, 0), pady=5)
        refresh = FlatTextButton(
            lsl_frame,
            text=text["stream_refresh"],
            foreground=ACCENT,
            command=lambda: self._refresh_stream_menu(stream_var, stream_menu, stream_by_label),
        )
        refresh.grid(row=2, column=1, sticky="e", pady=(0, 8))
        field_var = tk.StringVar(value=item.input_field or "class")
        value_var = tk.StringVar(value=item.input_value)
        self._label(lsl_frame, text=text["stream_field"]).grid(row=3, column=0, sticky="w", pady=5)
        field_entry = tk.Entry(
            lsl_frame,
            textvariable=field_var,
            relief="flat",
            foreground=TEXT,
            insertbackground=TEXT,
        )
        field_entry.grid(row=3, column=1, sticky="ew", padx=(12, 0), pady=5)
        self._label(lsl_frame, text=text["stream_value"]).grid(row=4, column=0, sticky="w", pady=5)
        value_entry = tk.Entry(
            lsl_frame,
            textvariable=value_var,
            relief="flat",
            foreground=TEXT,
            insertbackground=TEXT,
        )
        value_entry.grid(row=4, column=1, sticky="ew", padx=(12, 0), pady=5)

        key_var = tk.StringVar(value=item.keyboard_key)
        self._label(keyboard_frame, text=text["keyboard_capture"]).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(8, 10)
        )
        key_entry = tk.Entry(
            keyboard_frame,
            textvariable=key_var,
            relief="flat",
            justify="center",
            font=("TkDefaultFont", 16, "bold"),
            foreground=TEXT,
            insertbackground=TEXT,
        )
        key_entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 16), ipady=10)

        def capture_key(event: tk.Event[Any]) -> str:
            key = event.keysym
            if len(key) == 1 and key.isalpha():
                key = key.upper()
            key_var.set(key)
            return "break"

        key_entry.bind("<KeyPress>", capture_key)

        def select_tab(mode: str) -> None:
            mode_var.set(mode)
            selected = lsl_frame if mode == "lsl" else keyboard_frame
            selected.tkraise()
            for button, active in ((lsl_tab, mode == "lsl"), (keyboard_tab, mode == "keyboard")):
                button.set_active(active)
            if mode == "keyboard":
                self.root.after_idle(
                    lambda: key_entry.focus_set() if key_entry.winfo_exists() else None
                )

        select_tab(source_mode)

        color_var = tk.StringVar(value=item.color)
        color_row = tk.Frame(body, background=BG)
        color_row.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        self._label(color_row, text=text["curve_color"]).pack(side="left")
        color_button = self._color_dot_button(color_row, color_var, dialog=dialog)
        color_button.pack(side="right")

        buttons = tk.Frame(body, background=BG)
        buttons.grid(row=3, column=0, sticky="e", pady=(14, 0))
        FlatTextButton(buttons, text=text["cancel"], command=dialog.destroy).pack(
            side="left", padx=4
        )

        def apply() -> None:
            mode = mode_var.get()
            item.input_mode_before_disabled = mode
            if item.input_mode != "disabled":
                item.input_mode = mode
            if mode == "keyboard":
                item.keyboard_key = key_var.get().strip()
            else:
                selected = stream_by_label.get(stream_var.get())
                if selected:
                    item.stream_name = selected.get(property_var.get(), selected["name"])
                    item.stream_type = selected["type"]
                    item.stream_property = property_var.get()
                    nominal_srate = float(selected.get("nominal_srate", "0"))
                    if nominal_srate > 0:
                        self.rate_vars["input"].set(nominal_srate)
                        self.rate_vars["output"].set(nominal_srate)
                        self.config.input_rate_hz = nominal_srate
                        self.config.output_rate_hz = nominal_srate
                item.input_field = field_var.get().strip() or "class"
                item.input_value = value_var.get().strip()
            item.color = color_var.get()
            dialog.destroy()
            self._refresh()

        FlatTextButton(buttons, text=text["apply"], command=apply).pack(side="left", padx=4)
        dialog.wait_window()

    def _configure_output(self, selection: int) -> None:
        item = self.config.outputs[selection]
        text = I18N[self.lang]
        dialog = tk.Toplevel(self.root)
        dialog.title(text["configuration_column"])
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.configure(background=BG)
        dialog.resizable(False, False)
        body = tk.Frame(dialog, background=BG, padx=18, pady=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)

        action_var = tk.StringVar(value=item.action)
        action_choices = sorted(
            {action for action, _value in self.output_protocol_catalog.values()}
        )
        if item.action not in action_choices:
            action_var.set(action_choices[0])
        self._label(body, text=text["output_action"]).grid(row=0, column=0, sticky="w", pady=6)
        action_menu = tk.OptionMenu(body, action_var, *action_choices)
        self._style_menu(action_menu)
        action_menu.grid(row=0, column=1, sticky="ew", padx=(12, 0), pady=6)

        value_var = tk.StringVar(value=f"{item.value:g}")
        self._label(body, text=text["output_value"]).grid(row=1, column=0, sticky="w", pady=6)
        value_entry = tk.Entry(
            body,
            textvariable=value_var,
            relief="flat",
            foreground=TEXT,
            insertbackground=TEXT,
        )
        value_entry.grid(row=1, column=1, sticky="ew", padx=(12, 0), pady=6)

        color_var = tk.StringVar(value=item.color)
        self._label(body, text=text["curve_color"]).grid(row=2, column=0, sticky="w", pady=6)
        color_button = self._color_dot_button(body, color_var, dialog=dialog)
        color_button.grid(row=2, column=1, sticky="e", pady=6)

        buttons = tk.Frame(body, background=BG)
        buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(14, 0))
        FlatTextButton(buttons, text=text["cancel"], command=dialog.destroy).pack(
            side="left", padx=4
        )

        def apply() -> None:
            try:
                value = float(value_var.get())
            except ValueError:
                messagebox.showerror("sm_bridge", text["output_value"], parent=dialog)
                value_entry.focus_set()
                return
            item.action = action_var.get()
            item.value = value
            item.color = color_var.get()
            dialog.destroy()
            self._refresh()

        FlatTextButton(buttons, text=text["apply"], command=apply).pack(side="left", padx=4)
        dialog.wait_window()

    def _refresh_stream_menu(
        self,
        variable: tk.StringVar,
        menu: tk.OptionMenu,
        stream_by_label: dict[str, dict[str, str]],
    ) -> None:
        streams = discover_lsl_streams()
        stream_by_label.clear()
        stream_by_label.update(
            {
                f"{stream['name']} | {stream['type']} | {stream['source_id'] or '-'}": stream
                for stream in streams
            }
        )
        labels = list(stream_by_label)
        labels = labels or [I18N[self.lang]["stream_empty"]]
        menu["menu"].delete(0, tk.END)
        for label in labels:
            menu["menu"].add_command(label=label, command=lambda value=label: variable.set(value))
        variable.set(labels[0])

    def _delete(self, side: str) -> None:
        selection = self._selected_index(side)
        if selection is not None:
            items = self.config.mappings if side == "input" else self.config.outputs
            items.pop(selection)
            self._refresh()

    def _apply_parameters(self) -> None:
        input_rate_hz = self.rate_vars["input"].get()
        output_rate_hz = self.rate_vars["output"].get()
        if input_rate_hz <= 0 or output_rate_hz <= 0:
            raise ValueError("input and output frequencies must be positive")
        self.config.input_rate_hz = input_rate_hz
        self.config.output_rate_hz = output_rate_hz
        self.config.alpha = self.parameter_vars["fixed_alpha"].get()
        self.config.stale_after_s = self.parameter_vars["stale_after_s"].get()
        self.config.enter_threshold = self.parameter_vars["enter_threshold"].get()
        self.config.exit_threshold = self.parameter_vars["exit_threshold"].get()
        self.config.smoother_config.update(
            keyboard_transition_s=self.parameter_vars["keyboard_transition_s"].get(),
            fixed_alpha=self.parameter_vars["fixed_alpha"].get(),
            tau_s=self.parameter_vars["tau_s"].get(),
            window_s=self.parameter_vars["smoother_window_s"].get(),
            max_hold_s=self.parameter_vars["max_hold_s"].get(),
            stale_after_s=self.parameter_vars["stale_after_s"].get(),
        )
        self.config.policy_config.update(
            window_s=self.parameter_vars["policy_window_s"].get(),
            required_ratio=self.parameter_vars["required_ratio"].get(),
            enter_threshold=self.parameter_vars["enter_threshold"].get(),
            exit_threshold=self.parameter_vars["exit_threshold"].get(),
            switch_threshold=self.parameter_vars["switch_threshold"].get(),
            margin=self.parameter_vars["margin"].get(),
            confirm_s=self.parameter_vars["confirm_s"].get(),
            min_dwell_s=self.parameter_vars["min_dwell_s"].get(),
            action_hold_s=self.parameter_vars["action_hold_s"].get(),
            safe_between_actions_s=self.parameter_vars["safe_between_actions_s"].get(),
        )

    def _save(self) -> None:
        path = filedialog.asksaveasfilename(
            defaultextension=".json", filetypes=[("JSON", "*.json")]
        )
        if path:
            self._apply_parameters()
            self.config.save(path)
            messagebox.showinfo("sm_bridge", path)

    def _load(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            loaded = BridgeConfig.load(path)
            stream_name, stream_type, catalog = load_output_protocol(loaded.output_protocol_path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            messagebox.showerror(
                "sm_bridge",
                ("配置导入失败：" if self.lang == "zh" else "Import failed: ") + str(exc),
            )
            return
        self.config = loaded
        self.protocol_stream_name = stream_name
        self.protocol_stream_type = stream_type
        self.output_protocol_catalog = catalog
        self.input_mixer = KeyboardProbabilityMixer(
            float(self.config.smoother_config.get("keyboard_transition_s", 0.20))
        )
        self._sync_parameter_vars()
        self._refresh()
        self._append_log(("已导入配置：" if self.lang == "zh" else "Imported config: ") + path)

    def _refresh_start_button(self) -> None:
        text = I18N[self.lang]
        if self.bridge_running:
            self.start_button.configure_text(text["terminate"])
            self.start_button.set_colors("#b84a4a", "#a63f3f", "#ffffff")
        else:
            self.start_button.configure_text(text["start"])
            self.start_button.set_colors(ACCENT, "#126b79", "#ffffff")

    def _start_or_stop(self) -> None:
        if self.bridge_running:
            self._stop_bridge()
        else:
            self._start()

    def _start(self) -> None:
        from .bridge import run

        self._apply_parameters()
        self._append_log("Starting bridge" if self.lang == "en" else "正在启动桥接")
        self.bridge_stop_event = threading.Event()
        self.bridge_running = True
        self._refresh_start_button()
        self.start_button.set_enabled(True)
        self.load_button.set_enabled(False)
        self.bridge_thread = threading.Thread(
            target=self._run_bridge,
            args=(run,),
            daemon=True,
            name="sm-bridge-runtime",
        )
        self.bridge_thread.start()

    def _stop_bridge(self) -> None:
        if self.bridge_stop_event is None:
            return
        self.bridge_stop_event.set()
        self.start_button.configure_text(I18N[self.lang]["terminating"])
        self.start_button.set_enabled(False)

    def _run_bridge(self, runner: Callable[..., int]) -> None:
        try:
            runner(
                self.config,
                status_callback=self._schedule_status,
                keyboard_provider=lambda: set(self.pressed_keys),
                stop_event=self.bridge_stop_event,
            )
        except Exception as exc:
            self.root.after(0, self._bridge_failed, str(exc))
        else:
            self.root.after(0, self._bridge_stopped)

    def _bridge_stopped(self) -> None:
        self.bridge_running = False
        self.bridge_stop_event = None
        self.bridge_thread = None
        self.start_button.set_enabled(True)
        self.load_button.set_enabled(True)
        self._refresh_start_button()
        self._show_status("stopped", "")

    def _bridge_failed(self, detail: str) -> None:
        self.bridge_running = False
        self.bridge_stop_event = None
        self.bridge_thread = None
        self.start_button.set_enabled(True)
        self.load_button.set_enabled(True)
        self._refresh_start_button()
        self._show_status("disconnected", detail)

    def _schedule_status(self, status: str, detail: str) -> None:
        self.root.after(0, self._show_status, status, detail)

    def _show_status(self, status: str, detail: str, *, log: bool = True) -> None:
        self.connection_status = (status, detail)
        text = I18N[self.lang]
        suffix = f" · {detail}" if detail else ""
        self.status_label.configure(
            text=f"{'●' if status == 'connected' else '○'}  {text[status]}{suffix}",
            foreground="#24784a" if status == "connected" else MUTED,
        )
        if log:
            self._append_log(f"{text[status]}: {detail}")

    def _append_log(self, message: str) -> None:
        at_bottom = self.log_text.yview()[1] >= 0.999
        self.log_text.configure(state="normal")
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.configure(state="disabled")
        if at_bottom:
            self.log_text.see(tk.END)

    def run(self) -> None:
        for monitor in self.monitors.values():
            monitor.start()
        self.root.after(50, self._update_curves)
        self.root.after(0, self._log_keyboard_signals)
        self.root.mainloop()
