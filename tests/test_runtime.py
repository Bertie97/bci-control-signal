from bci_control_signal.keyboard.keyboard_lsl import runtime_session_transition
from bci_control_signal.keyboard.runtime import (
    LSLRuntimeSource,
    encode_heartbeat,
    new_runtime_id,
    parse_heartbeat,
)


class _Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


class _Stream:
    def __init__(self, source_id: str) -> None:
        self._source_id = source_id

    def source_id(self) -> str:
        return self._source_id


class _Inlet:
    def __init__(self, stream: _Stream, max_buflen: int) -> None:
        assert max_buflen == 1
        self.source_id = stream.source_id()
        self.samples: list[object] = []

    def pull_sample(self, timeout: float) -> tuple[object, object]:
        assert timeout == 0.0
        if not self.samples:
            return None, None
        sample = self.samples.pop(0)
        if isinstance(sample, Exception):
            raise sample
        return sample, None


def test_runtime_heartbeat_round_trip() -> None:
    runtime_id = new_runtime_id("sim")
    heartbeat = parse_heartbeat(
        encode_heartbeat(
            runtime_id,
            7,
            battery=82.0,
            position=(0.1, -0.2, 0.6),
            flight_state="airborne",
            visual_lock=True,
            endpoint_id="real-192-168-10-1-9000",
            fence_mode="none",
        )
    )

    assert heartbeat is not None
    assert heartbeat.runtime_id == runtime_id
    assert heartbeat.sequence == 7
    assert heartbeat.battery == 82.0
    assert heartbeat.position == (0.1, -0.2, 0.6)
    assert heartbeat.flight_state == "airborne"
    assert heartbeat.visual_lock is True
    assert heartbeat.endpoint_id == "real-192-168-10-1-9000"
    assert heartbeat.fence_mode == "none"
    assert heartbeat.timestamp > 0.0


def test_runtime_heartbeat_without_visual_lock_defaults_to_unlocked() -> None:
    heartbeat = parse_heartbeat('{"runtime_id":"legacy","seq":3,"flight_state":"airborne"}')

    assert heartbeat is not None
    assert heartbeat.visual_lock is False
    assert heartbeat.endpoint_id == "quadrotor"
    assert heartbeat.fence_mode is None


def test_keyboard_integral_resets_once_on_new_runtime_session() -> None:
    reset, position = runtime_session_transition(None, "sim-a", (0.1, -0.2, 0.6))
    assert not reset
    assert position is None

    reset, position = runtime_session_transition("sim-a", "sim-a", (0.2, -0.1, 0.7))
    assert not reset
    assert position is None

    reset, position = runtime_session_transition("sim-a", "sim-b", (0.2, -0.1, 0.7))
    assert reset
    assert position == [0.2, -0.1, 0.7]

    reset, position = runtime_session_transition("sim-b", "sim-b", None)
    assert not reset
    assert position is None


def test_runtime_source_reconnects_to_a_new_source_id_after_bridge_restart() -> None:
    clock = _Clock()
    streams = [_Stream("bridge-old")]
    inlets: dict[str, _Inlet] = {}

    def make_inlet(stream: _Stream, max_buflen: int) -> _Inlet:
        inlet = _Inlet(stream, max_buflen)
        inlets[stream.source_id()] = inlet
        return inlet

    source = LSLRuntimeSource(
        resolve_byprop=lambda *_args, **_kwargs: streams,
        stream_inlet=make_inlet,
        clock=clock,
        resolve_interval=0.5,
    )
    assert source.read_latest() is None
    inlets["bridge-old"].samples.append(
        [encode_heartbeat("runtime-old", 1, position=(0.1, 0.2, 0.6))]
    )
    assert source.read_latest().runtime_id == "runtime-old"

    streams[:] = [_Stream("bridge-new")]
    clock.now = 0.5
    assert source.read_latest() is None
    inlets["bridge-new"].samples.append(
        [encode_heartbeat("runtime-new", 0, position=(0.0, 0.0, 0.0))]
    )
    assert source.read_latest() is None
    clock.now = 1.24
    heartbeat = source.read_latest()
    assert heartbeat is not None
    assert heartbeat.runtime_id == "runtime-new"
    assert heartbeat.sequence == 0
    assert set(source._inlets) == {"bridge-old", "bridge-new"}


def test_runtime_source_sticks_to_active_stream_while_other_streams_publish() -> None:
    clock = _Clock()
    streams = [_Stream("bridge-active"), _Stream("bridge-other")]
    inlets: dict[str, _Inlet] = {}

    def make_inlet(stream: _Stream, max_buflen: int) -> _Inlet:
        inlet = _Inlet(stream, max_buflen)
        inlets[stream.source_id()] = inlet
        return inlet

    source = LSLRuntimeSource(
        resolve_byprop=lambda *_args, **_kwargs: streams,
        stream_inlet=make_inlet,
        clock=clock,
        resolve_interval=0.5,
    )
    source.read_latest()
    inlets["bridge-active"].samples.append(
        [encode_heartbeat("runtime-active", 1, position=(0.1, 0.0, 0.6))]
    )
    assert source.read_latest().runtime_id == "runtime-active"

    clock.now = 0.1
    inlets["bridge-other"].samples.append(
        [encode_heartbeat("runtime-other", 100, position=(9.0, 9.0, 9.0))]
    )
    assert source.read_latest() is None
    assert source._active_stream_id == "bridge-active"

    clock.now = 0.2
    inlets["bridge-active"].samples.append(
        [encode_heartbeat("runtime-active", 2, position=(0.2, 0.0, 0.6))]
    )
    heartbeat = source.read_latest()
    assert heartbeat is not None
    assert heartbeat.runtime_id == "runtime-active"
    assert heartbeat.sequence == 2


def test_runtime_source_prefers_real_bridge_but_accepts_sim_when_alone() -> None:
    clock = _Clock()
    streams = [_Stream("sim-stream")]
    inlets: dict[str, _Inlet] = {}

    def make_inlet(stream: _Stream, max_buflen: int) -> _Inlet:
        inlet = _Inlet(stream, max_buflen)
        inlets[stream.source_id()] = inlet
        return inlet

    source = LSLRuntimeSource(
        resolve_byprop=lambda *_args, **_kwargs: streams,
        stream_inlet=make_inlet,
        clock=clock,
        resolve_interval=0.5,
    )
    source.read_latest()
    inlets["sim-stream"].samples.append([encode_heartbeat("sim-local-drone-a", 1)])
    assert source.read_latest().runtime_id == "sim-local-drone-a"

    streams.append(_Stream("real-stream"))
    clock.now = 0.5
    source.read_latest()
    inlets["real-stream"].samples.append([encode_heartbeat("real-tt-drone-b", 1)])
    assert source.read_latest().runtime_id == "real-tt-drone-b"
    assert {heartbeat.runtime_id for heartbeat in source.live_heartbeats()} == {
        "sim-local-drone-a",
        "real-tt-drone-b",
    }
