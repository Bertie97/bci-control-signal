"""Non-blocking manual-control countdown for automatic-control failures."""

from __future__ import annotations

import math
import tkinter as tk
from collections.abc import Callable, Mapping
from time import time
from typing import Any


class LocalizationSafetyAlertDialog:
    """Show one live countdown without blocking the controller event loop."""

    def __init__(
        self,
        parent: tk.Misc,
        on_manual_control: Callable[[], None] | None = None,
    ) -> None:
        self._parent = parent
        self._on_manual_control = on_manual_control
        self._window: tk.Toplevel | None = None
        self._reason_text: tk.StringVar | None = None
        self._countdown_text: tk.StringVar | None = None
        self._manual_button: tk.Button | None = None
        self._control_allowed_during_countdown = False
        self._deadline = 0.0
        self._timer_id: str | None = None

    @staticmethod
    def error_reason(event: Mapping[str, Any]) -> str:
        value = event.get("error") or event.get("reason") or "未知自动控制错误"
        first_line = str(value).strip().splitlines()[0]
        return first_line[:600]

    @staticmethod
    def countdown_label(remaining_seconds: int) -> str:
        return f"保护性降落倒计时：{max(0, remaining_seconds)} 秒"

    def request(self, event: Mapping[str, Any]) -> None:
        if self._window is not None and self._window.winfo_exists():
            return
        countdown_seconds = max(0.0, float(event.get("countdown_seconds", 20.0)))
        requested_at = float(event.get("timestamp", time()))
        self._deadline = requested_at + countdown_seconds
        self._control_allowed_during_countdown = bool(
            event.get("allow_control_during_countdown", False)
        )

        window = tk.Toplevel(self._parent)
        self._window = window
        window.title("自动控制已停止：需要手动操控")
        window.transient(self._parent)
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", lambda: None)

        tk.Label(
            window,
            text="系统已清零自动运动、电子围栏回栏和 GO 指令。",
            padx=24,
            pady=12,
        ).pack()
        self._reason_text = tk.StringVar(value=f"报错原因：{self.error_reason(event)}")
        tk.Label(
            window,
            textvariable=self._reason_text,
            foreground="#991b1b",
            justify="left",
            wraplength=520,
            padx=24,
        ).pack(fill="x", pady=(0, 12))
        self._countdown_text = tk.StringVar(value=self.countdown_label(self._remaining_seconds()))
        tk.Label(
            window,
            textvariable=self._countdown_text,
            foreground="#b45309",
            font=("Noto Sans CJK SC", 13, "bold"),
        ).pack(pady=(0, 12))
        self._manual_button = tk.Button(
            window,
            text="进入手动操控",
            command=self._accept_manual_control,
            state=("disabled" if self._control_allowed_during_countdown else "normal"),
            padx=18,
            pady=6,
        )
        self._manual_button.pack(pady=(0, 18))
        if not self._control_allowed_during_countdown:
            window.grab_set()
        self._update_countdown()

    def _remaining_seconds(self) -> int:
        return max(0, int(math.ceil(self._deadline - time())))

    def _update_countdown(self) -> None:
        if self._window is None or not self._window.winfo_exists():
            return
        remaining = self._remaining_seconds()
        if self._countdown_text is not None:
            self._countdown_text.set(self.countdown_label(remaining))
        if remaining <= 0:
            self._timer_id = self._window.after(750, self._close)
        else:
            self._timer_id = self._window.after(200, self._update_countdown)

    def _accept_manual_control(self) -> None:
        callback = self._on_manual_control
        self._close()
        if callback is not None:
            callback()

    def _close(self) -> None:
        window = self._window
        if window is None:
            return
        if self._timer_id is not None:
            try:
                window.after_cancel(self._timer_id)
            except tk.TclError:
                pass
        self._timer_id = None
        if window.winfo_exists():
            window.grab_release()
            window.destroy()
        self._window = None
        self._manual_button = None
        self._control_allowed_during_countdown = False

    def poll(self) -> None:
        """Compatibility hook; Tk timers drive the dialog directly."""
