"""Authoritative RM workspace return stream and vertical section rendering."""

from __future__ import annotations

import json
import math
import threading
import time

import numpy as np


def decode_workspace(raw, source_id, task):
    p = json.loads(raw)
    if p["control_source"] != source_id or p["task"] != task:
        raise ValueError("workspace belongs to another controller")
    if not 0 <= time.time() - p["timestamp"] < 3:
        raise ValueError("stale workspace")
    s = p["section"]
    clearance = np.asarray(s["clearance"], dtype=float)
    occupied = np.asarray(s["occupied"], dtype=bool)
    if (
        s["version"] != 1
        or clearance.ndim != 2
        or clearance.shape != occupied.shape
        or not 1 <= clearance.size <= 500_000
        or not np.isfinite(clearance).all()
        or not 0.005 <= s["resolution"] <= 0.05
        or not math.isfinite(s["z_origin"])
        or not math.isfinite(p["safe_gap"])
        or p["safe_gap"] < 0
    ):
        raise ValueError("invalid workspace section")
    position = p.get("position")
    if position is not None:
        position = np.asarray(position, dtype=float)
        if position.shape != (3,) or not np.isfinite(position).all():
            raise ValueError("invalid end-effector position")
        position = position.tolist()
    s = dict(s, position=position)
    return s, clearance, occupied, p["safe_gap"]


class WorkspaceSource:
    """All discovery and LSL reads stay off Tk's keypress/heartbeat thread."""

    def __init__(self, stream_name, source_id, task, *, discover=True):
        self.latest = None
        self.error = "等待接收端包络 / Waiting for workspace"
        self.updated = 0.0
        self.closed = threading.Event()
        self.thread = threading.Thread(
            target=self._run, args=(stream_name, source_id, task), daemon=True
        )
        if discover:
            self.thread.start()

    def _run(self, name, source, task):
        from pylsl import ContinuousResolver, StreamInlet

        resolver = ContinuousResolver(forget_after=2)
        inlets = {}
        try:
            while not self.closed.wait(0.1):
                streams = [
                    s
                    for s in resolver.results()
                    if s.name() == name + " Workspace" and s.type() == "BCIArmWorkspace"
                ]
                current = {s.uid() for s in streams}
                for uid in list(inlets):
                    if uid not in current:
                        inlets.pop(uid).close_stream()
                for stream in streams:
                    if stream.uid() not in inlets:
                        inlets[stream.uid()] = StreamInlet(stream, max_buflen=1, recover=False)
                    inlet = inlets[stream.uid()]
                    raw = None
                    for _ in range(8):
                        sample, _ = inlet.pull_sample(timeout=0.0)
                        if sample is None:
                            break
                        raw = sample[0]
                    if raw is not None:
                        try:
                            result = decode_workspace(raw, source, task)
                        except (ValueError, KeyError, TypeError):
                            # Resolver results include every publisher of this
                            # stream type. Ignore packets for another controller
                            # without discarding the last valid envelope.
                            continue
                        else:
                            self.latest = result
                            self.updated = time.monotonic()
                            self.error = ""
                if time.monotonic() - self.updated > 3:
                    self.latest = None
                    self.error = "等待接收端包络 / Workspace missing or stale"
        except Exception as exc:
            self.latest = None
            self.error = f"包络连接中断: {exc}"
        finally:
            for inlet in inlets.values():
                inlet.close_stream()

    def close(self):
        self.closed.set()


def draw_section(canvas, data, requested_gap, language='zh'):
    """Render signed radial distance vs base-frame height, with equal axes."""
    canvas.delete("all")
    en = language == 'en'

    width, height = max(240, canvas.winfo_width()), max(200, canvas.winfo_height())

    def text(*args, **kwargs):
        canvas.create_text(*args, font=("Noto Sans CJK SC", -15), **kwargs)

    if data is None:
        text(
            width / 2,
            height / 2,
            text="Waiting for workspace\nStart bci-arm-realman" if en else "等待计算包络\n请启动 bci-arm-realman",
            fill="#64748b",
            justify="center",
        )
        return
    section, clearance, occupied, applied_gap = data
    res, z0 = section["resolution"], section["z_origin"]
    rows, cols = np.nonzero(occupied)
    if not len(rows):
        return
    rmax = (cols.max() + 1) * res
    zmin, zmax = z0 + rows.min() * res, z0 + (rows.max() + 1) * res
    scale = min((width - 100) / (2 * rmax), (height - 145) / (zmax - zmin))
    x0 = width / 2
    top = 65

    def y(z):
        return top + (zmax - z) * scale

    labels = np.where(occupied, 1, 0)
    labels[occupied & (clearance >= requested_gap)] = 2
    # Draw horizontal runs, retaining holes and the concave lower boundary.
    for row in range(rows.min(), rows.max() + 1):
        values = labels[row]
        boundaries = np.r_[0, np.flatnonzero(np.diff(values)) + 1, len(values)]
        for left, right in zip(boundaries[:-1], boundaries[1:], strict=True):
            value = values[left]
            if not value:
                continue
            color = "#3b82f6" if value == 2 else "#cbd5e1"
            for sign in (-1, 1):
                a, b = sorted([x0 + sign * left * res * scale, x0 + sign * right * res * scale])
                canvas.create_rectangle(
                    a, y(z0 + (row + 1) * res), b, y(z0 + row * res), fill=color, outline=""
                )
    canvas.create_line(x0, top - 8, x0, y(zmin) + 12, fill="#475569", dash=(3, 3))
    canvas.create_line(x0 - rmax * scale - 10, y(0), x0 + rmax * scale + 10, y(0), fill="#475569")
    for z in np.arange(math.ceil(zmin * 5) / 5, zmax + 0.001, 0.2):
        text(28, y(z), text=f"{z:.1f}", fill="#475569")
    for r in (-rmax, 0, rmax):
        text(x0 + r * scale, y(zmin) + 24, text=f"{r:.2f}", fill="#475569")
    canvas.create_oval(x0 - 3, y(0) - 3, x0 + 3, y(0) + 3, fill="#111827")
    title = 'Vertical section' if en else '竖直截面'
    if 'reference_yaw_deg' in section:
        title = 'Reference slice (yaw 0°)' if en else '参考截面（方位角 0°）'
    text(x0, 14, text=f"{section['model']} · {title} / z–r", fill="#0f172a")
    text(25, 52, text="z (m)", fill="#475569")
    text(x0, height - 40, text="±r (m) · Gray: envelope  Blue: clearance region" if en else "径向距离 ±r (m) · 灰：包络  蓝：间隙内缩区", fill="#475569")
    position = section.get("position")
    if position is not None:
        px, py, pz = position
        radial = math.hypot(px, py)
        cx, cy = x0 + radial * scale, y(pz)
        canvas.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill="#f97316", outline="white", width=2)
        tip = 'Tip' if en else '末端'
        text(x0, 36, text=f"{tip} x={px:.3f}  y={py:.3f}  z={pz:.3f} m", fill="#c2410c")
    else:
        text(x0, 36, text="No live position" if en else "末端位置未知 / No live position", fill="#64748b")
    pending = abs(applied_gap - requested_gap) > 1e-6
    gap_label = 'Receiver clearance' if en else '接收端间隙'
    state = ('Pending' if pending else 'Synced') if en else ('等待应用新值' if pending else '已同步')
    text(
        x0,
        height - 16,
        text=f"{gap_label} {applied_gap * 1000:.1f} mm · {state}",
        fill="#475569",
    )
