import os
import copy
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from bci_control_signal.keyboard.language import LanguageState
from bci_control_signal.keyboard.qt_drone import DroneWindow, SafetyAlert
from bci_control_signal.qt_ui import application
from bci_control_signal.sm_bridge.qt_gui import BridgeGUI


@pytest.fixture(scope="module")
def app():
    return application()


@pytest.mark.parametrize("three_d", [False, True])
def test_drone_qt_view(app, three_d):
    win = DroneWindow(SimpleNamespace(task="quadrotor_hover", view_3d=three_d), LanguageState())
    win.show()
    app.processEvents()
    assert win.altitude.isVisible() != three_d
    assert (
        win.images[0].mapTo(win, win.images[0].rect().topLeft()).y()
        == win.images[1].mapTo(win, win.images[1].rect().topLeft()).y()
    )
    assert win.location.height() >= 6 * win.location.fontMetrics().lineSpacing()
    assert win.windowTitle().startswith("无人机控制台 · v")
    win.language.toggle()
    assert win.windowTitle().startswith("Drone Console · v")
    a = win.fence.create_oval(1, 1, 6, 6, fill="red")
    b = win.fence.create_line(1, 1, 5, 5, fill="blue")
    assert len({a, b}) == 2
    win.fence.coords(a, 20, 20, 35, 35)
    assert win.fence.grab().toImage().pixelColor(27, 27).red() == 255
    win.close()


def test_modal_alert_keeps_explicit_acknowledgement(app):
    calls = []
    alert = SafetyAlert(None, lambda: calls.append(True))
    alert.request({"countdown_seconds": 20, "error": "定位失效\n跟踪记录"})
    assert alert.reason.text() == "报错原因：定位失效"
    assert alert.isModal()
    alert.reject()
    assert alert.isVisible()
    alert.manual.click()
    assert calls == [True]
    alert.request({"allow_control_during_countdown": True})
    assert not alert.manual.isEnabled()
    assert not alert.isModal()
    alert.hide()
    alert.deleteLater()


def test_sm_qt_dropdown_graph_and_focus(app):
    win = BridgeGUI()
    win.show()
    app.processEvents()
    assert app.font().family() == "Noto Sans CJK SC"
    for side, tree in enumerate(win.lists):
        tree.clearSelection()
        assert not any(b.isEnabled() for b in win.selection_buttons[side])
        tree.setCurrentItem(tree.topLevelItem(0))
        assert all(b.isEnabled() for b in win.selection_buttons[side])
        assert tree.topLevelItem(0).text(2) == tree.topLevelItem(0).toolTip(2)
        tree.clearSelection()
        win.refresh()
        assert not any(b.isEnabled() for b in win.selection_buttons[side])
    win.combos[0].showPopup()
    app.processEvents()
    assert win.combos[0].view().isVisible()
    popup = win.combos[0].view().window().grab().toImage()
    for x in (0, popup.width()-1):
        for y in (0, popup.height()-1):
            assert popup.pixelColor(x, y).alpha() == 0
    selection = win.combos[0].currentData()
    QTest.keyClick(win.combos[0].view(), Qt.Key.Key_Escape)
    assert not win.combos[0].view().isVisible() and win.combos[0].currentData() == selection
    assert not win.graph.grab().isNull()
    win.config.mappings[0].input_mode = "keyboard"
    item = win.lists[0].topLevelItem(0)
    item.setCheckState(0, Qt.CheckState.Unchecked)
    assert win.config.mappings[0].input_mode == "disabled"
    item.setCheckState(0, Qt.CheckState.Checked)
    assert win.config.mappings[0].input_mode == "keyboard"
    win.worker = True
    lst = win.lists[0]
    lst.setFocus()
    app.processEvents()
    QTest.keyPress(lst, Qt.Key.Key_W)
    assert win.keys() == {"w"}
    win.lang.setFocus()
    app.processEvents()
    assert not win.keys()
    win.worker = None
    win.close()


