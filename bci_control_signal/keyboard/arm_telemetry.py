"""Measured arm telemetry reception and lightweight scrolling Tk charts."""

from __future__ import annotations

import json
import math
import threading
import time
from collections import deque

from bci_control_signal.keyboard.key_trace import active_key_signals, key_color, key_trace_series

STREAM_NAME = "BCI Arm Control Telemetry"
STREAM_TYPE = "BCIArmTelemetry"


class ArmTelemetryOutlet:
    """Publish simulator arm state using the real bridge telemetry schema."""

    def __init__(self, endpoint_id: str, task: str = "arm_reach", rate_hz: float = 20.0):
        from pylsl import StreamInfo, StreamOutlet

        self.endpoint_id = endpoint_id
        self.task = task
        self.interval = 1.0 / rate_hz
        self._last_time = None
        info = StreamInfo(STREAM_NAME, STREAM_TYPE, 1, rate_hz, "string", endpoint_id)
        self._outlet = StreamOutlet(info, max_buffered=1)

    def publish(self, observation, info=None, sim_time: float | None = None) -> bool:
        if sim_time is None:
            sim_time = float(info or 0.0)
        if self._last_time is not None and sim_time - self._last_time < self.interval - 1e-9:
            return False
        self._last_time = sim_time
        payload = {
            "task": self.task,
            "control_source": self.endpoint_id,
            "timestamp": time.time(),
            "position": [float(v) for v in observation["end_effector_position"]],
            "joint_deg": [float(v) * 180.0 / math.pi for v in observation["joint_position"]],
            "source_kind": "simulation",
        }
        self._outlet.push_sample([json.dumps(payload, separators=(",", ":"))])
        return True

    def close(self):
        self._outlet = None

def telemetry_streams(streams, name):
    """Return every compatible source for synchronized overlay rendering."""
    return [
        stream for stream in streams
        if stream.name() in (name + " Telemetry", STREAM_NAME)
        and stream.type() == STREAM_TYPE
    ]


def decode_telemetry(raw, source, task):
    p = json.loads(raw)
    if not isinstance(p, dict):
        raise ValueError('invalid telemetry object')
    if p["control_source"] != source or p["task"] != task:
        raise ValueError("telemetry belongs to another controller")
    if not 0 <= time.time() - p["timestamp"] < 3:
        raise ValueError("stale telemetry")
    if p.get("event") == "recovery_status":
        if p.get("status") not in (
            "idle",
            "available",
            "planning",
            "running",
            "need_stage2",
            "blocked",
            "cancelled",
            "succeeded",
        ):
            raise ValueError("invalid recovery status")
        if (
            type(p.get("token")) is not int
            or p["token"] < 0
            or type(p.get("stage")) is not int
            or p["stage"] not in (0, 1, 2)
            or p.get("kind", "ik") not in ("ik", "fence")
            or not isinstance(p.get("message"), str)
        ):
            raise ValueError("invalid recovery metadata")
        return p
    if p.get("event") == "fence_status":
        if (
            not isinstance(p.get("revision"), str)
            or type(p.get("enabled")) is not bool
            or not isinstance(p.get("boxes"), list)
            or len(p["boxes"]) > 128
        ):
            raise ValueError("invalid fence status")
        for box in p["boxes"]:
            if not isinstance(box, dict):
                raise ValueError('invalid collision box')
            if 'center_mm' in box and not (isinstance(box['center_mm'], list) and len(box['center_mm']) == 3
                    and all(type(x) in (int, float) and math.isfinite(x) for x in box['center_mm'])):
                raise ValueError('invalid collision center')
            vertices = box.get("vertices_mm")
            if (
                not isinstance(vertices, list)
                or len(vertices) != 8
                or any(
                    not isinstance(v, list)
                    or len(v) != 3
                    or any(type(x) not in (int, float) or not math.isfinite(x) for x in v)
                    for v in vertices
                )
            ):
                raise ValueError("invalid collision box")
        return p
    if p.get("event") == "gripper_record":
        if type(p.get("target")) is not int or p.get("measured") is not False:
            raise ValueError("invalid gripper record")
        return p
    if p.get("event") == "control_status":
        if (
            p.get("transport") not in ("sdk", "rs485")
            or p.get("status") not in ("ready", "waiting")
            or not isinstance(p.get("message"), str)
        ):
            raise ValueError("invalid control status")
        return p
    if p.get("event") == "atomic_status":
        if not isinstance(p.get("request_id"), str) or p.get("status") not in (
            "accepted",
            "planning",
            "running",
            "succeeded",
            "timeout_stopping",
            "timed_out",
            "failed",
            "cancelled",
            "rejected",
        ):
            raise ValueError("invalid atomic status")
        if "progress" in p and (
            type(p["progress"]) not in (int, float)
            or not math.isfinite(p["progress"])
            or not 0 <= p["progress"] <= 1
        ):
            raise ValueError("invalid atomic progress")
        return p
    if p.get("event") == "controller_alarm":
        if type(p.get("active")) is not bool or not isinstance(p.get("codes"), list):
            raise ValueError("invalid alarm")
        return p
    if p.get('event'):
        raise ValueError('unknown telemetry event')
    for name, sizes in [("position", (3,)), ("joint_deg", (6, 7))]:
        values = p.get(name)
        if values is None and name == "joint_deg":
            continue
        if (
            not isinstance(values, list)
            or len(values) not in sizes
            or not all(type(v) in (int, float) and math.isfinite(v) for v in values)
        ):
            raise ValueError("invalid measured values")
    if "pose" in p:
        pose = p["pose"]
        if (
            not isinstance(pose, list)
            or len(pose) != 6
            or not all(type(v) in (int, float) and math.isfinite(v) for v in pose)
        ):
            raise ValueError("invalid flange pose")
    for name, size in (("target_position", 3), ("target_joint_deg", 7)):
        if name in p and (not isinstance(p[name], list) or len(p[name]) != size
                           or not all(type(v) in (int, float) and math.isfinite(v) for v in p[name])):
            raise ValueError(f"invalid {name}")
    if "joint_poses" in p:
        poses = p["joint_poses"]
        if (
            not isinstance(poses, list)
            or len(poses) != len(p.get("joint_deg") or [])
            or not all(
                isinstance(v, list)
                and len(v) == 6
                and all(type(x) in (int, float) and math.isfinite(x) for x in v)
                for v in poses
            )
        ):
            raise ValueError("invalid joint frames")
    return p


