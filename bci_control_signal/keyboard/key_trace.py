"""Pure keyboard-waveform data and offline rendering helpers."""

from __future__ import annotations

KEY_COLORS = ["#008e85", "#2563eb", "#e87524", "#9b59b6", "#d13c6b", "#5b8c5a", "#b07d2b"]
ARM_KEY_SIGNALS = (
    "flange_pitch_down", "flange_pitch_up", "gripper_open", "ascend", "descend",
    "tool_ascend", "tool_descend",
    "yaw_left", "yaw_right", "forward", "left", "backward", "right",
    "gripper_close", "j7_ccw", "j7_cw",
)


def key_color(signal, signals):
    return KEY_COLORS[sorted(signals).index(signal) % len(KEY_COLORS)]


def key_trace_series(events, now, window=10):
    """Build one continuous binary series for every known arm key."""
    all_events = sorted(
        (e for e in events if e.get("timestamp", 0) <= now),
        key=lambda e: e["timestamp"],
    )
    start = now - window
    recent = [e for e in all_events if e.get("timestamp", 0) >= start]
    signals = sorted(
        set(ARM_KEY_SIGNALS)
        | {str(e["signal"]) for e in all_events if e.get("signal")}
        | {str(active) for e in all_events for active in e.get("active", [])}
    )
    series = {signal: [(start, 0)] for signal in signals}
    state = {signal: 0 for signal in signals}
    for event in all_events:
        if event["timestamp"] >= start:
            break
        state = {signal: int(signal in set(event.get("active", []))) for signal in signals}
    for signal in signals:
        series[signal][0] = (start, state[signal])
    for event in recent:
        active = set(event.get("active", []))
        for signal in signals:
            value = int(signal in active)
            if event.get("signal") == signal and event.get("phase") in ("start", "update"):
                value = 1
            series[signal].append((event["timestamp"], value))
    return series


def active_key_signals(events, now, window=10):
    start = now - window
    return sorted({
        signal
        for event in events
        if start <= event.get("timestamp", 0) <= now
        for signal in (
            set(event.get("active", []))
            | ({event["signal"]} if event.get("phase") in ("start", "update") else set())
        )
    })


def render_key_trace_png(events, output, now=10.0, width=1200, height=420):
    """Render the exact shared 0/1 plot used for offline acceptance checks."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    series = key_trace_series(events, now)
    fig, ax = plt.subplots(figsize=(width / 100, height / 100), dpi=100)
    for signal, points in series.items():
        color = key_color(signal, series)
        stamps = [stamp for stamp, _ in points]
        values = [value for _, value in points]
        if stamps[-1] < now:
            stamps.append(now)
            values.append(values[-1])
        ax.step(stamps, values, where="post", color=color, linewidth=1.8, label=signal)
    ax.set_xlim(now - 10, now)
    ax.set_ylim(-0.08, 1.08)
    ax.set_yticks([0, 1])
    ax.set_ylabel("key state")
    ax.set_xlabel("seconds")
    visible = active_key_signals(events, now)
    handles, labels = ax.get_legend_handles_labels()
    selected = [(h, label) for h, label in zip(handles, labels, strict=True) if label in visible]
    if selected:
        ax.legend(*zip(*selected, strict=True), loc="upper right", ncol=min(4, len(selected)))
    ax.grid(axis="both", color="#e7eef0")
    fig.tight_layout()
    fig.savefig(output)
    plt.close(fig)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Render a simulated arm-key waveform plot")
    parser.add_argument("output")
    args = parser.parse_args()
    render_key_trace_png([
        {"timestamp": 2, "signal": "forward", "phase": "start", "active": ["forward"]},
        {"timestamp": 5, "signal": "forward", "phase": "stop", "active": []},
        {"timestamp": 6, "signal": "right", "phase": "start", "active": ["right"]},
        {"timestamp": 8, "signal": "right", "phase": "stop", "active": []},
    ], args.output)