def test_arm_library_shares_runtime_limits(app, tmp_path):
    from bci_control_signal.keyboard.qt_arm import Library
    from bci_control_signal.manual_rates import ManualRates

    owner = ManualRates()
    path = tmp_path / 'actions.json'
    win = Library(None, path=path, rates=owner)
    panel = win.runtime_rates
    for i in range(3):
        panel.sliders[i].setValue(42)
        assert owner.sliders[i].value() == 42
        owner.sliders[i].setMaximum(20)
        assert panel.sliders[i].maximum() == panel.sliders[i].value() == 20
    owner.setEnabled(False)
    assert not panel.isEnabled()
    assert not path.exists()
    linear = win.limits['speed_mm_s']
    assert linear.text() == '无'
    win.store(False)
    assert 'speed_mm_s' not in win.steps[0] and 'angular_speed_deg_s' not in win.steps[0]
    linear.setValue(12)
    win.store(True)
    assert win.steps[0]['speed_mm_s'] == 12
    linear.setValue(0)
    win.store(True)
    assert 'speed_mm_s' not in win.steps[0]
    win.close()


def test_arm_library_oscillation_controls(app, tmp_path):
    from bci_control_signal.keyboard.qt_arm import Library

    win = Library(None, lambda _: pytest.fail('unexpected dispatch'), None, None, tmp_path / 'library.json')
    win.data['actions'] = [dict(id='osc', steps=[dict(kind='joint_oscillation', target='end', mode='harmonic')])]
    win.load_action(0)
    assert win.kind.currentText() == '关节振荡'
    assert win.target.currentText() == win.tree.currentItem().text(1) == '机械臂整体'
    win.set_language('en')
    assert win.target.currentText() == win.tree.currentItem().text(1) == 'Whole arm'
    assert win.roundtrip.isChecked() and not win.roundtrip.isEnabled()
    assert win.cycles.value() == win.period.value() == 0
    assert not win.cycles.isEnabled() and not win.period.isEnabled()
    assert win.curve.isEnabled() and win.curve.currentData() == 'sine'
    win.curve.setCurrentIndex(win.curve.findData('ramp_reset'))
    win.store(True)
    assert win.steps[0]['mode'] == 'ramp_reset' and 'reciprocating' not in win.steps[0]
    win.kind.setCurrentIndex(0)
    assert win.roundtrip.isEnabled() and not win.roundtrip.isChecked()
    win.roundtrip.click()
    assert win.cycles.isEnabled() and win.period.isEnabled() and win.cycles.value() == 1
    win.close()


def test_arm_library_draft_roundtrip(app, tmp_path):
    from bci_control_signal.keyboard.qt_arm import Library
    from bci_control_signal.actions import catalog

    path = tmp_path / "test-library.json"
    runner = SimpleNamespace(cancel=lambda reason: None)
    source = SimpleNamespace(
        current_state=lambda: {"joint_deg": [17] * 7, "pose": [0.1, 0, 0, 0, 0, 0]}
    )
    win = Library(None, lambda _: pytest.fail("unexpected dispatch"), runner, source, path)
    win.name.setText("测试")
    win.capture()
    win.store(False)
    win.mode.setCurrentIndex(win.mode.findData('increase'))
    assert not win.capture_button.isEnabled()
    win.target.setCurrentIndex(win.target.findData('J4'))
    win.kind.setCurrentIndex(1)
    assert win.target.currentData() == 'J4'
    win.mode.setCurrentIndex(win.mode.findData('relative'))
    win.values[0].setValue(12)
    assert win.capture_button.text() == '重置'
    win.capture_button.click()
    assert all(v.value() == 0 for v in win.values)
    win.mode.setCurrentIndex(win.mode.findData('absolute'))
    win.target.setCurrentIndex(win.target.findData('end'))
    win.values[0].setValue(71.25)
    win.set_language("en")
    assert win.windowTitle() == "Arm · Action library"
    assert win.target.currentText() == "End effector" and win.target.currentData() == "end"
    assert win.target.itemText(0) == "J1"
    assert win.values[0].value() == 71.25 and win.name.text() == "测试"
    assert win.tree.topLevelItem(0).text(2) == "Set to"
    assert win.tree.topLevelItem(0).text(3) == "17°"
    win.capture()
    win.store(False)
    win.set_language("zh")
    assert win.tree.currentItem().text(1) == "末端"
    assert win.tree.currentItem().text(3) == "100, 0, 0, 0, 0, 0"
    assert win.tree.currentItem().text(4) == '之后'
    assert win.tree.currentItem().text(5) == '17°'
    win.move(-1)
    win.save_action()
    steps = catalog.load(path)["actions"][0]["steps"]
    assert steps[0]["pose_mm_deg"][0] == 100
    assert steps[0]["target"] == "end" and steps[0]["mode"] == "absolute"
    assert steps[1]["value_deg"] == 17
    win.tree.setCurrentItem(win.tree.topLevelItem(0))
    win.remove_step()
    assert len(win.steps) == 1 and len(win.data["actions"][0]["steps"]) == 2
    win.close()


