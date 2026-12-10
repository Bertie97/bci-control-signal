"""Circular, keyboard-accessible harmonic motion switch."""

import tkinter as tk


class OscillationSwitch(tk.Frame):
    def __init__(self, parent, language, command):
        super().__init__(parent, background="#e7f3f4")
        self.language, self.command = language, command
        self.state = "off"
        self.button = tk.Canvas(self, width=58, height=58, background="#e7f3f4",
                                highlightthickness=0, takefocus=True, bd=0)
        self.button.pack(side="left", padx=(0, 12))
        self.caption = tk.Label(self, background="#e7f3f4", foreground="#104b53",
                               font=("Noto Sans CJK SC", -20), anchor="w", justify="left")
        self.caption.pack(side="left", fill="x", expand=True)
        self.button.bind("<Button-1>", self.activate)
        self.button.bind("<space>", self.activate)
        self.button.bind("<Return>", self.activate)
        self.button.bind("<FocusIn>", lambda _: self.draw())
        self.button.bind("<FocusOut>", lambda _: self.draw())
        language.add_listener(lambda _: self.draw())

    def activate(self, _event=None):
        self.button.focus_set()
        self.command()
        return "break"

    def set_state(self, state):
        self.state = state
        self.draw()

    def draw(self):
        self.button.delete("all")
        color = {"off": "#d0e5e6", "pending": "#78bcb6", "running": "#007a73"}[self.state]
        self.button.create_oval(5, 5, 53, 53, fill=color, outline="#008e85", width=2)
        if self.button.focus_get() == self.button:
            self.button.create_oval(1, 1, 57, 57, outline="#104b53", width=2)
        self.button.create_text(29, 28, text="●" if self.state == "running" else "○",
                                fill="white" if self.state != "off" else "#104b53",
                                font=("Noto Sans CJK SC", -24))
        states = {"off": ("已关闭", "Off"), "pending": ("检查轨迹中", "Checking path"),
                  "running": ("已开启", "On")}
        status = self.language.translate(*states[self.state])
        self.caption.configure(text=self.language.translate(
            f"全关节正余弦往返 · {status}（点击切换）\n"
            "摆幅 ≤ ±5° · 周期 ≥ 12 秒 · 关闭 / 空格 / 手动接管可停止",
            f"All-joint sine/cosine motion · {status} (click to toggle)\n"
            "Amplitude ≤ ±5° · Period ≥ 12 s · Toggle off / Space / manual input to stop"))
