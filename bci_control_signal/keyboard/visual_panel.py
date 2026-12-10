"""Embedded visual-result panel for the keyboard controller."""

from __future__ import annotations

from typing import Any

import numpy as np

from bci_control_signal.keyboard.language import LanguageState, bind_text
from bci_control_signal.keyboard.ui_theme import BORDER, SURFACE, SURFACE_MUTED, TEXT, TEXT_MUTED
from bci_control_signal.keyboard.visual_stream import VisualFrame


def classified_map_frame_count(frame: VisualFrame) -> int:
    """Return the exact denominator shared by the three map outcomes."""
    return frame.fused_keyframes + frame.rejected_keyframes + frame.skipped_keyframes


def camera_display_frame(frame: VisualFrame) -> np.ndarray:
    """Select display-only annotations without changing the raw camera field."""
    return frame.camera_rgb if frame.camera_overlay_rgb is None else frame.camera_overlay_rgb


class ControllerVisualPanel:
    MAP_SIZE = (300, 400)
    CAMERA_SIZE = (180, 240)

    def __init__(
        self,
        parent: Any,
        *,
        view_3d: bool = False,
        language: LanguageState | None = None,
    ) -> None:
        import tkinter as tk

        try:
            from PIL import Image, ImageTk
        except ImportError as exc:  # pragma: no cover - optional UI dependency
            raise RuntimeError("controller visual panel requires Pillow") from exc
        self.Image = Image
        self.ImageTk = ImageTk
        self.frame = tk.Frame(
            parent,
            background=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        language = language or LanguageState()
        title = tk.Label(
            self.frame,
            text="",
            background=SURFACE,
            foreground=TEXT,
            font=("Noto Sans CJK SC", 12, "bold"),
            anchor="w",
        )
        title.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        bind_text(
            language,
            title,
            "三维任务视觉" if view_3d else "任务视觉",
            "3D Task Vision" if view_3d else "Task Vision",
        )
        map_title = tk.Label(
            self.frame,
            text="",
            background=SURFACE,
            foreground=TEXT_MUTED,
            anchor="w",
        )
        map_title.grid(row=1, column=0, sticky="ew")
        bind_text(language, map_title, "拼接地图", "Stitched Map")
        map_slot = tk.Frame(
            self.frame,
            width=self.MAP_SIZE[0],
            height=self.MAP_SIZE[1],
            background="#20262c",
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        map_slot.grid(row=2, column=0, sticky="n")
        map_slot.pack_propagate(False)
        self.map_label = tk.Label(map_slot, background="#20262c")
        self.map_label.pack(fill="both", expand=True)
        side = tk.Frame(self.frame, background=SURFACE)
        side.grid(row=1, column=1, rowspan=2, sticky="n", padx=(10, 0))
        camera_title = tk.Label(
            side,
            text="",
            background=SURFACE,
            foreground=TEXT_MUTED,
            anchor="w",
        )
        camera_title.grid(row=0, column=0, sticky="ew")
        bind_text(language, camera_title, "相机回传", "Camera Feed")
        camera_slot = tk.Frame(
            side,
            width=self.CAMERA_SIZE[0],
            height=self.CAMERA_SIZE[1],
            background="#20262c",
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        camera_slot.grid(row=1, column=0, sticky="n")
        camera_slot.pack_propagate(False)
        self.camera_label = tk.Label(camera_slot, background="#20262c")
        self.camera_label.pack(fill="both", expand=True)
        self.status = tk.Label(
            side,
            text="等待执行端视觉流",
            background=SURFACE_MUTED,
            foreground=TEXT_MUTED,
            justify="left",
            anchor="nw",
            padx=9,
            pady=8,
            wraplength=self.CAMERA_SIZE[0] - 18,
        )
        self.status.grid(row=2, column=0, sticky="new", pady=(8, 0))
        self._map_photo = None
        self._camera_photo = None
        self._last_sequence: tuple[str, int] | None = None
        self._language = language
        self._waiting_text = ("等待执行端视觉流", "Waiting for runtime visual stream")
        self._disconnected_text = (
            "视觉流中断 · 保留最后画面",
            "Visual stream interrupted · keeping last frame",
        )
        self._language.add_listener(
            lambda selected: self.status.configure(
                text=self._waiting_text[0 if selected == "zh" else 1]
            )
        )

    def grid(self, **kwargs: Any) -> None:
        self.frame.grid(**kwargs)

    def update(self, frame: VisualFrame) -> None:
        identity = (frame.runtime_id, frame.sequence)
        if identity == self._last_sequence:
            return
        self._last_sequence = identity
        self._map_photo = self._photo(frame.map_rgb, self.MAP_SIZE)
        self._camera_photo = self._photo(camera_display_frame(frame), self.CAMERA_SIZE)
        self.map_label.configure(image=self._map_photo)
        self.camera_label.configure(image=self._camera_photo)
        map_candidates = classified_map_frame_count(frame)
        self.status.configure(
            text=(
                f"{frame.status}\n"
                f"下视帧  {frame.camera_rgb.shape[1]} × "
                f"{frame.camera_rgb.shape[0]} × {frame.camera_rgb.shape[2]}\n"
                f"地图候选  {map_candidates}\n"
                f"接受  {frame.fused_keyframes}  |  拒绝  {frame.rejected_keyframes}  |  "
                f"冗余  {frame.skipped_keyframes}\n"
                f"覆盖  {frame.coverage:.1%}"
            ),
            foreground="#166534",
            background="#ecfdf5",
        )

    def set_disconnected(self, *, had_frame: bool) -> None:
        self.status.configure(
            text=self._language.translate(*self._disconnected_text)
            if had_frame
            else self._language.translate(*self._waiting_text),
            foreground="#991b1b" if had_frame else TEXT_MUTED,
            background="#fee2e2" if had_frame else SURFACE_MUTED,
        )

    def _photo(self, image: np.ndarray, target: tuple[int, int]) -> Any:
        pil = self.Image.fromarray(np.asarray(image, dtype=np.uint8), mode="RGB")
        pil.thumbnail(target, self.Image.Resampling.LANCZOS)
        canvas = self.Image.new("RGB", target, "#20262c")
        offset = ((target[0] - pil.width) // 2, (target[1] - pil.height) // 2)
        canvas.paste(pil, offset)
        return self.ImageTk.PhotoImage(canvas)
