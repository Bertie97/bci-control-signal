"""Rounded dropdown popup, retaining ttk variable and selection semantics."""

import tkinter as tk
from tkinter import ttk

from .theme import BG, BORDER, INK, SELECTED, SURFACE, _round_rect


class RoundedCombobox(ttk.Combobox):
    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self.popup = None
        self.bind("<Button-1>", self.open_popup)
        self.bind("<Down>", self.open_popup)
        self.bind("<Alt-Down>", self.open_popup)
        self.bind("<space>", self.open_popup)
        self.bind("<Destroy>", lambda _event: self.close_popup())

    def close_popup(self):
        if self.popup is not None:
            popup, self.popup = self.popup, None
            popup.grab_release()
            popup.destroy()
            if self.winfo_exists():
                self.focus_set()

    def open_popup(self, _event=None):
        if self.instate(["disabled"]):
            return "break"
        if self.popup is not None:
            self.close_popup()
            return "break"
        values = list(self.cget("values"))
        if not values:
            return "break"
        popup = self.popup = tk.Toplevel(self)
        popup.overrideredirect(True)
        popup.transient(self.winfo_toplevel())
        backdrop = self.winfo_parent()
        try:
            backdrop = self.nametowidget(backdrop).cget("background")
        except tk.TclError:
            backdrop = BG
        popup.configure(background=backdrop)
        if self.tk.call("tk", "windowingsystem") == "win32":
            backdrop = "#ff01fe"
            popup.configure(background=backdrop)
            popup.attributes("-transparentcolor", backdrop)
        width, height = max(180, self.winfo_width()), len(values) * 38 + 20
        canvas = tk.Canvas(
            popup, width=width, height=height, background=backdrop, highlightthickness=0, takefocus=True
        )
        canvas.pack()
        selected = [max(0, self.current())]

        def draw():
            canvas.delete("all")
            _round_rect(
                canvas, 1, 1, width - 1, height - 1, radius=14, fill=SURFACE, outline=BORDER
            )
            for i, value in enumerate(values):
                y = 10 + i * 38
                if i == selected[0]:
                    _round_rect(
                        canvas, 7, y, width - 7, y + 38, radius=8, fill=SELECTED, outline=""
                    )
                canvas.create_text(
                    16, y + 19, text=value, anchor="w", font=("Noto Sans CJK SC", -17), fill=INK
                )

        def choose(_event=None):
            self.current(selected[0])
            self.close_popup()
            self.event_generate("<<ComboboxSelected>>")
            return "break"

        def move(delta):
            selected[0] = (selected[0] + delta) % len(values)
            draw()
            return "break"

        def click(event):
            x, y = event.x_root - popup.winfo_rootx(), event.y_root - popup.winfo_rooty()
            if 7 <= x < width - 7 and 10 <= y < height - 10:
                selected[0] = (y - 10) // 38
                choose()
            else:
                self.close_popup()
            return "break"

        canvas.bind("<Down>", lambda _e: move(1))
        canvas.bind("<Up>", lambda _e: move(-1))
        canvas.bind("<Return>", choose)
        canvas.bind("<space>", choose)
        canvas.bind("<Escape>", lambda _e: self.close_popup())
        canvas.bind("<Tab>", lambda _e: self.close_popup())
        popup.bind("<Button-1>", click)
        draw()
        x = min(self.winfo_rootx(), max(0, self.winfo_screenwidth() - width))
        y = self.winfo_rooty() + self.winfo_height()
        if y + height > self.winfo_screenheight():
            y = max(0, self.winfo_rooty() - height)
        popup.geometry(f"+{x}+{y}")
        popup.wait_visibility()
        popup.grab_set()
        canvas.focus_set()
        return "break"