def test_arm_library_escape_keeps_editor_and_close_preserves_draft(app, tmp_path):
    from bci_control_signal.keyboard.qt_arm import Library

    cancelled = []
    win = Library(None, None, SimpleNamespace(cancel=cancelled.append), None, tmp_path / 'draft.json')
    win.show()
    win.name.setText('未保存')
    win.name.setFocus()
    QTest.keyClick(win.name, Qt.Key.Key_Escape)
    assert cancelled == ['操作员取消'] and win.isVisible()
    win.close()
    assert cancelled == ['操作员取消', '动作库窗口关闭，流程已取消'] and not win.isVisible()
    win.show()
    assert win.name.text() == '未保存' and not win.path.exists()
    win.close()


def test_sm_parameters_and_drone_stream_states(app):
    import numpy as np

    sm = BridgeGUI()
    slider = sm.fields["smoother_config", "fixed_alpha"]
    assert (slider.minimum(), slider.maximum()) == (1, 100)
    slider.setValue(42)
    assert sm.config.alpha == sm.config.smoother_config["fixed_alpha"] == 0.42
    sm.config.policy_config["transition_positions"] = {"idle": [125, 80]}
    sm.restore_parameters()
    assert sm.config.alpha == 0.2 and sm.config.policy_config["transition_positions"] == {
        "idle": [125, 80]
    }
    sm.choose("policy_type", "none")
    assert sm.graph_box.isHidden() and ("policy_config", "enter_threshold") not in sm.fields
    sm.choose("policy_type", "classification_hysteresis")
    fifth = sm.fields["policy_config", "switch_threshold"]
    assert sm.parameter_grid.getItemPosition(sm.parameter_grid.indexOf(fifth))[:2] == (1, 4)
    sm.worker = True
    sm.refresh()
    assert not sm.fields["smoother_config", "fixed_alpha"].isEnabled()
    sm.worker = None
    sm.close()
    win = DroneWindow(SimpleNamespace(task="quadrotor_hover", view_3d=True), LanguageState())
    win.show()
    app.processEvents()
    section = win.battery.parentWidget()
    assert section == win.telemetry.parentWidget() == win.safety.parentWidget()
    assert abs(win.battery.geometry().center().x() - section.rect().center().x()) <= 1
    assert win.telemetry.text() == "等待无人机遥测"
    win.safety.configure(text="至少一个执行端起飞前自检失败，未发送起飞授权")
    app.processEvents()
    assert win.safety.isVisible() and not win.telemetry.geometry().intersects(win.safety.geometry())
    a = np.full((2, 3, 3), 189, dtype=np.uint8)
    win.display_frame(
        SimpleNamespace(
            map_rgb=a,
            camera_overlay_rgb=None,
            camera_rgb=a,
            status="跟踪",
            fused_keyframes=3,
            rejected_keyframes=2,
            skipped_keyframes=1,
            coverage=0.5,
        )
    )
    assert "地图候选  6" in win.feed.text()
    for label in win.images:
        pix = label.pixmap()
        assert pix.devicePixelRatio() == label.devicePixelRatioF()
        assert abs(pix.deviceIndependentSize().width() - label.width()) <= 1
    before = win.images[1].pixmap().cacheKey()
    win.set_disconnected(had_frame=True)
    assert "保留最后画面" in win.feed.text() and before == win.images[1].pixmap().cacheKey()
    win.close()


