"""Exercise the standalone entry points with no LSL, hardware or credentials."""
import copy
import json
import os
import sys
from itertools import product
from types import SimpleNamespace

import pytest
import numpy as np
from PySide6.QtWidgets import QApplication, QComboBox, QMessageBox, QPushButton

from bci_control_signal.fence import store
from bci_control_signal.fence.geometry import empty_scene, revision
from bci_control_signal.keyboard import keyboard_lsl, qt_arm
from bci_control_signal.keyboard.language import LanguageState
from bci_control_signal.qt_ui import application

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def test_tls_dispatch_is_observer_only(monkeypatch):
    from bci_control_signal.terminal_bindings import terminal_client
    calls = []

    async def record(options):
        calls.append(options)

    monkeypatch.setattr(terminal_client, 'connect', record)
    monkeypatch.setattr(sys, 'argv', ['ctrlsignal-keyboard', '--communication', 'tls', '--task',
                        'arm_reach', '--protocol-server-name', 'hub.test', '--protocol-certs', 'fixture'])
    keyboard_lsl.main()
    assert [opt.role for opt in calls] == ['robotarm']
    sys.argv[4] = 'quadrotor_hover'
    with pytest.raises(SystemExit) as rejected:
        keyboard_lsl.main()
    assert rejected.value.code == 2 and len(calls) == 1


def test_switching_manual_direction_releases_incompatible_motion():
    mapping = keyboard_lsl.load_config('arm_reach')['mappings']
    policy = qt_arm.manual_key_policy
    assert policy(0, 'f', mapping, ['forward']) == (True, False, True)
    assert policy(0, 'w', mapping, ['j7_ccw']) == (True, True, True)
    assert policy(1, 'w', qt_arm.TOOL_MAPPING, ['other']) == (True, False, True)
    assert policy(1, 'f', qt_arm.TOOL_MAPPING, []) == (False, False, False)
    state = qt_arm.SignalState(mapping)
    for key, signal in [('f', 'j7_ccw'), ('g', 'j7_cw')]:
        assert state.key_down(key).signal == signal
        assert state.updates() and state.key_up(key).phase == 'stop' and not state.active


