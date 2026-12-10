"""Map an EMG probability stream to the shared BCI control protocol."""

from __future__ import annotations

import argparse
import json
import math
import time
import uuid


ACTIONS = ("forward", "idle", "yaw_left", "yaw_right")


def classify_probabilities(probabilities, confidence_threshold=0.55, idle_margin=0.10):
    values = list(probabilities)
    if len(values) != len(ACTIONS) or any(
        not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
        or value < 0
        for value in values
    ):
        raise ValueError("expected four finite non-negative probabilities")
    total = sum(values)
    if total <= 0:
        raise ValueError("probabilities must have a positive sum")
    values = [value / total for value in values]
    winner = max(range(len(values)), key=values.__getitem__)
    if winner == 1 or values[winner] < confidence_threshold:
        return "idle"
    if values[winner] - values[1] < idle_margin:
        return "idle"
    return ACTIONS[winner]


def _json_payload(*, task, source_id, sequence, action, timestamp):
    value = {"forward": 1.0, "idle": 0.0, "yaw_left": -1.0, "yaw_right": 1.0}[action]
    return {
        "task": task,
        "source_id": source_id,
        "sequence": int(sequence),
        "timestamp": float(timestamp),
        "signal": action,
        "action": "velocity" if action != "idle" else "idle",
        "value": value,
        "phase": "update",
        "active": [] if action == "idle" else [action],
    }


class ProbabilityBridge:
    """Translate one LSL probability inlet to BCIControlSignal snapshots."""

    def __init__(self, args):
        self.args = args
        self.source_id = args.source_id or f"emg-{uuid.uuid4().hex[:8]}"
        self.sequence = 0
        self._outlet = None
        self._inlet = None

    def _ensure_outlet(self):
        if self._outlet is not None:
            return self._outlet
        from pylsl import StreamInfo, StreamOutlet

        info = StreamInfo(self.args.output_stream, "BCIControlSignal", 1, 20, "string", self.source_id)
        self._outlet = StreamOutlet(info, chunk_size=1, max_buffered=2)
        return self._outlet

    def publish(self, action, timestamp=None):
        self.sequence += 1
        payload = _json_payload(
            task=self.args.task,
            source_id=self.source_id,
            sequence=self.sequence,
            action=action,
            timestamp=time.time() if timestamp is None else timestamp,
        )
        self._ensure_outlet().push_sample([json.dumps(payload, separators=(",", ":"))])
        return payload

    def run(self):
        from pylsl import StreamInlet, resolve_byprop

        streams = resolve_byprop("name", self.args.input_stream, timeout=5)
        if not streams:
            raise RuntimeError("probability stream not found")
        self._inlet = StreamInlet(streams[0], max_buflen=1, recover=False)
        while True:
            sample, stamp = self._inlet.pull_sample(timeout=1.0)
            if sample is None:
                self.publish("idle", stamp or time.time())
                continue
            action = classify_probabilities(
                sample,
                self.args.confidence_threshold,
                self.args.idle_margin,
            )
            self.publish(action, stamp or time.time())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-stream", default="emg_drone_command_probability")
    parser.add_argument("--input-type", default="EMGProbability")
    parser.add_argument("--output-stream", default="BCI EMG Control")
    parser.add_argument("--task", default="quadrotor_hover")
    parser.add_argument("--source-id", default="")
    parser.add_argument("--confidence-threshold", type=float, default=0.55)
    parser.add_argument("--idle-margin", type=float, default=0.10)
    args = parser.parse_args(argv)
    ProbabilityBridge(args).run()


if __name__ == "__main__":
    main()
