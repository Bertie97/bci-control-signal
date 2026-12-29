"""Dedicated RM75 keyboard and reach-fence control window."""

from __future__ import annotations

import json
import tkinter as tk
from time import time
from typing import Any

from bci_control_signal.keyboard.arm_telemetry import TelemetrySource, TelemetryWindow
from bci_control_signal.keyboard.arm_workspace import WorkspaceSource, draw_section
from bci_control_signal.keyboard.language import LanguageState, bind_text
from bci_control_signal.keyboard.state import SignalEvent, SignalState
from bci_control_signal.version import VERSION_STRING


def release_external_focus(root, state, publish):
    """Clear held keys when another application (including alarm dialog) takes focus."""
    if root.focus_displayof() is None:
        for event in state.release_all():
            publish(event)


def release_alarm_keys(state, publish, publish_payload, task, now):
    """Always acknowledge release, including when focus loss already cleared keys."""
    for event in state.release_all():
        publish(event)
    publish_payload(
        {"task": task, "signal": "idle", "phase": "stop", "active": [], "timestamp": now}
    )


def run(args: Any, config: dict[str, Any], outlet: Any) -> None:
    """Run the arm-only control surface without drone telemetry controls."""
    state = SignalState(config["mappings"], clock=time)
    from tkinter import ttk

    from bci_control_signal.actions.theme import configure_theme
    from bci_control_signal.branding import horizontal_brand

    from bci_control_signal.ui_font import ui_root

    root = ui_root()
    configure_theme(root)
    # Scale the pixel-sized controls against the intended 1180x900 layout.
    # Using both dimensions prevents a wide, short display from producing
    # oversized text or a narrow, tall display from producing tiny text.
    screen_width = root.winfo_screenwidth()
    screen_height = root.winfo_screenheight()
    screen_scale = max(0.82, min(1.25, min(screen_width / 1180, screen_height / 900)))
    root.tk.call("tk", "scaling", (96 / 72) * screen_scale)

    text_scale = screen_scale * 0.82

    def ui_font(size: int, weight: str = "normal") -> tuple[str, int, str]:
        return ("Noto Sans CJK SC", -max(8, round(size * text_scale)), weight)

    language = LanguageState("zh" if getattr(args, "lang", "ch") == "ch" else "en")
    from bci_control_signal.actions.theme import BG

    bg, surface, ink, muted, accent = BG, "#ffffff", "#17212b", "#66727f", "#167d8d"
    border, accent_soft = "#d5dde4", "#e1f0f1"
    root.title("RM75 Keyboard Controller v" + VERSION_STRING)
    root.configure(background=bg)
    root.geometry(f"1180x{min(1180, root.winfo_screenheight() - 60)}")
    root.minsize(1120, min(1040, root.winfo_screenheight() - 60))
    root.option_add("*Font", "{Noto Sans CJK SC} -12")
    root.option_add("*Foreground", ink)
    shell = tk.Frame(root, background=bg, padx=24, pady=18)
    shell.pack(fill="both", expand=True)
    header = tk.Frame(shell, background=bg)
    header.pack(fill="x", pady=(0, 14))
    horizontal_brand(header, background=bg).pack(side="left", padx=(0, 12))
    title = tk.Label(header, background=bg, font=ui_font(26, "bold"))
    title.pack(side="left")
    bind_text(language, title, "RM75 键盘控制器", "RM75 Keyboard Controller")
    version = tk.Label(
        header, text="v" + VERSION_STRING, background=bg, foreground=muted, font=ui_font(11)
    )
    version.pack(side="left", padx=(12, 0), pady=(8, 0))
    language_button = ttk.Button(
        header, command=language.toggle, style="Canvas.Action.TButton", width=5
    )
    language.add_listener(
        lambda lang: language_button.configure(text="EN" if lang == "zh" else "中文")
    )
    language_button.pack(side="right")

    def card(parent: tk.Widget) -> tk.Frame:
        panel = tk.Canvas(parent, background=bg, highlightthickness=0, height=100)
        body = tk.Frame(panel, background=surface, padx=20, pady=18)
        window = panel.create_window(0, 0, window=body, anchor="nw")

        def layout(event: tk.Event) -> None:
            w, h, r = event.width - 1, event.height - 1, 12
            panel.delete("border")
            panel.create_polygon(
                r,
                1,
                w - r,
                1,
                w,
                1,
                w,
                r,
                w,
                h - r,
                w,
                h,
                w - r,
                h,
                r,
                h,
                1,
                h,
                1,
                h - r,
                1,
                r,
                1,
                1,
                smooth=True,
                fill=surface,
                outline=border,
                tags="border",
            )
            panel.tag_lower("border")
            panel.coords(window, 20, 20)
            panel.itemconfigure(window, width=max(1, w - 40), height=max(1, h - 40))

        panel.bind("<Configure>", layout)
        body.panel = panel
        return body

    # Keep the two main cards as a fixed, non-scrolling row. The only scrolling
    # viewport is nested inside the keyboard-controls card below.
    content_view = tk.Frame(shell, background=bg)
    content_view.pack(fill="both", expand=True)
    content = tk.Frame(content_view, background=bg)
    content.pack(fill="both", expand=True)
    content.columnconfigure(0, weight=1)
    content.columnconfigure(1, weight=1)
    content.rowconfigure(0, weight=1)
    reach = card(content)
    reach.panel.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
    controls = card(content)
    controls.panel.grid(row=0, column=1, sticky="nsew", padx=(8, 0))

    # Keep scrolling local to the keyboard-controls card. The reach card and
    # the rest of the main window remain fixed while this inner viewport grows
    # to the card's available height and scrolls only when its content spills.
    controls_view = tk.Frame(controls, background=surface)
    controls_view.pack(fill="both", expand=True)
    controls_canvas = tk.Canvas(controls_view, background=surface, highlightthickness=0)
    controls_scrollbar = ttk.Scrollbar(
        controls_view, orient="vertical", command=controls_canvas.yview
    )
    controls_canvas.configure(yscrollcommand=controls_scrollbar.set)
    controls_scrollbar.pack(side="right", fill="y")
    controls_canvas.pack(side="left", fill="both", expand=True)
    controls_content = tk.Frame(controls_canvas, background=surface)
    controls_window = controls_canvas.create_window((0, 0), window=controls_content, anchor="nw")

    def resize_controls(event):
        controls_canvas.itemconfigure(
            controls_window,
            width=event.width,
            height=max(event.height, controls_content.winfo_reqheight()),
        )
        controls_canvas.configure(scrollregion=controls_canvas.bbox("all"))

    controls_content.bind(
        "<Configure>",
        lambda _event: controls_canvas.configure(scrollregion=controls_canvas.bbox("all")),
    )
    controls_canvas.bind("<Configure>", resize_controls)
    def scroll_controls(event):
        # MouseWheel is delivered to the child under the pointer, so route
        # wheel/touchpad events from any descendant back to this canvas.
        widget_path = str(event.widget)
        canvas_path = str(controls_canvas)
        if not widget_path.startswith(canvas_path):
            return
        delta = event.delta
        steps = -max(1, round(abs(delta) / 120)) if delta else 0
        controls_canvas.yview_scroll(steps if delta > 0 else -steps, "units")
        return "break"

    def scroll_controls_button(event, amount):
        if str(event.widget).startswith(str(controls_canvas)):
            controls_canvas.yview_scroll(amount, "units")
            return "break"

    root.bind_all("<MouseWheel>", scroll_controls, add="+")
    root.bind_all("<Button-4>", lambda event: scroll_controls_button(event, -1), add="+")
    root.bind_all("<Button-5>", lambda event: scroll_controls_button(event, 1), add="+")

    def label(parent: tk.Widget, zh: str, en: str, **kwargs: Any) -> tk.Label:
        widget = tk.Label(parent, background=surface, anchor="w", **kwargs)
        bind_text(language, widget, zh, en)
        widget.pack(fill="x", pady=(0, 10))
        return widget

    label(reach, "末端安全间隙", "End-effector safety gap", font=ui_font(18, "bold"))
    label(
        reach, "可达域截面与边界间隙", "Workspace section and boundary clearance", foreground=muted
    )
    canvas = tk.Canvas(reach, width=420, height=280, background=surface, highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    gap_panel = ttk.Frame(reach, style="Gap.Action.TFrame", padding=12)
    gap_panel.pack(fill="x", pady=(10, 8))
    gap_label = tk.Label(
        gap_panel,
        background=accent_soft,
        foreground=accent,
        font=ui_font(19, "bold"),
        pady=10,
    )
    gap_label.pack(fill="x")
    label(
        reach,
        "通过下方滑块调整边界间隙。",
        "Use the slider below to adjust clearance.",
        foreground=muted,
        wraplength=380,
    )
    label(controls_content, "键盘操作", "Keyboard controls", font=ui_font(18, "bold"))
    label(
        controls_content,
        "聚焦窗口后按住按键，松开停止该方向",
        "Focus this window; hold to move, release to stop",
        foreground=muted,
        wraplength=360,
    )
    for keys, zh, en in [
        ("W / S", "前进 / 后退", "Forward / backward"),
        ("A / D", "向左 / 向右", "Left / right"),
        ("↑ / ↓", "上升 / 下降", "Ascend / descend"),
        ("← / →", "偏航向左 / 向右", "Yaw left / right"),
        ("Q / E", "俯仰向上 / 向下", "Pitch up / down"),
        ("R / T", "夹爪张开 / 合拢", "Gripper open / close"),
    ]:
        row = ttk.Frame(controls_content, style="Key.Action.TFrame", padding=(10, 7))
        row.pack(fill="x", pady=4)
        tk.Label(
            row,
            text=keys,
            background="#f5f8fa",
            foreground=accent,
            font=ui_font(16, "bold"),
            width=8,
            anchor="w",
        ).pack(side="left")
        text = tk.Label(row, background="#f5f8fa")
        text.pack(side="left")
        bind_text(language, text, zh, en)
    label(
        controls_content,
        "按住 R 张开 / T 合拢 · 满速10000/s，随速度调节",
        "R open / T close · 100% = 10000/s; speed-scaled",
        foreground=muted,
        wraplength=360,
    )
    transport_choice = tk.StringVar(value="SDK")
    switching = False
    switch_stamp = 0.0
    speed_percent = tk.DoubleVar(value=20.0)
    speed_label = tk.Label(controls_content, background=surface, anchor="w", wraplength=360)
    speed_label.pack(fill="x", pady=(14, 0))
    footer = card(shell)

    # Include the card's 20px inset on each side in its requested height.
    def fit_footer(_event=None):
        footer.panel.configure(height=footer.winfo_reqheight() + 40)

    footer.bind("<Configure>", fit_footer)
    footer.after_idle(fit_footer)
    footer.panel.pack(fill="x", pady=(16, 0))
    transport_panel = tk.Frame(footer, background=surface)
    transport_panel.pack(side="right", padx=(20, 0))
    status = tk.Label(footer, background=surface, foreground=accent, anchor="w")
    status.pack(fill="x")
    label(
        footer,
        "BCI Arm Control · LSL 发布端；接收端连接状态未知",
        "BCI Arm Control · LSL publisher; receiver connection unknown",
        foreground=muted,
    )

    safe_gap = None
    published_events = 0
    sequence = 0
    source_id = getattr(args, "_source_id", "bci-arm-keyboard")
    last_alive = 0.0
    alarm_blocked = False
    last_alarm_stamp = 0.0
    workspace_source = WorkspaceSource(config["stream_name"], source_id, args.task)
    workspace_status = tk.Label(reach, background=surface, foreground=muted, wraplength=380)
    workspace_status.pack()
    last_workspace = None
    telemetry_source = TelemetrySource(config["stream_name"], source_id, args.task)
    telemetry_window = TelemetryWindow(root, telemetry_source, language)
    traces_button = ttk.Button(header, command=telemetry_window.show, style="Canvas.Action.TButton")
    traces_button.pack(side="right", padx=12)
    bind_text(language, traces_button, "实时曲线 ↗", "Live traces ↗")

    def publish_payload(payload: dict[str, Any]) -> None:
        nonlocal published_events, sequence
        payload["speed_percent"] = speed_percent.get()
        payload.setdefault("source_id", source_id)
        payload.setdefault("sequence", sequence)
        sequence += 1
        outlet.push_sample([json.dumps(payload, separators=(",", ":"))])
        published_events += 1
        refresh_labels()

    def publish(event: SignalEvent) -> None:
        publish_payload(
            {
                "task": args.task,
                "signal": event.signal,
                "action": event.action,
                "phase": event.phase,
                "value": event.value,
                "active": list(state.active),
                "timestamp": event.timestamp,
            }
        )

    def publish_session(phase: str, *, change_gap=False) -> None:
        publish_payload(
            {
                "task": args.task,
                "signal": "control_session",
                "action": "session",
                "phase": phase,
                "active": list(state.active),
                **({'safe_gap': safe_gap} if change_gap else {}),
                "transport": transport_choice.get().lower(),
                "timestamp": time(),
            }
        )

    def refresh_labels() -> None:
        percent = speed_percent.get()
        speed_label.configure(
            text=language.translate(
                f"速度 {percent:.0f}% · {percent:.0f} mm/s · {percent * 0.005:.3f} rad/s",
                f"Speed {percent:.0f}% · {percent:.0f} mm/s · {percent * 0.005:.3f} rad/s",
            )
        )
        status.configure(
            text=language.translate(
                f"● 发布中 · 已发送 {published_events} 个 LSL 事件",
                f"● Publishing · {published_events} LSL events sent",
            )
        )

    def change_speed(value: str) -> None:
        refresh_labels()
        publish_session("update")

    slider_style = {
        "orient": "horizontal",
        "takefocus": False,
        "showvalue": False,
        "length": 340,
        "background": surface,
        "foreground": muted,
        "troughcolor": "#d9eeee",
        "activebackground": accent,
        "highlightthickness": 0,
        "bd": 0,
        "sliderrelief": "flat",
        "sliderlength": 18,
        "width": 14,
    }
    speed_slider = tk.Scale(
        controls_content,
        from_=0,
        to=100,
        resolution=1,
        variable=speed_percent,
        command=change_speed,
        **slider_style,
    )
    speed_slider.pack(fill="x", pady=(4, 0))

    def draw() -> None:
        draw_section(canvas, workspace_source.latest, safe_gap)
        gap_label.configure(text='safe_gap: --' if safe_gap is None else f"safe_gap: {safe_gap * 1000:.1f} mm")
        workspace_status.configure(text=workspace_source.error)

    def change_gap(value: str) -> None:
        nonlocal safe_gap
        if safe_gap is not None and float(value) == round(min(100., safe_gap * 1000), 1):
            return
        safe_gap = float(value) / 1000
        draw()
        publish_session("update", change_gap=True)

    gap_caption = tk.Label(reach, background=surface, foreground=muted, anchor="w")
    gap_caption.pack(fill="x", pady=(2, 0))
    bind_text(language, gap_caption, "边界间隙 / Clearance (mm)", "Boundary clearance (mm)")
    gap_slider = tk.Scale(reach, from_=0, to=100, resolution=0.1, **slider_style)
    gap_slider.configure(state='disabled')
    gap_slider.configure(command=change_gap)
    gap_slider.pack(fill="x", pady=(0, 8))

    from bci_control_signal.keyboard.physical_keys import PhysicalKeyGuard, X11Keys

    # Tk runs via X11 on this host. Query actual key bits before publishing
    # updates: a lost KeyRelease must never turn into fresh motion forever.
    key_reader = X11Keys() if root.tk.call("tk", "windowingsystem") == "x11" else None
    key_guard = PhysicalKeyGuard(state, publish, key_reader) if key_reader else None

    from bci_control_signal.actions.editor import ActionEditor
    from bci_control_signal.actions.runner import ActionRunner

    def publish_atomic(payload):
        publish_payload(dict(payload, task=args.task, timestamp=time()))

    runner = ActionRunner(publish_atomic, telemetry_source)

    def start_action(action):
        if switching:
            raise ValueError("正在切换控制通道，请等待连接确认")
        if alarm_blocked:
            raise ValueError("报警未解除，不能执行流程")
        if speed_percent.get() == 0:
            raise ValueError("速度为0，请先设置非零速度")
        if runner.active:
            raise ValueError("已有流程正在执行，请先取消")
        for item in state.release_all():
            publish(item)
        runner.start_saved(action['id'])

    from bci_control_signal.keyboard.oscillation_switch import OscillationSwitch

    def toggle_oscillation():
        if runner.oscillating:
            runner.cancel("正余弦往返已关闭")
            oscillation_switch.set_state("off")
            return
        try:
            if switching or alarm_blocked:
                raise ValueError("接收端未就绪或存在报警")
            if speed_percent.get() == 0:
                raise ValueError("速度为0，请先设置非零速度")
            if runner.active:
                raise ValueError("已有流程执行中；请先取消")
            for item in state.release_all():
                publish(item)
            runner.start_oscillation()
            oscillation_switch.set_state("pending" if runner.oscillating else "off")
        except ValueError as exc:
            editor.error(exc)

    oscillation_switch = OscillationSwitch(shell, language, toggle_oscillation)
    # ``content_view`` is the shell-level pack-managed viewport.
    oscillation_switch.pack(fill="x", before=content_view, pady=(0, 10))

    editor = ActionEditor(root, telemetry_source, runner, start_action, language=language)
    library_button = ttk.Button(
        header, text="动作库 ↗", command=editor.show, style="Canvas.Action.TButton"
    )
    bind_text(language, library_button, "动作库 ↗", "Action library ↗")
    library_button.pack(side="right", padx=8)
    action_status = tk.Label(shell, text="动作流程：空闲", background=bg, foreground=ink)
    action_status.pack(fill="x")
    library_keys = set()
    gripper_keys = set()
    from bci_control_signal.actions.widgets import RoundedCombobox

    label(transport_panel, "控制通道", "Control transport",
          font=ui_font(17, "bold"))
    transport_box = RoundedCombobox(
        transport_panel, textvariable=transport_choice, values=("SDK", "RS485"),
        state="readonly", style="Action.TCombobox", width=16,
    )
    transport_box.pack(fill="x", pady=(0, 8))
    status_card = card(shell)
    status_card.panel.pack(side="bottom", fill="x", pady=(8, 0))
    # Reserve a footer before the expanding control surface takes remaining height.
    status_card.panel.pack_configure(before=content_view)
    connection_status = tk.Label(status_card, background=surface, foreground=muted,
                                 anchor="w", justify="left", wraplength=1000)
    connection_status.pack(fill="x")
    command_status = tk.Label(status_card, background=surface, foreground="#a34e21",
                              anchor="w", justify="left", wraplength=1000)
    command_status.pack(fill="x", pady=(4, 0))
    def fit_status(_event=None):
        width = max(300, status_card.panel.winfo_width() - 90)
        connection_status.configure(wraplength=width)
        command_status.configure(wraplength=width)
        status_card.panel.configure(height=status_card.winfo_reqheight() + 40)
    status_card.bind("<Configure>", fit_status)


    def change_transport(_event=None):
        nonlocal switching, switch_stamp
        runner.cancel("控制通道切换")
        release_alarm_keys(state, publish, publish_payload, args.task, time())
        switching, switch_stamp = True, time()
        publish_session("update")
        root.focus_set()

    transport_box.bind("<<ComboboxSelected>>", change_transport)


    def press(event: tk.Event) -> None:
        if event.keysym == "Escape":
            close()
            return
        if event.keysym == "space":
            runner.cancel("操作员取消")
            release_alarm_keys(state, publish, publish_payload, args.task, time())
            return
        if alarm_blocked or switching:
            return
        key = state.normalize_key(event.keysym)
        if key in ("r", "t"):
            if event.keycode in gripper_keys:
                return
            if key_reader and event.keycode not in key_reader.down():
                return
            gripper_keys.add(event.keycode)
            runner.cancel("夹爪手动指令")
            release_alarm_keys(state, publish, publish_payload, args.task, time())
            if key_guard:
                key_guard.press(key, event.keycode)
            else:
                emitted = state.key_down(key)
                if emitted:
                    publish(emitted)
            connection_status.configure(text=language.translate(
                "夹爪指令已发布，等待接收端应答", "Gripper request published; awaiting receiver"))
            return
        action = editor.binding(event.keysym)
        if action:
            if event.keycode in library_keys:
                return
            if key_reader and event.keycode not in key_reader.down():
                return
            library_keys.add(event.keycode)
            try:
                start_action(action)
            except ValueError as exc:
                editor.error(exc)
            return
        if state.normalize_key(event.keysym) in state.mapping:
            if any(a in ("gripper_open", "gripper_close") for a in state.active):
                release_alarm_keys(state, publish, publish_payload, args.task, time())
            runner.cancel("手动控制接管，流程已取消")
        if key_guard:
            key_guard.press(event.keysym, event.keycode)
            return
        emitted = state.key_down(event.keysym)
        if emitted is not None:
            publish(emitted)

    def release(event: tk.Event) -> None:
        if key_reader is None or event.keycode not in key_reader.down():
            library_keys.discard(event.keycode)
            gripper_keys.discard(event.keycode)
        if key_guard:
            # X11 autorepeat emits synthetic release/press pairs. The actual
            # key bitmap distinguishes these from a physical release.
            key_guard.reconcile()
            return
        emitted = state.key_up(event.keysym)
        if emitted is not None:
            publish(emitted)

    def release_on_focus_loss() -> None:
        # Focus may move between this app's two windows; only external loss stops.
        release_external_focus(root, state, publish)
        if root.focus_displayof() is None:
            runner.cancel("窗口失焦，流程已取消")
            library_keys.clear()

    def focus_out(event: tk.Event) -> None:
        root.after_idle(release_on_focus_loss)

    def tick() -> None:
        nonlocal safe_gap
        nonlocal last_alive, last_workspace, alarm_blocked, last_alarm_stamp, switching
        now = time()
        control = getattr(telemetry_source, "control_status", None)
        if control and now - control["timestamp"] < 1.0:
            if (control["transport"] == transport_choice.get().lower()
                    and control["status"] == "ready" and control["timestamp"] > switch_stamp):
                switching = False
            connection_status.configure(
                text=f'{control["transport"].upper()} · {brief_status(control["message"])}'
            )
        else:
            connection_status.configure(text=language.translate(
                "等待接收端确认", "Waiting for receiver"))
        notice = brief_status((control or {}).get("command_notice", ""))
        command_status.configure(text=(language.translate("最近提示：", "Last notice: ") + notice)
                                 if notice else "")
        fit_status()
        alarm = telemetry_source.alarm_snapshot()
        if alarm is not None and alarm["timestamp"] > last_alarm_stamp:
            last_alarm_stamp = alarm["timestamp"]
            alarm_blocked = alarm["active"]
            if alarm_blocked:
                runner.cancel("控制器报警，流程已取消")
                release_alarm_keys(state, publish, publish_payload, args.task, now)
        if workspace_source.latest is not last_workspace:
            last_workspace = workspace_source.latest
            gap_slider.configure(state='normal' if last_workspace is not None else 'disabled')
            if last_workspace is not None:
                safe_gap = last_workspace[3]
                gap_slider.set(safe_gap * 1000)
            draw()
        workspace_status.configure(text=workspace_source.error)
        if now - last_alive >= 0.5:
            publish_session("alive")
            last_alive = now
        if key_guard:
            key_guard.reconcile()
        if key_reader:
            library_keys.intersection_update(key_reader.down())
            gripper_keys.intersection_update(key_reader.down())
        if runner.oscillating and speed_percent.get() == 0:
            runner.cancel("速度为0，往返已取消")
        runner.tick()
        result = telemetry_source.atomic_snapshot(runner.request_id) if runner.oscillating else None
        oscillation_switch.set_state(
            "running" if result and result["status"] == "running"
            else "pending" if runner.oscillating else "off"
        )
        editor.status.set(editor.tr(runner.status))
        action_status.configure(
            text=language.translate("动作流程：", "Workflow: ") + editor.tr(runner.status)
        )
        if not runner.active:
            for event in state.updates():
                publish(event)
        root.after(max(1, int(args.interval * 1000)), tick)

    def close() -> None:
        runner.cancel("键盘关闭")
        for event in state.release_all():
            publish(event)
        publish_session("stop")
        if key_reader:
            key_reader.close()
        workspace_source.close()
        telemetry_source.close()
        telemetry_window.close()
        root.destroy()

    canvas.bind("<Configure>", lambda _: draw())
    telemetry_window.window.bind("<KeyPress>", press)
    telemetry_window.window.bind("<KeyRelease>", release)
    editor.window.bind("<FocusOut>", focus_out)
    root.bind("<FocusOut>", focus_out)
    telemetry_window.window.bind("<FocusOut>", focus_out)
    root.bind("<KeyPress>", press)
    root.bind("<KeyRelease>", release)
    root.protocol("WM_DELETE_WINDOW", close)
    root.focus_force()
    language.add_listener(lambda _: (refresh_labels(), draw()))
    publish_session("start")
    root.after(0, tick)
    root.mainloop()


def brief_status(message):
    """Keep receiver diagnostics readable without exposing a traceback in the UI."""
    text = " ".join(str(message).split())
    reasons = (
        ("no matching response", "RS485应答超时 / RS485 response timeout"),
        ("stale or future sample", "输入已过期或时间异常 / Input expired or clock mismatch"),
        ("competing source", "控制来源冲突 / Conflicting control source"),
        ("out of order", "指令顺序无效 / Out-of-order command"),
        ("invalid gripper control packet", "夹爪与移动指令冲突 / Conflicting gripper input"),
        ("RS485 link failed", "RS485连接失效，等待重连 / Reconnecting RS485"),
    )
    for key, summary in reasons:
        if key in text:
            return "未执行 / Not executed: " + summary
    return text if len(text) <= 160 else text[:157] + "…"