def test_qt_graph_condition_commit_cancel_and_move(app):
    from PySide6.QtCore import QPoint, QTimer
    from PySide6.QtWidgets import QDialog, QDoubleSpinBox

    sm = BridgeGUI()
    sm.show()
    app.processEvents()
    graph = sm.graph
    graph.grab()
    edge = graph.edges()[0]
    before = copy.deepcopy(edge)
    QTimer.singleShot(0, lambda: app.activeModalWidget().reject())
    graph.edit_condition(edge)
    assert edge == before

    def change():
        dlg = app.activeModalWidget()
        assert isinstance(dlg, QDialog)
        dlg.findChildren(QDoubleSpinBox)[1].setValue(0.375)
        dlg.accept()

    QTimer.singleShot(0, change)
    graph.edit_condition(edge)
    assert edge['condition_config']['conditions'][0]['time_window_s'] == .375 and '0.375s' in edge['condition']
    source = graph.centers["forward"].toPoint()
    target = graph.centers["yaw_left"].toPoint()
    QTest.mousePress(graph, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, source)
    QTest.mouseMove(graph, target)
    QTest.mouseRelease(graph, Qt.MouseButton.LeftButton, pos=target)
    assert any(e["source"] == "forward" and e["target"] == "yaw_left" for e in graph.edges())
    dest = target + QPoint(12, -18)
    QTest.mousePress(graph, Qt.MouseButton.LeftButton, pos=target)
    QTest.mouseMove(graph, dest)
    QTest.mouseRelease(graph, Qt.MouseButton.LeftButton, pos=dest)
    assert "yaw_left" in sm.config.policy_config["transition_positions"]
    from PySide6.QtWidgets import QInputDialog
    from unittest.mock import patch
    with patch.object(QInputDialog, 'getText', return_value=('turn', True)):
        graph.change_node('rename', 'yaw_left')
    assert any(o.signal == 'turn' for o in sm.config.outputs)
    assert sm.config.policy_config['state_inputs']['turn'] == 'yaw_left'
    graph.change_node('delete', 'turn')
    assert all(o.signal != 'turn' for o in sm.config.outputs)
    with patch.object(QInputDialog, 'getText', return_value=('yaw_left', True)):
        graph.change_node('add')
    assert list(sm.config.policy_config['state_inputs']) == [o.signal for o in sm.config.outputs]
    sm.close()


def test_qt_mapping_edit_round_trip(app, monkeypatch):
    from PySide6.QtCore import QTimer
    from bci_control_signal.sm_bridge import qt_mapping

    stream = dict(
        name="fixture",
        type="fixture-type",
        source_id="fixture-id",
        channels="4",
        nominal_srate="128",
    )
    monkeypatch.setattr(qt_mapping, "discover_lsl_streams", lambda: [stream])
    sm = BridgeGUI()
    sm.lists[0].setCurrentItem(sm.lists[0].topLevelItem(0))
    before = copy.deepcopy(sm.config.mappings[0])

    def cancel():
        dlg = app.activeModalWidget()
        dlg.field.setText("should-not-be-saved")
        dlg.reject()

    QTimer.singleShot(0, cancel)
    sm.edit_row(0, "edit")
    assert sm.config.mappings[0] == before

    def select_stream():
        dlg = app.activeModalWidget()
        dlg.tabs.setCurrentIndex(0)
        dlg.by.setCurrentText("source_id")
        dlg.field.setText("prediction")
        dlg.accept()

    QTimer.singleShot(0, select_stream)
    sm.edit_row(0, "edit")
    obj = sm.config.mappings[0]
    assert (obj.stream_property, obj.stream_name, obj.input_field) == (
        "source_id",
        "fixture-id",
        "prediction",
    )
    assert sm.input_rate_hz.value() == sm.output_rate_hz.value() == 128
    sm.lists[0].topLevelItem(0).setCheckState(0, Qt.CheckState.Unchecked)

    def bind():
        dlg = app.activeModalWidget()
        dlg.tabs.setCurrentIndex(1)
        QTest.keyClick(dlg.key, Qt.Key.Key_Y)
        dlg.accept()

    QTimer.singleShot(0, bind)
    sm.edit_row(0, "edit")
    obj = sm.config.mappings[0]
    assert (obj.input_mode, obj.input_mode_before_disabled, obj.keyboard_key) == (
        "disabled",
        "keyboard",
        "Y",
    )
    sm.lists[1].setCurrentItem(sm.lists[1].topLevelItem(0))

    def edit_value():
        dlg = app.activeModalWidget()
        dlg.value.setValue(-0.125)
        dlg.accept()

    QTimer.singleShot(0, edit_value)
    sm.edit_row(1, "edit")
    assert sm.config.outputs[0].value == -0.125
    sm.close()


