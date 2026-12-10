from types import SimpleNamespace

from bci_control_signal.keyboard.arm_keyboard_lsl import release_external_focus
from bci_control_signal.keyboard.state import SignalState


def test_popup_focus_loss_releases_key_without_keyup():
    state = SignalState({'s': {'signal': 'descend', 'action': 'move', 'continuous': True}})
    state.key_down('s')
    sent = []
    release_external_focus(SimpleNamespace(focus_displayof=lambda: object()), state, sent.append)
    assert state.updates() and not sent
    release_external_focus(SimpleNamespace(focus_displayof=lambda: None), state, sent.append)
    assert len(sent) == 1 and sent[0].phase == 'stop'
    assert not state.updates()
    assert state.key_up('s') is None


def test_alarm_releases_without_focus_loss_and_acknowledges_empty_state():
    from bci_control_signal.keyboard.arm_keyboard_lsl import release_alarm_keys
    state = SignalState({'s': {'signal': 'descend', 'action': 'move', 'continuous': True}})
    state.key_down('s')
    events, packets = [], []
    release_alarm_keys(state, events.append, packets.append, 'arm_reach', 100)
    assert not state.updates()
    assert events[0].phase == 'stop'
    assert packets[-1]['active'] == [] and packets[-1]['signal'] == 'idle'
    release_alarm_keys(state, events.append, packets.append, 'arm_reach', 101)
    assert len(events) == 1 and len(packets) == 2


def test_alarm_telemetry_needs_no_pose_and_preserves_latest_order():
    import json
    import threading
    import time
    from collections import deque

    from bci_control_signal.keyboard.arm_telemetry import TelemetrySource, decode_telemetry
    packet = dict(event='controller_alarm', control_source='keyboard', task='arm_reach',
                  timestamp=time.time(), active=True, codes=[4099])
    decoded = decode_telemetry(json.dumps(packet), 'keyboard', 'arm_reach')
    source = TelemetrySource.__new__(TelemetrySource)
    source.lock, source.alarm, source.samples = threading.Lock(), None, deque()
    source.accept(decoded)
    source.accept(dict(decoded, timestamp=decoded['timestamp']-1, active=False))
    assert source.alarm_snapshot()['active']
    assert not source.samples


def test_physical_keys_repair_lost_release_and_ignore_autorepeat():
    from bci_control_signal.keyboard.physical_keys import PhysicalKeyGuard

    state = SignalState({'Left': {'signal': 'yaw_left', 'action': 'yaw_rate'},
                         'w': {'signal': 'forward', 'action': 'move'}})
    held = {113, 25}
    sent = []
    guard = PhysicalKeyGuard(state, sent.append, SimpleNamespace(down=lambda: held))
    guard.press('Left', 113)
    guard.press('w', 25)
    guard.reconcile()
    guard.press('Left', 113)
    assert len(sent) == 2
    held.remove(113)
    guard.reconcile()
    guard.reconcile()
    assert state.active == ('forward',)
    assert sent[-1].signal == 'yaw_left' and sent[-1].phase == 'stop'
    held.clear()
    guard.reconcile()
    guard.reconcile()
    assert not state.active
    count = len(sent)
    guard.press('Left', 113)  # Queued press after release must not restart motion.
    assert len(sent) == count and not state.active