@pytest.mark.parametrize('accept,expires,expected', [(True, False, 1), (False, False, 0), (True, True, 0)])
def test_real_qt_recovery_button(monkeypatch, accept, expires, expected):
    app = application()
    existing = set(app.topLevelWidgets())
    clock = [100.0]
    scene = empty_scene()
    ack = dict(revision=revision(scene), enabled=True, violation='red collision', timestamp=100.)
    telemetry = SimpleNamespace(fence_status=ack, recovery_status=dict(token=4, timestamp=100., status='available'),
                                snapshot=lambda: ([], ''), gripper_snapshot=list, close=lambda: None,
                                control_status=None, authority_epoch=1, current_state=lambda: {'authority_epoch':1},
                                command_route=lambda: (1,None),
                                alarm_snapshot=lambda: None, atomic_snapshot=lambda _: None)
    workspace = SimpleNamespace(latest=None, error='', close=lambda: None)
    sent = []
    monkeypatch.setattr(qt_arm, 'TelemetrySource', lambda *_: telemetry)
    monkeypatch.setattr(qt_arm, 'WorkspaceSource', lambda *_: workspace)
    monkeypatch.setattr(qt_arm.fence_store, 'load', lambda: scene)
    wave_action = dict(id='joint-oscillation', name='Wave', key='', steps=[
        dict(kind='joint_oscillation', target='end', mode='sine')])
    monkeypatch.setattr(qt_arm.catalog, 'load', lambda *_: dict(schema_version=1, actions=[wave_action]))
    monkeypatch.setattr(qt_arm, 'time', lambda: clock[0])

    def answer(*_):
        if expires:
            clock[0] += 2
        return QMessageBox.StandardButton.Yes if accept else QMessageBox.StandardButton.No

    def exercise(*_):
        window = next(w for w in app.topLevelWidgets() if w not in existing and isinstance(w, qt_arm.Window) and w.isVisible())
        try:
            next(b for b in window.findChildren(QPushButton) if b.text() == 'Recovery…').click()
            if not accept:
                telemetry.fence_status = telemetry.recovery_status = None
                key = SimpleNamespace(keysym='w', keycode=25)
                mode = window.findChild(qt_arm.ModeButton)
                grip = SimpleNamespace(keysym='r', keycode=27)
                for first, second in [(key,grip), (grip,key)]:
                    pos = len(sent)
                    window.on_press(first); window.on_press(second)
                    window.on_release(first); window.on_release(second)
                    packets = sent[pos:]
                    assert [p['phase'] for p in packets] == ['start','start','stop','stop']
                    a, b = packets[0]['signal'], packets[1]['signal']
                    assert [p['active'] for p in packets] == [[a], [a,b], [b], []]
                sim_packets = []
                args._simulation_outlet = SimpleNamespace(push_sample=lambda s: sim_packets.append(json.loads(s[0])))
                telemetry.command_route = lambda: (1,'sim-test')
                before = len(sent)
                window.on_press(key); window.on_press(grip)
                window.on_release(grip); window.on_release(key)
                assert len(sent) == before and len(sim_packets) == 4
                assert sim_packets[1]['simulation_active'] == ['forward','gripper_open']
                assert {p['simulation_target'] for p in sim_packets} == {'sim-test'}
                wave = next(b for b in window.findChildren(QPushButton) if b.property('motionState') == 'off')
                wave.click()
                assert sim_packets[-1]['primitive'] == {'kind':'library', 'target':wave_action['id']}
                assert sim_packets[-1]['simulation_target'] == 'sim-test'
                window.on_press(SimpleNamespace(keysym='space', keycode=65))
                atomic = [p for p in sim_packets if p['signal'] == 'atomic']
                assert [p['command'] for p in atomic] == ['start', 'cancel']
                assert atomic[0]['request_id'] == atomic[1]['request_id']
                assert len(sent) == before
                telemetry.command_route = lambda: (1,None)
                wave.click()
                assert sent[-1]['command'] == 'start'
                assert sent[-1]['primitive'] == {'kind':'library', 'target':wave_action['id']}
                assert sent[-1]['active'] == ['atomic']
                window.on_press(grip)
                next(t for t in window.findChildren(qt_arm.QTimer) if t.interval() == 1000).timeout.emit()
                assert sent[-1]['signal'] == 'gripper_open' and sent[-1]['phase'] == 'update'
                assert sent[-1]['active'] == ['gripper_open', 'atomic']
                window.on_release(grip)
                assert sent[-1]['active'] == ['atomic']
                window.on_press(SimpleNamespace(keysym='space', keycode=65))
                assert [p['command'] for p in sent if p['signal']=='atomic'] == ['start','cancel']
                window.on_press(key)
                mode.click()
                count = len(sent)
                window.on_press(key)
                assert len(sent) == count
                window.on_release(key)
                window.on_press(key)
                assert sent[-1]['signal'] == qt_arm.TOOL_MAPPING['w']['signal']
                window.on_release(key)
                from PySide6.QtTest import QTest
                QTest.mousePress(mode, qt_arm.Qt.MouseButton.LeftButton)
                QTest.qWait(710)
                QTest.mouseRelease(mode, qt_arm.Qt.MouseButton.LeftButton)
                picker = next(c for c in window.findChildren(QComboBox) if c.findData('夹爪') >= 0)
                picker.setCurrentIndex(picker.findData('夹爪'))
                arrow = SimpleNamespace(keysym='Left', keycode=113)
                window.on_press(arrow)
                window.on_release(arrow)
                assert [(p['joint'],p['phase']) for p in sent if p['signal']=='joint_hidden_jog'] == [('夹爪','start'),('夹爪','stop')]
        finally:
            window.close()

    monkeypatch.setattr(QMessageBox, 'question', answer)
    monkeypatch.setattr(QApplication, 'exec', exercise)
    args = SimpleNamespace(lang='en', task='arm_reach', _source_id='fixture', interval=1)
    qt_arm.run(args, keyboard_lsl.load_config(args.task), SimpleNamespace(push_sample=lambda s: sent.append(json.loads(s[0]))))
    starts = [p for p in sent if p['signal'] == 'fence_return' and p['command'] == 'start']
    assert len(starts) == expected
    if starts:
        assert (starts[0]['token'], starts[0]['stage'], starts[0]['fence_revision']) == (4, 1, revision(scene))


def test_gap_edit_redraws_without_echoing_workspace_updates(monkeypatch):
    from PySide6.QtWidgets import QDoubleSpinBox

    app = application()
    existing = set(app.topLevelWidgets())
    workspace = SimpleNamespace(latest=None, error='', close=lambda: None)
    telemetry_type = qt_arm.TelemetrySource
    monkeypatch.setattr(qt_arm, 'TelemetrySource', lambda *args: telemetry_type(*args, discover=False))
    monkeypatch.setattr(qt_arm, 'WorkspaceSource', lambda *_: workspace)
    monkeypatch.setattr(qt_arm.fence_store, 'load', empty_scene)
    drawn, sent = [], []
    monkeypatch.setattr(qt_arm, 'draw_section', lambda _, data, gap, lang: drawn.append(gap))

    def exercise(*_):
        window = next(w for w in app.topLevelWidgets() if w not in existing and isinstance(w, qt_arm.Window) and w.isVisible())
        try:
            gap = next(s for s in window.findChildren(QDoubleSpinBox) if s.suffix() == ' mm')
            assert not gap.isEnabled()
            workspace.latest = (None, None, None, .02)
            next(t for t in window.findChildren(qt_arm.QTimer) if t.interval() == 1000).timeout.emit()
            assert gap.isEnabled() and gap.value() == 20 and drawn[-1] == .02
            assert not any('safe_gap' in p for p in sent)
            gap.setValue(25)
            assert drawn[-1] == .025
            assert [p['safe_gap'] for p in sent if 'safe_gap' in p] == [.025]
        finally:
            window.close()

    monkeypatch.setattr(QApplication, 'exec', exercise)
    args = SimpleNamespace(lang='en', task='arm_reach', _source_id='fixture', interval=1)
    qt_arm.run(args, keyboard_lsl.load_config(args.task), SimpleNamespace(push_sample=lambda s: sent.append(json.loads(s[0]))))