def test_arm_independent_axes_and_gaps(app):
    from bci_control_signal.keyboard.qt_traces import Traces
    samples=[dict(timestamp=t,position=[v,0,0],joint_deg=[v]*7,control_source='sdk') for t,v in [(1,100),(17,.003),(17.2,.004),(19,.005),(19.2,.006),(21,50)]]
    source=SimpleNamespace(snapshot=lambda:(samples,''),gripper_snapshot=lambda:[])
    win=Traces(None,source,['forward'])
    win.show();app.processEvents();win.sample([],19.98);win.sample(['forward'],20);win.render(20)
    def texts(chart):
        return [o['text'] for kind,_,o in chart.items if kind=='text']
    assert len(win.charts)==11 and all(c.isVisible() for c in win.charts)
    assert {'6.000','X (mm)','sdk','-15s','0s'}<=set(texts(win.charts[0]))
    assert len([1 for kind,_,o in win.charts[0].items if kind=='line' and o.get('width')==1.5])==2
    assert '0.006' in texts(win.charts[9]) and 'J7 (°)' in texts(win.charts[9])
    assert '暂无夹爪记录（非实测）' in texts(win.charts[10])
    win.sample({'stick_up':.45,'click':1},20.015);win.render(20.1)
    assert [s for t,s in win.history]==[{}, {'forward':1}, {'stick_up':.45,'click':1}]
    assert any(kind=='line' and len(points)>=12 for kind,points,_ in win.keys.items)
    assert win.keys.isVisible() and all(c.isVisible() for c in win.charts)
    assert '非实测' in ''.join(texts(win.keys)) and 'stick_up' in win.legend.text()
    assert 'click' in win.legend.text() and 'forward' not in win.legend.text()
    win.sample({'stick_up':0, 'click':0},20.2);win.render(20.2)
    assert win.legend.text() == ''
    assert any(kind=='line' and options.get('width')==2 for kind,_,options in win.keys.items)
    win.close()


def test_arm_key_groups_follow_signal_state(app):
    import json
    from pathlib import Path
    from bci_control_signal.keyboard.qt_arm import KeyGroups
    from bci_control_signal.keyboard.state import SignalState
    mapping=json.loads((Path(__file__).parents[1]/'bci_control_signal/keyboard/tasks/arm_reach.json').read_text())['mappings']
    state=SignalState(mapping)
    groups=KeyGroups(mapping)
    assert {'j7_ccw', 'j7_cw'} <= groups.keys.keys()
    assert len(groups.keys)==14
    for key in ('Up','q'):
        state.key_down(key)
    groups.update_active(state.active)
    assert {s for s,(cap,) in groups.keys.items() if cap.property('held')}=={'ascend','flange_pitch_up'}
    state.release_all();groups.update_active(state.active)
    assert not any(cap.property('held') for caps in groups.keys.values() for cap in caps)
    groups.close()


