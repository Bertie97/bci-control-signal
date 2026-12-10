"""Register the packaged UI font before Tk enumerates font families."""

import ctypes
import sys
from functools import cache
from pathlib import Path
from tkinter import Tk, font

FAMILY = "Noto Sans CJK SC"
FONT_FILE = Path(__file__).parent / "assets" / "NotoSansCJKsc-Regular.otf"


@cache
def register_font():
    if sys.platform == "win32":
        if not ctypes.windll.gdi32.AddFontResourceExW(str(FONT_FILE), 0x10, None):
            raise RuntimeError(f"Cannot register {FONT_FILE}")
    elif sys.platform.startswith("linux"):
        fc = ctypes.CDLL("libfontconfig.so.1")
        fc.FcConfigAppFontAddFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        if not fc.FcConfigAppFontAddFile(None, bytes(FONT_FILE)):
            raise RuntimeError(f"Cannot register {FONT_FILE}; install fonts-noto-cjk")


def ui_root():
    register_font()
    root = Tk()
    for name in font.names(root):
        if name != "TkFixedFont":
            font.nametofont(name, root=root).configure(family=FAMILY)
    root.option_add("*Font", "TkDefaultFont")
    return root
