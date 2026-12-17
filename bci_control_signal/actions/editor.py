"""Action editor. Library ownership and serial orchestration live in sim."""

import copy
import math
import tkinter as tk
import uuid
from tkinter import ttk

from bci_control_signal.branding import horizontal_brand
from bci_control_signal.keyboard.language import LanguageState

from .catalog import DEFAULT_PATH, load, save, validate_catalog, validate_step
from .i18n import canonical, translate
from .theme import BORDER, INK, SELECTED, SURFACE, apply_styles, configure_theme, dialog
from .widgets import RoundedCombobox

KINDS = {"关节角度": "joint_angle", "空间位姿": "pose"}
MODES = {
    "变更为": "set",
    "增加": "increase",
    "减少": "decrease",
    "直线移动到": "absolute",
    "相对位移": "relative",
}


def current_values(sample, kind, target):
    """Capture measured state; joint frames are FK from measured joint angles."""
    j = None if target == "end" else int(target[1:]) - 1
    if kind == "joint_angle":
        if j is None:
            raise ValueError("末端没有单独关节角")
        return [sample["joint_deg"][j]]
    pose = sample["pose"] if j is None else sample["joint_poses"][j]
    if len(pose) != 6 or not all(math.isfinite(v) for v in pose):
        raise ValueError("实测位姿无效")
    return [v * 1000 for v in pose[:3]] + [math.degrees(v) for v in pose[3:]] + ([sample['joint_deg'][6]] if target == 'end' else [])