class TelemetrySource:
    def __init__(self, name, source, task, *, discover=True):
        self.samples = deque(maxlen=2000)
        self.gripper_samples = deque(maxlen=500)
        self.key_events = deque(maxlen=2000)
        self.fence_status = None
        self.control_status = None
        self.recovery_status = None
        self.alarm = None
        self.atomic_results = {}
        self.lock = threading.Lock()
        self.error = "等待实测数据 / Waiting for measured data"
        self.updated = 0.0
        self._last_timestamp_by_source = {}
        self.authority = None
        self.simulation_target = None
        self.authority_epoch = 0
        self.feedback_prefix = None
        self._control_sample = None
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(name, source, task), daemon=True)
        if discover:
            self.thread.start()

    def snapshot(self):
        with self.lock:
            return list(self.samples), self.error

    def gripper_snapshot(self):
        with self.lock:
            return list(self.gripper_samples)

    def current_state(self):
        with self.lock:
            if self._control_sample is None:
                raise ValueError(f"尚未收到实测状态：{self.error or '等待遥测'}；请检查桥接连接")
            age = time.time() - self._control_sample["timestamp"]
            if not 0 <= age <= 0.5:
                raise ValueError(f"实测状态已过期（{age * 1000:.0f}ms > 500ms）；请检查遥测连接")
            return dict(self._control_sample, authority_epoch=self.authority_epoch)

    def command_route(self):
        with self.lock:
            return self.authority_epoch, self.simulation_target

    def atomic_snapshot(self, request_id):
        with self.lock:
            return self.atomic_results.get(request_id)

    def alarm_snapshot(self):
        with self.lock:
            return self.alarm

    def _reset_authority(self, selected):
        self.authority = selected
        self.simulation_target = None
        self.authority_epoch = getattr(self, 'authority_epoch', 0) + 1
        self._control_sample = None
        self.atomic_results = {}
        self.recovery_status = self.fence_status = self.control_status = self.alarm = None

    def select_streams(self, streams):
        endpoints = {s.uid(): s.source_id() or '' for s in streams}
        arms = [uid for uid, sid in endpoints.items() if sid.startswith('arm-telemetry-')]
        sims = [uid for uid, sid in endpoints.items() if sid.startswith('sim-')]
        selected = arms[0] if len(arms) == 1 else sims[0] if len(sims) == len(endpoints) == 1 else None
        with self.lock:
            prefix = getattr(self, 'feedback_prefix', None)
            if prefix:
                relays = [uid for uid,sid in endpoints.items() if sid.startswith(prefix)]
                selected = relays[0] if len(relays) == 1 else None
            if selected != self.authority:
                self._reset_authority(selected)
            self.simulation_target = endpoints[selected] if selected in sims else None
            for uid in self._last_timestamp_by_source.keys() - endpoints.keys():
                del self._last_timestamp_by_source[uid]

    def clear(self, error):
        with self.lock:
            self.samples.clear()
            self.gripper_samples.clear()
            if getattr(self, 'authority', None) is not None:
                self._reset_authority(None)
            else:
                self._control_sample = self.recovery_status = self.fence_status = self.control_status = self.alarm = None
                self.atomic_results = {}
            self._last_timestamp_by_source = {}
            self.error = error

    def accept(self, p, uid=None):
        with self.lock:
            selected = uid == getattr(self, 'authority', None)
            if p.get('event') and p['event'] != 'gripper_record' and not selected:
                return
            self.updated = time.monotonic()
            if p.get("event") == "recovery_status":
                old = getattr(self, 'recovery_status', None)
                if old is None or p['timestamp'] > old['timestamp']:
                    self.recovery_status = p
                return
            if p.get("event") == "fence_status":
                old = getattr(self, "fence_status", None)
                if old is None or p["timestamp"] > old["timestamp"]:
                    self.fence_status = dict(p, authority_epoch=getattr(self, 'authority_epoch', None))
                return
            if p.get("event") == "gripper_record":
                if (
                    not self.gripper_samples
                    or p["timestamp"] > self.gripper_samples[-1]["timestamp"]
                ):
                    self.gripper_samples.append(p)
                return
            if p.get("event") == "control_status":
                old = getattr(self, "control_status", None)
                if old is None or p["timestamp"] > old["timestamp"]:
                    self.control_status = p
                return
            if p.get("event") == "atomic_status":
                old = self.atomic_results.get(p["request_id"])
                if old is None or p["timestamp"] > old["timestamp"]:
                    self.atomic_results[p["request_id"]] = p
                    if len(self.atomic_results) > 1000:
                        self.atomic_results.pop(next(iter(self.atomic_results)))
                return
            if p.get("event") == "controller_alarm":
                if self.alarm is None or p["timestamp"] > self.alarm["timestamp"]:
                    self.alarm = p
                return
            incoming = uid or str(p.get("control_source", ""))
            last_timestamp = getattr(self, "_last_timestamp_by_source", {}).get(incoming)
            if not hasattr(self, "_last_timestamp_by_source"):
                self._last_timestamp_by_source = {}
            if last_timestamp is not None and p["timestamp"] <= last_timestamp:
                return
            self._last_timestamp_by_source[incoming] = p["timestamp"]
            self.samples.append(p)
            if selected:
                self._control_sample = p
            self.updated = time.monotonic()
            self.error = ""

    def accept_key_event(self, p):
        """Keep local keyboard events for the live key-transition chart."""
        if not p.get("signal") or p.get("signal") == "control_session":
            return
        stamp = p.get("timestamp")
        if not isinstance(stamp, (int, float)):
            return
        with self.lock:
            if not hasattr(self, "key_events"):
                self.key_events = deque(maxlen=2000)
            if not self.key_events or stamp >= self.key_events[-1]["timestamp"]:
                self.key_events.append({
                    "timestamp": stamp,
                    "signal": str(p["signal"]),
                    "phase": p.get("phase", "update"),
                    "active": [str(v) for v in p.get("active", [])],
                })

    def key_snapshot(self):
        with self.lock:
            return list(getattr(self, "key_events", ()))

    def _run(self, name, source, task):
        # A lost LSL inlet must not permanently kill reception until UI restart.
        while not self.closed.is_set():
            self._receive(name, source, task)
            if self.closed.wait(0.5):
                break

    def _receive(self, name, source, task):
        from pylsl import ContinuousResolver, StreamInlet

        resolver = ContinuousResolver(forget_after=2)
        inlets = {}
        try:
            while not self.closed.wait(0.025):
                streams = telemetry_streams(resolver.results(), name)
                self.select_streams(streams)
                for uid in inlets.keys() - {s.uid() for s in streams}:
                    inlets.pop(uid).close_stream()
                if not streams:
                    for inlet in inlets.values():
                        inlet.close_stream()
                    inlets.clear()
                    self.clear("等待实测数据 / Waiting for data")
                    continue
                for stream in streams:
                    uid = stream.uid()
                    if uid not in inlets:
                        inlets[uid] = StreamInlet(stream, max_buflen=1, recover=False)
                    inlet = inlets[uid]
                    for _ in range(128):
                        sample, _stamp = inlet.pull_sample(timeout=0.0)
                        if sample is None:
                            break
                        try:
                            sid = stream.source_id() or ''
                            sim = sid.startswith('sim-')
                            p = decode_telemetry(sample[0], sid if sim else source, task)
                            if p.get('source_kind') == 'simulation' and not sim:
                                continue
                            self.accept(dict(p, telemetry_uid=uid), uid)
                        except (ValueError, KeyError, TypeError, IndexError):
                            # Discovery is type-based; unrelated packets must not
                            # erase valid samples already collected from other sources.
                            continue
                if time.monotonic() - self.updated > 3:
                    with self.lock:
                        self.error = "数据已过期 / Telemetry stale"
        except Exception as exc:
            self.clear(f"遥测中断 / Telemetry disconnected: {exc}")
        finally:
            for inlet in inlets.values():
                inlet.close_stream()

    def close(self):
        self.closed.set()


