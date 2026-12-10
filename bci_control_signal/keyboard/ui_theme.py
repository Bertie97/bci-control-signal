"""Shared visual tokens for the local BCI control panels."""

from __future__ import annotations

BG = "#eef1f4"
SURFACE = "#ffffff"
SURFACE_MUTED = "#f7f8fa"
BORDER = "#cfd6dd"
TEXT = "#17212b"
TEXT_MUTED = "#66727f"
ACCENT = "#167d8d"
ACCENT_SOFT = "#dceff1"
INFO = "#2563a6"
WARNING = "#a76512"
DANGER = "#b83a3a"
SUCCESS = "#24784a"


def apply_window_theme(root: object) -> None:
    """Apply conservative native-Tk defaults without adding a UI dependency."""
    root.configure(background=BG)
    root.option_add("*Font", "{Noto Sans CJK SC} 11")
    root.option_add("*Background", BG)
    root.option_add("*Foreground", TEXT)
    root.option_add("*Label.Background", BG)
    root.option_add("*Button.Background", SURFACE)
    root.option_add("*Button.ActiveBackground", ACCENT_SOFT)
    root.option_add("*Button.Relief", "flat")
    root.option_add("*Button.BorderWidth", 1)
    root.option_add("*Button.HighlightThickness", 1)
    root.option_add("*Button.HighlightBackground", BORDER)