class ActionEditor:
    def __init__(self, parent, telemetry, runner, start_action, path=DEFAULT_PATH, language=None):
        self.language = language or LanguageState()
        self.telemetry, self.runner, self.start_action = telemetry, runner, start_action
        self.path = path
        self.data = load(path)
        self.steps, self.selected_id = [], None
        self.window = tk.Toplevel(parent)
        self.window.title("机械臂 · 动作库")
        configure_theme(self.window)
        self.window.geometry("1280x960")
        self.window.minsize(1200, 900)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", lambda _e: runner.cancel("操作员取消"))
        self.window.columnconfigure(1, weight=1)
        self.window.rowconfigure(1, weight=1)
        header = ttk.Frame(self.window, padding=(20, 18), style="Canvas.Action.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(header, text="动作库", style="Title.Action.TLabel").pack(side="left")
        horizontal_brand(header, background="#e7f3f4").pack(side="left", padx=16)
        self.status = tk.StringVar(value="空闲")
        ttk.Label(header, textvariable=self.status, style="Canvas.Action.TLabel").pack(
            side="left", padx=20
        )
        ttk.Button(
            header,
            text="停止 / 取消流程 (Esc)",
            style="Canvas.Danger.Action.TButton",
            command=lambda: runner.cancel("操作员取消"),
        ).pack(side="right")
        ttk.Button(
            header, text="执行当前流程", style="Canvas.Primary.Action.TButton", command=self.execute
        ).pack(side="right", padx=8)
        side = ttk.Frame(self.window, padding=16, style="Card.Action.TFrame")
        side.grid(row=1, column=0, sticky="ns", padx=(20, 12))
        ttk.Label(side, text="我的动作", style="Section.Action.TLabel").pack(anchor="w")
        ttk.Label(side, text="选择动作，编辑执行顺序", style="Muted.Action.TLabel").pack(
            anchor="w", pady=(6, 16)
        )
        self.listbox = tk.Listbox(
            side,
            width=19,
            exportselection=False,
            background=SURFACE,
            foreground=INK,
            selectbackground=SELECTED,
            selectforeground=INK,
            relief="flat",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=BORDER,
            activestyle="none",
            font=("Noto Sans CJK SC", -17),
            selectborderwidth=0,
        )
        self.listbox.pack(fill="both", expand=True)
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self.load_selected())
        ttk.Button(side, text="新建动作", command=self.new_action).pack(fill="x", pady=5)
        ttk.Button(side, text="删除选中动作", command=self.delete_action).pack(fill="x")
        main = ttk.Frame(self.window, padding=16, style="Card.Action.TFrame")
        main.grid(row=1, column=1, sticky="nsew", padx=(0, 20))
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)
        meta = ttk.Frame(main)
        meta.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.name, self.key = tk.StringVar(), tk.StringVar()
        ttk.Label(meta, text="名称").pack(side="left")
        ttk.Entry(meta, textvariable=self.name, width=20).pack(side="left", padx=6)
        ttk.Label(meta, text="快捷键（可留空）").pack(side="left")
        ttk.Entry(meta, textvariable=self.key, width=6).pack(side="left", padx=6)
        ttk.Button(
            meta, text="保存动作库", style="Primary.Action.TButton", command=self.save_action
        ).pack(side="right")
        table = ttk.Frame(main)
        table.grid(row=1, column=0, sticky="nsew")
        self.tree = ttk.Treeview(
            table,
            columns=("n", "target", "mode", "value"),
            show="headings",
            height=10,
            selectmode="browse",
        )
        for col, label, width in [
            ("n", "顺序", 60),
            ("target", "对象", 120),
            ("mode", "操作", 155),
            ("value", "目标 / 变化量", 280),
        ]:
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=width, stretch=col == "value")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.load_step())
        order = ttk.Frame(main)
        order.grid(row=2, column=0, sticky="ew", pady=6)
        for label, callback in [
            ("上移", lambda: self.move(-1)),
            ("下移", lambda: self.move(1)),
            ("删除指令", self.delete_step),
        ]:
            ttk.Button(order, text=label, command=callback).pack(side="left", padx=3)
        edit = ttk.Frame(main, padding=16, style="Card.Action.TFrame")
        ttk.Label(edit, text="指令编辑", style="Section.Action.TLabel").pack(
            anchor="w", pady=(0, 8)
        )
        edit.grid(row=3, column=0, sticky="ew")
        self.kind = tk.StringVar(value="关节角度")
        self.target = tk.StringVar(value="J1")
        self.mode = tk.StringVar(value="变更为")
        selectors = ttk.Frame(edit)
        selectors.pack(fill="x", pady=4)
        for label, var, vals in [
            ("类型", self.kind, list(KINDS)),
            ("对象", self.target, [f"J{i}" for i in range(1, 8)]),
            ("操作", self.mode, ["变更为", "增加", "减少"]),
        ]:
            ttk.Label(selectors, text=label).pack(side="left")
            box = RoundedCombobox(
                selectors, textvariable=var, values=vals, state="readonly", width=14
            )
            box.pack(side="left", padx=(4, 12))
            if label == "类型":
                self.kind_box = box
                box.bind("<<ComboboxSelected>>", lambda _e: self.refresh_fields())
            if label == "对象":
                self.target_box = box
            if label == "操作":
                self.mode_box = box
                box.bind("<<ComboboxSelected>>", lambda _e: self.refresh_capture())
        fields = ttk.Frame(edit)
        fields.pack(fill="x", pady=8)
        self.values = [tk.StringVar(value="0") for _ in range(6)]
        self.labels, self.entries = [], []
        for i, var in enumerate(self.values):
            label = ttk.Label(fields)
            label.grid(row=0, column=i, sticky="w")
            entry = ttk.Entry(fields, textvariable=var, width=7)
            entry.grid(row=1, column=i, padx=(0, 6), pady=4)
            self.labels.append(label)
            self.entries.append(entry)
        self.capture = ttk.Button(fields, text="获取当前", command=self.fill_current)
        self.capture.grid(row=1, column=6, padx=6)
        rates = ttk.Frame(edit)
        rates.pack(fill="x", pady=6)
        self.speed, self.angular, self.timeout = (tk.StringVar(value=v) for v in ("20", "10", "60"))
        for label, var in [
            ("线速度上限 mm/s", self.speed),
            ("角速度上限 °/s", self.angular),
            ("超时 s", self.timeout),
        ]:
            ttk.Label(rates, text=label).pack(side="left")
            ttk.Entry(rates, textvariable=var, width=6).pack(side="left", padx=(4, 12))
        buttons = ttk.Frame(edit)
        buttons.pack(fill="x", pady=4)
        ttk.Button(
            buttons,
            text="追加指令",
            style="Primary.Action.TButton",
            command=lambda: self.store_step(False),
        ).pack(side="left")
        ttk.Button(buttons, text="更新选中指令", command=lambda: self.store_step(True)).pack(
            side="left", padx=8
        )
        ttk.Label(
            main,
            wraplength=850,
            style="Muted.Action.TLabel",
            text=(
                "基座坐标系 · XYZ：毫米 · Rx/Ry/Rz：XYZ欧拉角（度）。\n"
                "关节位姿指运动后子连杆坐标系；“获取当前”使用实测关节角正解，末端使用实测法兰位姿。\n"
                "相对位移在步骤开始时计算一次；相对旋转按基座轴组合。\n"
                "流程按下触发，松键不取消；Esc/停止取消。"
            ),
        ).grid(row=4, column=0, sticky="w", pady=12)
        ttk.Label(
            self.window, text=f"配置保存：{path}", wraplength=1150, style="Canvas.Action.TLabel"
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=12, pady=8)
        apply_styles(self.window)
        self.refresh_actions()
        self.refresh_fields()
        self._texts = []

        def collect(widget):
            if isinstance(widget, (ttk.Label, ttk.Button)) and widget.cget("text"):
                self._texts.append((widget, widget.cget("text")))
            for child in widget.winfo_children():
                collect(child)

        collect(self.window)
        self.language.add_listener(self.update_language)
        self.window.withdraw()

    def tr(self, text):
        return translate(text, self.language.language)

    def update_language(self, _language):
        self.window.title(self.tr("机械臂 · 动作库"))
        for widget, text in self._texts:
            widget.configure(text=self.tr(text))
        # Translate presentation only; preserve the draft and selected step.
        for box, var in (
            (self.kind_box, self.kind),
            (self.target_box, self.target),
            (self.mode_box, self.mode),
        ):
            box.close_popup()
            box.configure(values=[self.tr(canonical(v)) for v in box.cget("values")])
            var.set(self.tr(canonical(var.get())))
        self.refresh_fields()
        for col, text in (
            ("n", "顺序"),
            ("target", "对象"),
            ("mode", "操作"),
            ("value", "目标 / 变化量"),
        ):
            self.tree.heading(col, text=self.tr(text))
        for iid in self.tree.get_children():
            values = list(self.tree.item(iid, "values"))
            values[1:3] = [self.tr(canonical(v)) for v in values[1:3]]
            self.tree.item(iid, values=values)
        self.status.set(self.tr(self.runner.status))

    def show(self):
        self.window.deiconify()
        self.window.lift()

    def hide(self):
        self.runner.cancel("动作库窗口关闭，流程已取消")
        self.window.withdraw()

    def error(self, exc):
        dialog(self.window, self.tr("动作库"), self.tr(str(exc)), language=self.language.language)

    def refresh_capture(self):
        relative = canonical(self.mode.get()) == "相对位移"
        self.capture.configure(
            text=self.tr("重置" if relative else "获取当前"),
            state="normal"
            if canonical(self.mode.get()) in ("变更为", "直线移动到", "相对位移")
            else "disabled",
        )

    def refresh_fields(self):
        pose = canonical(self.kind.get()) == "空间位姿"
        targets = [f"J{i}" for i in range(1, 8)] + (["末端"] if pose else [])
        self.target_box.configure(values=[self.tr(t) for t in targets])
        if canonical(self.target.get()) not in targets:
            self.target.set(self.tr(targets[0]))
        modes = ["直线移动到", "相对位移"] if pose else ["变更为", "增加", "减少"]
        self.mode_box.configure(values=[self.tr(m) for m in modes])
        if canonical(self.mode.get()) not in modes:
            self.mode.set(self.tr(modes[0]))
        for i, label in enumerate(("X mm", "Y mm", "Z mm", "Rx °", "Ry °", "Rz °")):
            self.labels[i].configure(text=label if pose else (self.tr("角度 °") if i == 0 else ""))
            self.entries[i].configure(state="normal" if pose or i == 0 else "disabled")
        self.refresh_capture()

    def selected_step(self):
        selected = self.tree.selection()
        return int(selected[0]) if selected else None

    def refresh_steps(self, selected=None):
        self.tree.delete(*self.tree.get_children())
        for i, step in enumerate(self.steps):
            mode = next(k for k, v in MODES.items() if v == step["mode"])
            value = step.get("value_deg", step.get("pose_mm_deg"))
            text = (
                f"{value:g}°"
                if isinstance(value, (float, int))
                else ", ".join(f"{v:g}" for v in value)
            )
            self.tree.insert(
                "",
                "end",
                iid=str(i),
                values=(
                    i + 1,
                    self.tr("末端") if step["target"] == "end" else step["target"],
                    self.tr(mode),
                    text,
                ),
            )
        if selected is not None:
            self.tree.selection_set(str(selected))

    def load_step(self):
        i = self.selected_step()
        if i is None:
            return
        step = self.steps[i]
        self.kind.set(self.tr(next(k for k, v in KINDS.items() if v == step["kind"])))
        self.target.set(self.tr("末端") if step["target"] == "end" else step["target"])
        self.refresh_fields()
        self.mode.set(self.tr(next(k for k, v in MODES.items() if v == step["mode"])))
        self.refresh_capture()
        vals = [step["value_deg"]] if step["kind"] == "joint_angle" else step["pose_mm_deg"]
        for var, value in zip(self.values, vals, strict=False):
            var.set(f"{value:g}")
        self.speed.set(str(step.get("speed_mm_s", 20)))
        self.angular.set(str(step.get("angular_speed_deg_s", 10)))
        self.timeout.set(str(step.get("timeout_s", 60)))

    def store_step(self, replace):
        try:
            step = dict(
                kind=KINDS[canonical(self.kind.get())],
                mode=MODES[canonical(self.mode.get())],
                target="end"
                if canonical(self.target.get()) == "末端"
                else canonical(self.target.get()),
                speed_mm_s=float(self.speed.get()),
                angular_speed_deg_s=float(self.angular.get()),
                timeout_s=float(self.timeout.get()),
            )
            if step["kind"] == "joint_angle":
                step["value_deg"] = float(self.values[0].get())
            else:
                step["pose_mm_deg"] = [float(v.get()) for v in self.values]
            step = validate_step(step)
            i = self.selected_step() if replace else None
            if replace and i is None:
                raise ValueError("请先选中待更新指令")
            if i is None:
                i = len(self.steps)
                self.steps.append(step)
            else:
                self.steps[i] = step
            self.refresh_steps(i)
        except (ValueError, KeyError) as exc:
            self.error(exc)

    def fill_current(self):
        if canonical(self.mode.get()) == "相对位移":
            for value in self.values:
                value.set("0")
            return
        try:
            if canonical(self.mode.get()) not in ("变更为", "直线移动到"):
                return
            sample = self.telemetry.current_state()
            target = (
                "end" if canonical(self.target.get()) == "末端" else canonical(self.target.get())
            )
            values = current_values(sample, KINDS[canonical(self.kind.get())], target)
            for var, value in zip(self.values, values, strict=False):
                var.set(f"{value:.6f}")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            self.error(f"无法获取当前状态：{exc}")

    def move(self, delta):
        i = self.selected_step()
        if i is not None and 0 <= i + delta < len(self.steps):
            self.steps[i], self.steps[i + delta] = self.steps[i + delta], self.steps[i]
            self.refresh_steps(i + delta)

    def delete_step(self):
        i = self.selected_step()
        if i is not None:
            self.steps.pop(i)
            self.refresh_steps()

    def refresh_actions(self):
        self.listbox.delete(0, "end")
        for action in self.data["actions"]:
            suffix = f"  [{action['key']}]" if action.get("key") else ""
            self.listbox.insert("end", action["name"] + suffix)

    def new_action(self):
        self.selected_id, self.steps = None, []
        self.name.set("")
        self.key.set("")
        self.listbox.selection_clear(0, "end")
        self.refresh_steps()

    def load_selected(self):
        selected = self.listbox.curselection()
        if selected:
            a = self.data["actions"][selected[0]]
            self.selected_id = a["id"]
            self.name.set(a["name"])
            self.key.set(a.get("key", ""))
            self.steps = copy.deepcopy(a["steps"])
            self.refresh_steps()

    def draft(self):
        action = dict(
            id=self.selected_id or str(uuid.uuid4()),
            name=self.name.get().strip(),
            key=self.key.get().strip().lower(),
            steps=copy.deepcopy(self.steps),
        )
        validate_catalog({"schema_version": 1, "actions": [action]})
        return action

    def save_action(self):
        try:
            action = self.draft()
            candidate = copy.deepcopy(self.data)
            candidate["actions"] = [a for a in candidate["actions"] if a["id"] != action["id"]]
            candidate["actions"].append(action)
            save(candidate, self.path)
            self.data, self.selected_id = candidate, action["id"]
            self.refresh_actions()
        except (ValueError, OSError) as exc:
            self.error(exc)

    def delete_action(self):
        if self.selected_id and dialog(
            self.window,
            self.tr("删除动作"),
            self.tr("删除选中动作？"),
            confirm=True,
            language=self.language.language,
        ):
            candidate = copy.deepcopy(self.data)
            candidate["actions"] = [a for a in candidate["actions"] if a["id"] != self.selected_id]
            try:
                save(candidate, self.path)
                self.data = candidate
                self.new_action()
                self.refresh_actions()
            except (ValueError, OSError) as exc:
                self.error(exc)

    def execute(self):
        try:
            action = self.draft()
            if action not in self.data['actions']:
                raise ValueError('请先保存动作，再执行')
            self.start_action(action)
        except ValueError as exc:
            self.error(exc)

    def binding(self, key):
        return next((a for a in self.data["actions"] if a.get("key") == key.lower()), None)