class TelemetryWindow:
    """Ten independent axes keep small joint motion visible at any posture."""

    def __init__(self, root, source, language=None):
        import tkinter as tk
        from bci_control_signal.keyboard.language import LanguageState

        self.language = language or LanguageState()
        from bci_control_signal.branding import horizontal_brand

        self.source = source
        self.window = tk.Toplevel(root)
        self.window.title("RM75 · 实时曲线 / Live measured traces")
        self.window.geometry("980x1000")
        self.window.minsize(700, 600)
        self.window.configure(background="#e7f3f4")
        self.window.protocol("WM_DELETE_WINDOW", self.window.withdraw)
        heading = tk.Frame(self.window, background="#e7f3f4")
        heading.pack(fill="x", padx=12, pady=(4, 0))
        horizontal_brand(heading, background="#e7f3f4").pack(side="left")
        self.status = tk.Label(
            heading,
            background="#e7f3f4",
            foreground="#104b53",
            text="实测 · 最近15秒 · 自动纵轴 / Measured · Last 15 s · Auto scale",
            anchor="w",
        )
        self.status.pack(side="left", fill="x", expand=True, padx=(14, 0), pady=8)
        body = tk.Frame(self.window, background="#e7f3f4")
        body.pack(fill="both", expand=True, padx=8, pady=4)
        self.charts = []
        for i in range(10):
            canvas = tk.Canvas(body, background="#e7f3f4", highlightthickness=0)
            canvas.grid(row=i // 2, column=i % 2, sticky="nsew", padx=4, pady=4)
            body.rowconfigure(i // 2, weight=1)
            body.columnconfigure(i % 2, weight=1)
            self.charts.append(canvas)
        self.gripper_chart = tk.Canvas(body, background="#e7f3f4", highlightthickness=0)
        self.gripper_chart.grid(row=5, column=0, columnspan=2, sticky="nsew", padx=4, pady=(12, 4))
        body.rowconfigure(5, weight=1)
        self.job = self.window.after(100, self.refresh)
        self.language.add_listener(self.update_language)

    def update_language(self, _language):
        self.window.title(self.language.translate("RM75 · 实时曲线", "RM75 · Live traces"))
        self.render()

    def show(self):
        self.window.deiconify()
        self.window.lift()

    def render(self):
        if self.window.state() != "withdrawn":
            samples, error = self.source.snapshot()
            now = time.time()
            samples = [s for s in samples if now - 15 <= s["timestamp"] <= now]
            if error:
                parts = error.split(" / ", 1)
                message = parts[0] if self.language.language == "zh" else parts[-1]
            else:
                message = self.language.translate(
                    "实测 · 最近15秒 · 自动纵轴 · 位置 mm / 关节 °",
                    "Measured · Last 15 s · Auto scale · Position mm / Joints °",
                )
            self.status.configure(text=message)
            for i, canvas in enumerate(self.charts):
                draw_trace(canvas, samples, i, now, self.language.language)

            records = [
                s for s in self.source.gripper_snapshot() if now - 15 <= s["timestamp"] <= now
            ]
            draw_trace(self.gripper_chart, records, 10, now, self.language.language)

    def refresh(self):
        self.render()
        self.job = self.window.after(100, self.refresh)

    def close(self):
        self.window.after_cancel(self.job)
        self.window.destroy()


def draw_trace(canvas, samples, index, now, language="zh", *, rounded_rect=None):
    canvas.delete("all")
    w, h = canvas.winfo_width(), canvas.winfo_height()
    if rounded_rect is None:
        from bci_control_signal.actions.theme import _round_rect as rounded_rect
    rounded_rect(canvas, 1, 1, w - 1, h - 1, radius=20, fill="white", outline="#cce2e4")
    title = ["X (mm)", "Y (mm)", "Z (mm)"][index] if index < 3 else f"J{index - 2} (°)"
    if index == 10:
        title = (
            "夹爪记录目标值（非实测）· 寄存器数值"
            if language == "zh"
            else "Gripper recorded target (NOT measured) · Register units"
        )
    base_color = ["#008e85", "#2563eb", "#e87524"][index % 3]
    grouped = {}
    for s in samples:
        source = str(s.get('telemetry_uid', s.get("control_source", "default")))
        if index == 10:
            value = s.get("target")
        else:
            values = s["position"] if index < 3 else s.get("joint_deg")
            j = index if index < 3 else index - 3
            value = values[j] * (1000 if index < 3 else 1) if values is not None and j < len(values) else None
        if value is not None:
            grouped.setdefault(source, []).append((s["timestamp"], value))
    points = [point for source_points in grouped.values() for point in source_points]
    font = ("Noto Sans CJK SC", -18 if index == 10 else -14)
    # The per-source ``color`` is assigned inside the overlay loop below;
    # use the axis color for the title so empty and single-source panels also
    # render safely during TelemetryWindow construction.
    canvas.create_text(10, 12, text=title, anchor="w", font=font, fill=base_color)
    if not points:
        canvas.create_text(
            w / 2,
            h / 2,
            text=(
                (
                    "暂无夹爪记录（非实测）"
                    if language == "zh"
                    else "No gripper records (not measured)"
                )
                if index == 10
                else ("暂无实测数据" if language == "zh" else "No measured data")
            ),
            font=font,
            fill="#64858a",
        )
        return
    latest_source, latest_points = max(grouped.items(), key=lambda item: item[1][-1][0])
    canvas.create_text(w - 8, 12, text=f"{latest_points[-1][1]:.3f}", anchor="e", font=font, fill=base_color)
    lo, hi = min(p[1] for p in points), max(p[1] for p in points)
    pad = max((hi - lo) * 0.1, 0.05 if index < 3 else 0.01)
    lo, hi = lo - pad, hi + pad
    left, right, top, bottom = 64, max(80, w - 12), 28, max(45, h - 22)
    for value in (lo, (lo + hi) / 2, hi):
        y = bottom - (value - lo) / (hi - lo) * (bottom - top)
        canvas.create_line(left, y, right, y, fill="#edf2f4")
        canvas.create_text(left - 4, y, text=f"{value:.2f}", anchor="e", font=font, fill="#64858a")
    for age in (15, 10, 5, 0):
        x = right - age / 15 * (right - left)
        canvas.create_text(
            x, bottom + 12, text=f"-{age}s" if age else "0s", font=font, fill="#64858a"
        )
    colors = [base_color, "#a855f7", "#16a34a", "#dc2626", "#0891b2"]
    for source_index, (source, source_points) in enumerate(sorted(grouped.items())):
        color = colors[source_index % len(colors)]
        path, previous = [], None
        for stamp, value in source_points:
            if previous is not None and stamp - previous > 0.75:
                if len(path) >= 4:
                    canvas.create_line(*path, fill=color, width=1.5)
                path = []
            path.extend((right - (now - stamp) / 15 * (right - left), bottom - (value - lo) / (hi - lo) * (bottom - top)))
            previous = stamp
        if len(path) >= 4:
            canvas.create_line(*path, fill=color, width=1.5)
        if path:
            x, y = path[-2:]
            canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="")
        if source != "default":
            canvas.create_text(left + 6 + source_index * 90, top + 2, text=source, anchor="w", font=("Noto Sans CJK SC", -10), fill=color)
