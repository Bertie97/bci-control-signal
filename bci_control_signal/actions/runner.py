"""Maintain one receiver-owned library request until completion or cancellation."""

import time
import uuid



class ActionRunner:
    def __init__(self, publish, telemetry, clock=time.monotonic):
        self.publish, self.telemetry, self.clock = publish, telemetry, clock
        self.action_id = None
        self.request_id = None
        self.status = "空闲"
        self.next_send = 0.0
        self.sent_at = 0.0
        self.acknowledged = False

    @property
    def active(self):
        return self.request_id is not None

    @property
    def oscillating(self):
        return self.active and self.action_id == 'joint-oscillation'

    def start_oscillation(self):
        self.start_saved('joint-oscillation')

    def start_saved(self, action_id):
        if self.active:
            raise ValueError('已有流程执行中；请先取消')
        if not isinstance(action_id, str) or not action_id.strip():
            raise ValueError('缺少有效动作 ID')
        self.authority_epoch = self.telemetry.current_state().get('authority_epoch')
        self.action_id = action_id
        self.request_id = str(uuid.uuid4())
        self.sent_at = self.clock()
        self.acknowledged = False
        self.next_send = 0
        self.status = '执行中'
        self.tick()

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
            payload["primitive"] = {'kind': 'library', 'target': self.action_id}
        self.publish(payload)

    def cancel(self, reason="已取消"):
        if self.active:
            self._send("cancel")
        self.request_id = None
        self.action_id = None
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
            if status == 'timed_out':
                self.cancel('步骤超时，动作已停止')
                return
            if status == 'succeeded':
                self.request_id = self.action_id = None
                self.status = "全部完成"
                return
            if status in ("failed", "cancelled", "rejected"):
                self.cancel(result.get("message") or status)
                return
            self.status = status
        if not self.acknowledged and now - self.sent_at > 2:
            self.cancel("未收到原子指令确认，已取消")
            return
        if now >= self.next_send:
            self._send("keepalive" if self.acknowledged else "start")
            self.next_send = now + 0.05
