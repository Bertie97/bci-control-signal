"""Offline telemetry and key-stream contracts from sim@8c1a465d."""
import json
import threading
import time
from collections import deque

import pytest

from bci_control_signal.keyboard.arm_telemetry import TelemetrySource, decode_telemetry, key_trace_series


def payload(**changes):
    return json.dumps(
        dict(
            control_source="keyboard",
            task="arm_reach",
            timestamp=time.time(),
            position=[0.1, 0.2, 0.3],
            joint_deg=[1] * 7,
        )
        | changes
    )


@pytest.mark.parametrize('changes', [{'token':True}, {'stage':True}, {'stage':3},
                                     {'message':None}, {'status':'execute_anything'}])
def test_invalid_recovery_metadata_is_rejected(changes):
    state = dict(event='recovery_status', status='planning', token=1, stage=1, message='planning')
    with pytest.raises(ValueError):
        decode_telemetry(payload(**(state | changes)), 'keyboard', 'arm_reach')


def test_recovery_status_is_bound_to_controller():
    state = dict(event='recovery_status', status='running', token=3, stage=2, message='fixed 10%')
    assert decode_telemetry(payload(**state), 'keyboard', 'arm_reach')['stage'] == 2
    with pytest.raises(ValueError):
        decode_telemetry(payload(**state), 'other', 'arm_reach')


def stream_info(source_id, name='Arm Telemetry', kind='BCIArmTelemetry'):
    from types import SimpleNamespace
    return SimpleNamespace(name=lambda: name, type=lambda: kind, source_id=lambda: source_id, uid=lambda: 'uid:'+source_id)


def test_discovery_retains_both_matching_sources_for_display():
    from bci_control_signal.keyboard.arm_telemetry import telemetry_streams
    sim, arm = stream_info('sim-123'), stream_info('arm-telemetry-456')
    unrelated = stream_info('arm-telemetry-789', name='Other Telemetry')
    assert telemetry_streams([sim, arm, unrelated], 'Arm') == [sim, arm]
    assert telemetry_streams([sim], 'Arm') == [sim]


def test_fence_display_follows_only_its_bridge_return():
    source = TelemetrySource('Arm', 'keyboard', 'arm_reach', discover=False)
    source.feedback_prefix = 'tls-this-host-'
    relay, foreign, direct = map(stream_info,['tls-this-host-1','tls-other-host-1','arm-telemetry-1'])
    source.select_streams([foreign,direct,relay])
    box = dict(vertices_mm=[[x,y,z] for x in (0,1) for y in (0,1) for z in (0,1)])
    sample = decode_telemetry(payload(event='fence_status',revision='test',enabled=False,
                              boxes=[box],sample_timestamp=time.time()),'keyboard','arm_reach')
    source.accept(sample,foreign.uid())
    assert source.fence_status is None
    source.accept(sample,relay.uid())
    assert source.fence_status['boxes'] == [box]
    source.select_streams([foreign,direct])
    assert source.fence_status is None


def test_discovery_does_not_choose_between_two_real_sources():
    from bci_control_signal.keyboard.arm_telemetry import telemetry_streams
    arms = [stream_info('arm-telemetry-1'), stream_info('arm-telemetry-2')]
    sim = stream_info('sim-123')
    assert telemetry_streams([sim, *arms], 'Arm') == [sim, *arms]


