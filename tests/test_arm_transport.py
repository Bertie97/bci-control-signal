import json
import threading
import time
from collections import deque
from pathlib import Path

import pytest


from bci_control_signal.keyboard.arm_telemetry import TelemetrySource, decode_telemetry
from bci_control_signal.keyboard.state import SignalState


def test_gripper_mapping_is_continuous_and_replaces_reset():
    config = json.loads((Path(__file__).resolve().parents[1] /
                         'bci_control_signal/keyboard/tasks/arm_reach.json').read_text())
    state = SignalState(config['mappings'])
    assert state.key_down('r').signal == 'gripper_open'
    assert state.key_down('t').signal == 'gripper_close'
    assert len(state.updates()) == 2
    assert [event.value for event in state.updates()] == [-8000., 8000.]
    assert state.key_up('r').phase == 'stop'
    assert state.key_up('t').phase == 'stop'
    assert state.updates() == ()
    assert all(m['signal'] != 'reset' for m in config['mappings'].values())


def test_control_status_is_separate_from_measured_pose_and_ordered():
    source = TelemetrySource.__new__(TelemetrySource)
    source.lock, source.samples = threading.Lock(), deque()
    p = {'event': 'control_status', 'control_source': 'keyboard', 'task': 'arm_reach',
         'timestamp': time.time(), 'transport': 'rs485', 'status': 'ready',
         'message': 'Connected', 'gripper_configured': False}
    source.accept(decode_telemetry(json.dumps(p), 'keyboard', 'arm_reach'))
    source.accept(dict(p, timestamp=p['timestamp'] - .2, transport='sdk'))
    assert source.control_status['transport'] == 'rs485'
    assert not source.samples
    with pytest.raises(ValueError):
        decode_telemetry(json.dumps(p), 'other', 'arm_reach')
    with pytest.raises(ValueError):
        decode_telemetry(json.dumps(dict(p, transport='unknown')), 'keyboard', 'arm_reach')


def test_control_error_summary_is_short_and_specific():
    from bci_control_signal.keyboard.arm_keyboard_lsl import brief_status

    response = 'RS485 query: no matching response; partial=' + 'x' * 500
    assert 'RS485应答超时' in brief_status(response)
    assert '控制来源冲突' in brief_status('invalid snapshot: competing source')
    assert len(brief_status('x' * 500)) <= 160