def test_qt_sketch_switch_confirm_and_persist(tmp_path):
    from bci_control_signal.fence.editor import FenceEditor
    app = application()
    saved, errors = [], []
    editor = FenceEditor(None, empty_scene(), saved.append, SimpleNamespace(), LanguageState('en'))
    editor.error = errors.append
    try:
        editor.add('extrusion')
        zone = editor.selected
        sketch = editor.sketch
        sketch.clear()
        sketch.items = [dict(kind=kind, points=points) for kind, points in
                        [('rectangle', [[0,0],[100,100]]), ('ellipse', [[50,0],[150,100]])]]
        editor.add('sphere')
        editor.commit()
        assert errors and not saved
        errors.clear()
        editor.list.selection_set(zone)
        sketch.confirm()
        editor.commit()
        path = tmp_path / 'fence.json'
        store.save(saved[0], path)
        original = copy.deepcopy(editor.zone())
        item = next(z for z in store.load(path)['zones'] if z['id'] == zone)
        assert len(item['sketch_entities']) == 2 and len(item['polygon_mm']) > 4
        sketch.snapshot()
        sketch.items.append(dict(kind='line', points=[[500,500],[700,500]]))
        sketch.confirm()
        assert errors and editor.zone() == original
    finally:
        editor.deleteLater()
        app.processEvents()


def test_draft_classification_and_workspace_radii():
    from bci_control_signal.fence.editor import draft_classification, workspace_rings
    from bci_control_signal.fence.geometry import Zone
    data = dict(kind='sphere', pose_mm_deg=[0]*6, radius_mm=[100], color='red')
    zone = Zone(data)
    for offset, expected in [(0, ('green', False)), (90, (None, True)), (250, ('red', False))]:
        vertices = np.array(list(product([-20,20], repeat=3))) + [offset,0,0]
        assert draft_classification(zone, [{'vertices_mm': vertices}]) == expected
    assert draft_classification(zone, [{'vertices_mm': vertices, 'center_mm':[0]*3}]) == (None, True)
    assert draft_classification(zone, []) == (None, False)
    frame = ({'resolution': .02, 'z_origin': -.1}, None, [[False,True,True]], 0.)
    rings = workspace_rings(frame)
    np.testing.assert_allclose([r[0] for r in rings], [[20,0,-100],[60,0,-100]])
    assert data['color'] == 'red' and not workspace_rings(None)


def test_save_does_not_clear_existing_global_fence_flag():
    from bci_control_signal.fence.editor import FenceEditor
    app = application()
    scene = dict(version=1, enabled=True, zones=[dict(id='safe', name='safe', kind='sphere',
                 enabled=True, color='green', pose_mm_deg=[0]*6, radius_mm=[100])])
    saved = []
    editor = FenceEditor(None, scene, saved.append, SimpleNamespace(), LanguageState('en'))
    try:
        editor.commit()
        assert saved == [scene] and saved[0]['enabled']
    finally:
        editor.deleteLater()
        app.processEvents()


def test_redraw_reclassifies_only_editor_draft():
    from bci_control_signal.fence.editor import FenceEditor
    app = application()
    scene = dict(version=1, enabled=False, zones=[dict(id='z', name='test', kind='sphere',
                 color='red', pose_mm_deg=[0]*6, radius_mm=[100])])
    telemetry, saved = SimpleNamespace(authority_epoch=1), []
    editor = FenceEditor(None, scene, saved.append, telemetry, LanguageState('en'))
    try:
        for offset, role in [(0,'green'), (90,'green'), (250,'red'), (90,'red'), (0,'green')]:
            vertices = np.array(list(product([-20,20], repeat=3))) + [offset,0,0]
            telemetry.fence_status = dict(boxes=[dict(vertices_mm=vertices.tolist())])
            editor.draw()
            assert editor.zone()['color'] == role and editor.color.currentIndex() == int(role=='red')
        assert not saved and scene['zones'][0]['color'] == 'red'
        telemetry.authority_epoch += 1
        telemetry.fence_status = None
        editor.draw()
        assert not editor.last_boxes
        editor.commit()
        assert saved[0]['zones'][0]['color'] == 'green'
    finally:
        editor.deleteLater()
        app.processEvents()
