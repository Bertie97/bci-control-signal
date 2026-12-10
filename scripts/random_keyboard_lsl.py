#!/usr/bin/env python3
"""Publish reproducible held-key motion signals for SDK-chain acceptance runs."""

from __future__ import annotations

import argparse
import json
import random
import time
import uuid
from pathlib import Path

import bci_control_signal

from bci_control_signal.keyboard.runtime import LSLRuntimeSource
from bci_control_signal.keyboard.state import SignalEvent, SignalState
from bci_control_signal.keyboard.takeoff_auth import TakeoffAuthorizationSigner
from bci_control_signal.keyboard.visual_stream import LSLVisualStreamSource

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path(bci_control_signal.__file__).resolve().parent / "keyboard" / "tasks" / "quadrotor_hover.json"
OPPOSITE_KEYS = {"w": "s", "s": "w", "a": "d", "d": "a", "Up": "Down", "Down": "Up"}


def build_balanced_sequence(seed: int, pair_count: int) -> list[str]:
    """Return randomized motion keys whose immediate inverse cancels each leg."""
    rng = random.Random(seed)
    first_keys = [rng.choice(("w", "s", "a", "d", "Up", "Down")) for _ in range(pair_count)]
    return [key for first in first_keys for key in (first, OPPOSITE_KEYS[first])]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20260908)
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--hold-seconds", type=float, default=0.6)
    parser.add_argument("--pause-seconds", type=float, default=0.2)
    parser.add_argument("--rate-hz", type=float, default=10.0)
    parser.add_argument("--stream-type", default="BCIControlSignalSimulation")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--takeoff-private-key", type=Path)
    parser.add_argument("--runtime-timeout-seconds", type=float, default=12.0)
    parser.add_argument("--land", action="store_true")
    args = parser.parse_args()
    if args.pairs <= 0 or args.hold_seconds <= 0.0 or args.pause_seconds < 0.0:
        raise SystemExit(
            "pairs and hold-seconds must be positive; pause-seconds cannot be negative"
        )
    if args.rate_hz <= 0.0:
        raise SystemExit("rate-hz must be positive")

    try:
        from pylsl import StreamInfo, StreamOutlet
    except ImportError as exc:
        raise SystemExit("pylsl is required: install with `uv sync --extra lsl`") from exc

    config = json.loads(args.config.read_text(encoding="utf-8"))
    source_id = f"bci-keyboard-acceptance-{uuid.uuid4()}"
    info = StreamInfo(
        "BCI Random Keyboard Acceptance",
        args.stream_type,
        1,
        0,
        "string",
        source_id,
    )
    outlet = StreamOutlet(info)
    state = SignalState(config["mappings"])
    runtime_source = LSLRuntimeSource()
    visual_source = LSLVisualStreamSource()
    latest_visual = None
    interval = 1.0 / args.rate_hz
    sequence = build_balanced_sequence(args.seed, args.pairs)
    payload_sequence = 0
    airborne = False

    def push(payload: dict[str, object]) -> None:
        nonlocal payload_sequence
        payload.setdefault("task", config["task"])
        payload.setdefault("_lsl_source_id", source_id)
        payload.setdefault("timestamp", time.time())
        payload.setdefault("sequence", payload_sequence)
        outlet.push_sample([json.dumps(payload, separators=(",", ":"))])
        payload_sequence += 1

    def push_session_alive() -> None:
        nonlocal latest_visual
        push(
            {
                "signal": "control_session",
                "action": "session",
                "phase": "alive",
                "active": list(state.active),
            }
        )
        latest_visual = visual_source.read_latest() or latest_visual

    def push_event(event: SignalEvent) -> None:
        push(
            {
                "signal": event.signal,
                "action": event.action,
                "phase": event.phase,
                "value": event.value,
                "active": list(state.active),
            }
        )

    print(json.dumps({"seed": args.seed, "sequence": sequence, "source_id": source_id}))
    push_session_alive()
    time.sleep(1.0)
    try:
        if args.takeoff_private_key is not None:
            if not args.takeoff_private_key.is_file():
                raise RuntimeError(f"takeoff private key not found: {args.takeoff_private_key}")
            signer = TakeoffAuthorizationSigner(args.takeoff_private_key)
            deadline = time.monotonic() + args.runtime_timeout_seconds
            while time.monotonic() < deadline:
                push_session_alive()
                heartbeat = runtime_source.read_latest()
                if heartbeat is not None and heartbeat.flight_state == "ready":
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("timed out waiting for ready runtime state")
            prepare_sequence = payload_sequence
            push(
                {
                    "signal": "takeoff_prepare",
                    "action": "takeoff",
                    "phase": "start",
                    "fence": {
                        "x_min": -1.0,
                        "x_max": 1.0,
                        "y_min": -1.0,
                        "y_max": 1.0,
                        "z_min": 0.15,
                        "z_max": 1.5,
                        "limit_radius_m": 2.0,
                    },
                }
            )
            deadline = time.monotonic() + args.runtime_timeout_seconds
            challenge = None
            while time.monotonic() < deadline:
                heartbeat = runtime_source.read_latest()
                candidate = None if heartbeat is None else heartbeat.preflight
                if (
                    candidate is not None
                    and candidate.get("status") == "passed"
                    and candidate.get("controller_source_id") == source_id
                    and candidate.get("sequence") == prepare_sequence
                ):
                    challenge = candidate
                    break
                time.sleep(0.05)
            if challenge is None:
                raise RuntimeError("timed out waiting for matching passed preflight")
            push(
                {
                    "signal": "takeoff",
                    "action": "flight_takeoff",
                    "phase": "start",
                    "value": 1.0,
                    "active": [],
                    "takeoff_key_id": signer.key_id,
                    "authorization": signer.sign_challenge(challenge),
                    "fence": {
                        "x_min": -1.0,
                        "x_max": 1.0,
                        "y_min": -1.0,
                        "y_max": 1.0,
                        "z_min": 0.15,
                        "z_max": 1.5,
                        "limit_radius_m": 2.0,
                    },
                }
            )
            deadline = time.monotonic() + args.runtime_timeout_seconds
            while time.monotonic() < deadline:
                push_session_alive()
                heartbeat = runtime_source.read_latest()
                if heartbeat is not None and heartbeat.flight_state in {"airborne", "flying"}:
                    airborne = True
                    break
                time.sleep(0.1)
            if not airborne:
                raise RuntimeError("timed out waiting for airborne runtime state")
            initialization_deadline = time.monotonic() + 2.0
            while time.monotonic() < initialization_deadline:
                push_session_alive()
                time.sleep(interval)
        for key in sequence:
            event = state.key_down(key)
            if event is None:
                raise RuntimeError(f"key is not mapped: {key}")
            push_event(event)
            deadline = time.monotonic() + args.hold_seconds
            while time.monotonic() < deadline:
                push_session_alive()
                for update in state.updates():
                    push_event(update)
                time.sleep(interval)
            released = state.key_up(key)
            if released is not None:
                push_event(released)
            pause_deadline = time.monotonic() + args.pause_seconds
            while time.monotonic() < pause_deadline:
                push_session_alive()
                time.sleep(min(interval, max(0.0, pause_deadline - time.monotonic())))
    finally:
        for event in state.release_all():
            push_event(event)
        if args.land and airborne:
            push(
                {
                    "signal": "land",
                    "action": "flight_land",
                    "phase": "start",
                    "value": 1.0,
                    "active": [],
                }
            )
        push_session_alive()
        time.sleep(0.2)
        latest_visual = visual_source.read_latest() or latest_visual
        if latest_visual is not None:
            print(
                json.dumps(
                    {
                        "map_summary": {
                            "status": latest_visual.status,
                            "fused": latest_visual.fused_keyframes,
                            "rejected": latest_visual.rejected_keyframes,
                            "skipped": latest_visual.skipped_keyframes,
                            "coverage": latest_visual.coverage,
                        }
                    }
                )
            )


if __name__ == "__main__":
    main()