def test_discovery_pins_state_and_acks_before_first_real_packet(monkeypatch):
    from bci_control_signal.actions.runner import ActionRunner
    monkeypatch.setattr(threading.Thread, 'start', lambda _: None)
    source = TelemetrySource('Arm', 'keyboard', 'arm_reach')
    sim, arm, other = map(stream_info, ['sim-1', 'arm-telemetry-1', 'arm-telemetry-2'])
    now = time.time()
    sample = json.loads(payload(timestamp=now))
    sim_pose = dict(sample, control_source='sim-1')
    source.select_streams([sim]); source.accept(sim_pose, sim.uid())
    sent = []; runner = ActionRunner(sent.append, source)
    runner.start_oscillation()
    source.select_streams([sim, arm]); source.accept(dict(sim_pose, timestamp=now+.01), sim.uid())
    assert source.simulation_target is None and len(source.snapshot()[0]) == 2
    with pytest.raises(ValueError):
        source.current_state()
    source.accept(dict(sample, timestamp=now-.7), arm.uid())
    with pytest.raises(ValueError):
        source.current_state()
    source.accept(sample, arm.uid()); runner.tick()
    assert not runner.active and sent[-1]['command'] == 'cancel'
    assert source.current_state()['control_source'] == 'keyboard'
    runner.start_oscillation()
    ack = dict(event='atomic_status', status='rejected', request_id=runner.request_id, timestamp=now)
    source.accept(ack, arm.uid()); source.accept(dict(ack,status='succeeded',timestamp=now+.1), sim.uid())
    runner.tick()
    assert runner.status == 'rejected' and not runner.active
    source.select_streams([arm,other,sim]); source.accept(sample, other.uid())
    with pytest.raises(ValueError):
        source.current_state()
    source.select_streams([sim])
    with pytest.raises(ValueError):
        source.current_state()
    source.accept(dict(sim_pose, timestamp=now+.02), sim.uid())
    monkeypatch.setattr(time, 'time', lambda: now+.03)
    assert source.current_state()['control_source'] == source.simulation_target == 'sim-1'


def test_recovery_status_keeps_receiver_alive_without_measured_samples(monkeypatch):
    source = TelemetrySource.__new__(TelemetrySource)
    source.lock = threading.Lock()
    monkeypatch.setattr(time, 'monotonic', lambda: 42.)
    source.accept(dict(event='recovery_status', status='available', token=1, stage=0,
                       timestamp=time.time(), message='outside limits'))
    assert source.updated == 42.
    assert source.recovery_status['status'] == 'available'


def test_disconnect_clears_recovery_authorization():
    source = TelemetrySource.__new__(TelemetrySource)
    source.lock = threading.Lock()
    source.samples, source.gripper_samples = deque(), deque()
    source.recovery_status = dict(status='available', token=1)
    source.clear('disconnected')
    assert source.recovery_status is None


def test_key_trace_keeps_only_recent_nonzero_signals():
    series = key_trace_series([
        {"timestamp": -1, "signal": "old", "phase": "start", "active": ["old"]},
        {"timestamp": 5, "signal": "x", "phase": "start", "active": ["x", "y"]},
        {"timestamp": 6, "signal": "x", "phase": "stop", "active": ["y"]},
        {"timestamp": 7, "signal": "y", "phase": "stop", "active": []},
    ], 10)
    assert {"old", "x", "y"}.issubset(series)
    assert series["old"][0][1] == 1
    assert series["x"][-1][1] == 0
    assert any(value == 1 for _, value in series["y"])


def test_backward_event_uses_backward_series():
    series = key_trace_series([
        {"timestamp": 9, "signal": "backward", "phase": "start", "active": ["backward"]},
    ], 10)
    assert series["backward"][-1] == (9, 1)
    assert series["forward"][-1][1] == 0


def test_idle_plot_contains_all_sixteen_zero_key_signals():
    series = key_trace_series([], 10)
    assert len(series) == 16
    assert set(series) == {
        "flange_pitch_down", "flange_pitch_up", "gripper_open", "ascend", "descend",
        "tool_ascend", "tool_descend",
        "yaw_left", "yaw_right", "forward", "left", "backward", "right",
        "gripper_close", "j7_ccw", "j7_cw",
    }
    assert all(len(points) == 1 and points[0][1] == 0 for points in series.values())


def test_key_event_buffer_is_separate_from_telemetry():
    source = TelemetrySource.__new__(TelemetrySource)
    source.lock = threading.Lock()
    source.key_events = deque(maxlen=3)
    source.accept_key_event({"timestamp": 1, "signal": "x", "phase": "start", "active": ["x"]})
    source.accept_key_event({"timestamp": 2, "signal": "x", "phase": "stop", "active": []})
    assert [e["phase"] for e in source.key_snapshot()] == ["start", "stop"]