def test_keyboard_legends_and_header(app):
    from bci_control_signal.keyboard.qt_arm import KeyGroups, TOOL_MAPPING
    from bci_control_signal.keyboard.qt_mode_button import ModeButton
    mode = ModeButton(index=1)
    header = mode.header_row()
    assert header.itemAt(1).widget() is mode
    assert mode.text() == '⇄' and '9路' in mode.title
    mode.click()
    assert '5路' in mode.title
    groups = KeyGroups(TOOL_MAPPING)
    groups.set_scheme(TOOL_MAPPING, mode=1)
    assert set(groups.keys) == {spec['signal'] for spec in TOOL_MAPPING.values()}
    groups.set_scheme({'Left': 'dec', 'Right': 'inc'}, hidden=True)
    assert set(groups.keys) == {'dec', 'inc'}
    assert all(cap.property('keycap') for caps in groups.keys.values() for cap in caps)


def test_window_arrow_keys_reach_controller_instead_of_scrolling(app):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QScrollArea, QWidget
    from bci_control_signal.qt_ui import PassiveScrollArea, Window

    win = Window("RM75 键盘控制器")
    win.resize(400, 240)
    inner_scroll = PassiveScrollArea()
    inner_scroll.setWidgetResizable(True)
    tall = QWidget()
    tall.setMinimumSize(800, 1200)
    inner_scroll.setWidget(tall)
    win.body.addWidget(inner_scroll)

    pressed, released = [], []
    win.on_press = lambda e: pressed.append(e.keysym)
    win.on_release = lambda e: released.append(e.keysym)
    win.show()
    app.processEvents()

    outer_scroll = win.findChild(QScrollArea)
    assert outer_scroll is not None
    assert outer_scroll.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert inner_scroll.focusPolicy() == Qt.FocusPolicy.NoFocus

    for qt_key, expected in (
        (Qt.Key.Key_Up, "Up"),
        (Qt.Key.Key_Down, "Down"),
        (Qt.Key.Key_Left, "Left"),
        (Qt.Key.Key_Right, "Right"),
    ):
        press_ev = QKeyEvent(QEvent.Type.KeyPress, qt_key, Qt.KeyboardModifier.NoModifier)
        release_ev = QKeyEvent(QEvent.Type.KeyRelease, qt_key, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(inner_scroll, press_ev)
        app.sendEvent(inner_scroll, release_ev)
        assert pressed[-1] == expected
        assert released[-1] == expected

    assert outer_scroll.verticalScrollBar().value() == 0
    assert inner_scroll.verticalScrollBar().value() == 0
    assert inner_scroll.horizontalScrollBar().value() == 0
    win.close()


def test_controller_windows_keep_initial_focus_and_return_from_spinbox(app):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QDoubleSpinBox
    from bci_control_signal.qt_ui import Window

    drone = DroneWindow(SimpleNamespace(task="quadrotor_hover", view_3d=False), LanguageState())
    drone_pressed = []
    drone.on_press = lambda e: drone_pressed.append(e.keysym)
    drone.show()
    app.processEvents()
    assert drone.focusWidget() is drone
    for qt_key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Space):
        app.sendEvent(drone.focusWidget(), QKeyEvent(QEvent.Type.KeyPress, qt_key, Qt.KeyboardModifier.NoModifier))
    assert drone_pressed == ["Up", "Down", "Left", "Right", "space"]
    drone.close()

    win = Window("RM75 键盘控制器")
    gap = QDoubleSpinBox()
    gap.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    gap.lineEdit().setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    gap.lineEdit().returnPressed.connect(win.setFocus)
    win.body.addWidget(gap)
    win.show()
    win.setFocus()
    app.processEvents()
    assert win.focusWidget() is win
    gap.setFocus()
    app.processEvents()
    assert win.focusWidget() is gap
    QTest.keyClick(gap.lineEdit(), Qt.Key.Key_Return)
    app.processEvents()
    assert win.focusWidget() is win
    win.close()
