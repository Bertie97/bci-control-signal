"""One in-flight synchronized group; advance only after receiver confirms stop."""

import copy
import time
import uuid

from .catalog import execution_groups


class ActionRunner:
    def __init__(self, publish, telemetry, clock=time.monotonic):
        self.publish, self.telemetry, self.clock = publish, telemetry, clock
        self.steps = []
        self.index = 0
        self.request_id = None
        self.status = "空闲"
        self.next_send = 0.0
        self.sent_at = 0.0
        self.acknowledged = False

    @property
    def active(self):
        return self.request_id is not None

    def start(self, action):
        if self.active:
            raise ValueError("已有流程执行中；请先取消")
        groups = execution_groups(action["steps"])
        steps = []
        for group in groups:
            if len(group) == 1 and group[0].get("wrist_deg") is None:
                steps.append(group[0])
            else:
                steps.append({"kind": "coordinated", "steps": group,
                              "timeout_s": min(s.get("timeout_s", 60) for s in group)})
        if not steps:
            raise ValueError("动作没有指令")
        sample = self.telemetry.current_state()
        if "joint_poses" not in sample or "pose" not in sample:
            raise ValueError("需要新版桥接的完整位姿遥测")
        self.authority_epoch = sample.get('authority_epoch')
        self.steps, self.index = copy.deepcopy(steps), 0
        self._next()

    @property
    def oscillating(self):
        return self.active and self.steps[self.index]["kind"] == "joint_oscillation"

    def start_oscillation(self):
        if self.active:
            raise ValueError("已有流程执行中；请先取消")
        self.authority_epoch = self.telemetry.current_state().get('authority_epoch')
        self.steps = [{"kind": "joint_oscillation", "target": "end",
                       "mode": "harmonic", "timeout_s": 60}]
        self.index = 0
        self._next()

    def _send(self, command):
        payload = {
            "signal": "atomic",
            "protocol_version": 1,
            "phase": "update",
            "active": [],
            "command": command,
            "request_id": self.request_id,
        }
        if command == "start":
            payload["primitive"] = self.steps[self.index]
        self.publish(payload)

    def _next(self):
        self.request_id = str(uuid.uuid4())
        self.sent_at = self.clock()
        self.acknowledged = False
        self.next_send = 0
        self.status = f"执行 {self.index + 1}/{len(self.steps)}"
        self.tick()

    def cancel(self, reason="已取消"):
        if self.active:
            self._send("cancel")
        self.request_id = None
        self.steps = []
        self.status = reason

    def tick(self):
        if not self.active:
            return
        now = self.clock()
        try:
            sample = self.telemetry.current_state()
            if sample.get('authority_epoch') != self.authority_epoch:
                self.cancel('控制来源切换，已取消；不会自动恢复')
                return
        except ValueError:
            self.cancel("状态失联，已取消；不会自动恢复")
            return
        result = self.telemetry.atomic_snapshot(self.request_id)
        if result:
            self.acknowledged = True
            status = result["status"]
            if status in ("succeeded", "timed_out"):
                self.index += 1
                if self.index == len(self.steps):
                    self.request_id = None
                    self.status = "全部完成"
                else:
                    self._next()
                return
            if status in ("failed", "cancelled", "rejected"):
                self.cancel(result.get("message") or status)
                return
            self.status = f"{self.index + 1}/{len(self.steps)} · {status}"
        continuous = self.oscillating and result and result["status"] == "running"
        if not continuous and now - self.sent_at > self.steps[self.index].get("timeout_s", 60) + 4:
            self.cancel("步骤超时，已取消")
            return
        if not self.acknowledged and now - self.sent_at > 2:
            self.cancel("未收到原子指令确认，已取消")
            return
        if now >= self.next_send:
            self._send("keepalive" if self.acknowledged else "start")
            self.next_send = now + 0.05
