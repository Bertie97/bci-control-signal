"""Small, Tk-independent language state shared by controller windows."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

Language = Literal["zh", "en"]


class LanguageState:
    """Hold the selected UI language and notify registered text bindings."""

    def __init__(self, language: Language = "zh") -> None:
        if language not in {"zh", "en"}:
            raise ValueError(f"unsupported UI language: {language}")
        self.language: Language = language
        self._listeners: list[Callable[[Language], None]] = []

    def translate(self, chinese: str, english: str) -> str:
        return chinese if self.language == "zh" else english

    def add_listener(self, listener: Callable[[Language], None]) -> None:
        self._listeners.append(listener)
        listener(self.language)

    def toggle(self) -> Language:
        self.language = "en" if self.language == "zh" else "zh"
        for listener in tuple(self._listeners):
            listener(self.language)
        return self.language


def bind_text(language: LanguageState, widget: object, chinese: str, english: str) -> None:
    """Keep a Tk widget's ``text`` option synchronized with the language."""

    configure = widget.configure
    language.add_listener(lambda _: configure(text=language.translate(chinese, english)))


def create_toggle(parent: object, language: LanguageState) -> object:
    """Create a borderless rounded language toggle using a Tk canvas."""

    import tkinter as tk

    canvas = tk.Canvas(
        parent,
        width=76,
        height=30,
        background="#e7f3f4",
        highlightthickness=0,
        borderwidth=0,
        cursor="hand2",
    )
    canvas.create_rectangle(14, 2, 62, 28, fill="#dceff1", outline="")
    canvas.create_oval(2, 2, 26, 28, fill="#dceff1", outline="")
    canvas.create_oval(50, 2, 74, 28, fill="#dceff1", outline="")
    label = canvas.create_text(38, 15, fill="#176b70", font=("Noto Sans CJK SC", 10, "bold"))
    language.add_listener(
        lambda selected: canvas.itemconfigure(label, text="中文" if selected == "en" else "EN")
    )
    canvas.bind("<Button-1>", lambda _event: language.toggle())
    return canvas
