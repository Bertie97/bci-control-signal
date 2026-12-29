import asyncio
import time
from types import SimpleNamespace
from unittest.mock import Mock

import trustme
import pytest

from bci_control_signal.manual_source import LABELS, ManualSource
from bci_control_signal.sm_bridge.tls_runtime import _read_input


@pytest.mark.parametrize(('error', 'hint'), [(TimeoutError(), '超时'), (ConnectionRefusedError(), '拒绝')])
def test_connection_failure_names_endpoint_and_cause(monkeypatch, error, hint):
    from bci_control_signal.sm_bridge.tls_runtime import _connect_tls
    async def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(asyncio, 'open_connection', fail)
    with pytest.raises(ConnectionError) as caught:
        asyncio.run(_connect_tls('localhost', 15215, None, 'input.local', 1., '连接上游'))
    assert all(token in str(caught.value) for token in ('连接上游', 'localhost:15215', 'input.local', hint))


def test_invalid_ca_identifies_file(tmp_path):
    for name in ('terminal.key', 'terminal.crt', 'rootCA.crt'):
        (tmp_path/name).write_text('invalid')
    with pytest.raises(OSError) as err:
        ManualSource('127.0.0.1', 0, tmp_path, 'keyboard')
    assert str(tmp_path/'rootCA.crt') in str(err.value) and 'PEM' in str(err.value)


def test_missing_identity_lists_paths_before_connecting(tmp_path):
    from bci_control_signal.mtls import probe_upstream_mtls
    (tmp_path / 'terminal.key').touch()
    with pytest.raises(FileNotFoundError) as err:
        ManualSource('127.0.0.1', 0, tmp_path, 'keyboard')
    ok, detail = probe_upstream_mtls(tmp_path, 'localhost')
    assert not ok
    for text in (str(err.value), detail):
        assert str(tmp_path / 'rootCA.crt') in text
        assert str(tmp_path / 'terminal.crt') in text
        assert 'terminal.key' not in text


def test_keyboard_publication_window_modes_and_tls(monkeypatch, tmp_path):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication, QPushButton
    import sys
    from bci_control_signal.keyboard import qt_arm, keyboard_lsl
    from bci_control_signal.qt_manual_source import SourceTLSPanel
    existing = set(QApplication.topLevelWidgets()) if QApplication.instance() else set()

    def exercise(app):
        win = next(w for w in app.topLevelWidgets() if w not in existing and isinstance(w, qt_arm.Window) and w.isVisible())
        assert win.findChild(qt_arm.Library) is not None
        panel = win.findChild(SourceTLSPanel)
        assert {'生成证书申请', '打开身份文件夹'} <= {b.text() for b in panel.findChildren(QPushButton)}
        mode = win.findChild(qt_arm.ModeButton)
        mode.click()
        mode.click()
        assert mode.index == 2
        legends = win.findChild(qt_arm.KeyGroups)
        texts = [label.text() for label, _, _ in legends.labels]
        assert {'位置模式', '姿态模式'} <= set(texts)
        win.close()

    monkeypatch.setattr(QApplication, 'exec', exercise)
    monkeypatch.setattr(sys, 'argv', ['ctrlsignal-keyboard', '--task', 'arm_reach', '--communication', 'smbridge', '--host-certs', str(tmp_path)])
    keyboard_lsl.main()


def test_keyboard_mode_button_cycles_and_restores_after_hold(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from bci_control_signal.keyboard.qt_mode_button import ModeButton
    from bci_control_signal.qt_ui import application

    app = application()
    button = ModeButton()
    button.show()
    app.processEvents()
    for expected in (1, 2, 0):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert button.index == expected and not button.hidden_controls
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    QTest.qWait(710)
    assert button.hidden_controls
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
    assert button.hidden_controls and button.index == 0
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert not button.hidden_controls and button.index == 0
    button.close()


@pytest.mark.parametrize('forward_feedback', [True, False])
@pytest.mark.parametrize('drone', [True, False])
def test_keyboard_relay_preserves_original_frames(tmp_path, monkeypatch, forward_feedback, drone):
    import json
    import ssl
    import struct
    import threading
    from bci_control_signal.manual_source import KeyboardPublisher
    from bci_control_signal.mtls import DEFAULT_SERVER_NAME
    from bci_control_signal.keyboard.protobuf_transport import payload_to_message
    from bci_control_signal.sm_bridge.tls_runtime import bridge

    ca = trustme.CA()
    for name, dns in [('host', 'localhost'), ('bridge', 'client'), ('arm', DEFAULT_SERVER_NAME)]:
        path = tmp_path / name
        path.mkdir()
        cert = ca.issue_cert(dns)
        ca.cert_pem.write_to_path(path / 'rootCA.crt')
        cert.cert_chain_pems[0].write_to_path(path / 'terminal.crt')
        cert.private_key_pem.write_to_path(path / 'terminal.key')
    pub = KeyboardPublisher()
    from unittest.mock import Mock
    feedback = Mock()
    pub.source = ManualSource('127.0.0.1', 0, tmp_path/'host', 'keyboard', keyboard=True, feedback=feedback)

    async def exercise():
        received = asyncio.Queue()
        async def read(reader, writer):
            try:
                while True:
                    size, = struct.unpack('!I', await reader.readexactly(4))
                    await received.put(await reader.readexactly(size))
                    raw = b'{"event":"control_status"}'
                    writer.write(struct.pack('!I',len(raw))+raw)
                    await writer.drain()
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        if drone:
            ctx.set_alpn_protocols(['drone-telemetry/1'])
        ctx.load_cert_chain(tmp_path/'arm/terminal.crt', tmp_path/'arm/terminal.key')
        ctx.load_verify_locations(str(tmp_path/'arm/rootCA.crt'))
        ctx.verify_mode = ssl.CERT_REQUIRED
        async with await asyncio.start_server(read, '127.0.0.1', 0, ssl=ctx) as server:
            path = tmp_path/'bridge'
            args = SimpleNamespace(keyboard_relay=True, upstream_feedback=forward_feedback, host='127.0.0.1', port=pub.source.port,
                server_name='localhost', certs=path, arm_ca=path/'rootCA.crt', arm_cert=path/'terminal.crt',
                arm_key=path/'terminal.key', arm_host='127.0.0.1', arm_port=server.sockets[0].getsockname()[1], arm_password='')
            stop = threading.Event()
            task = asyncio.create_task(bridge(args, '', stop=stop))
            try:
                async with asyncio.timeout(3):
                    while not pub.source.connected:
                        if task.done(): await task
                        await asyncio.sleep(.01)
                    for signal, phase in [('control_session','alive'), ('forward','start'), ('forward','stop')]:
                        packet = dict(task='arm_reach', timestamp=time.time(), source_id='fixture', signal=signal, sequence=1,
                                      phase=phase, manual_rates=[40,.3,5000], active=['forward'] if phase=='start' else [])
                        if signal=='control_session': packet.update(transport='sdk', fence_scene={'zones': []})
                        if drone:
                            packet['task'] = 'quadrotor_hover'
                            for key in ('transport', 'fence_scene', 'manual_rates'):
                                packet.pop(key, None)
                        pub.push_sample([json.dumps(packet)])
                        assert await received.get() == payload_to_message(packet).SerializeToString()
                    if forward_feedback:
                        while feedback.call_count != 3:
                            await asyncio.sleep(.01)
                        feedback.assert_called_with('{"event":"control_status"}')
                    else:
                        await asyncio.sleep(.1)
                        feedback.assert_not_called()
            finally:
                stop.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    try:
        asyncio.run(exercise())
    finally:
        pub.close()


def test_source_identity_and_address_selection(monkeypatch, tmp_path):
    from cryptography import x509
    from cryptography.x509.oid import ExtendedKeyUsageOID
    from bci_control_signal.mtls import generate_upstream_request
    from bci_control_signal.qt_manual_source import SourceTLSPanel, application

    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = application()
    panel = SourceTLSPanel(SimpleNamespace(host_certs=tmp_path, listen_host='127.0.0.1'))
    panel.refresh_hosts(panel.host.currentData())
    assert panel.host.currentData() == '127.0.0.1'
    assert panel.host.findData('0.0.0.0') >= 0
    _, path = generate_upstream_request(tmp_path, name='input-host', server=True)
    csr = x509.load_pem_x509_csr(path.read_bytes())
    assert csr.is_signature_valid
    assert ExtendedKeyUsageOID.SERVER_AUTH in csr.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert x509.DNSName('input-host') in csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    with pytest.raises(FileExistsError):
        generate_upstream_request(tmp_path, server=True)
    panel.refresh_identity()
    assert panel.identity.text() == '等待签发'
    assert not panel.generate.isEnabled()
    panel.close()


def test_default_joystick_panels_fit(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QScrollArea
    from bci_control_signal.joystick.qt_gui import JoystickWindow, application

    app = application()
    window = JoystickWindow()
    try:
        window.show()
        app.processEvents()
        scroll = window.findChild(QScrollArea)
        assert window.transport_combo.currentData() == 'smbridge'
        assert window._downstream_mtls is None
        assert window.publication_label.text() == '未发布'
        assert scroll.verticalScrollBar().maximum() == scroll.horizontalScrollBar().maximum() == 0
    finally:
        window.close()


@pytest.mark.parametrize('virtual', [False, True])
def test_gamepad_home_is_stop_only(monkeypatch, virtual):
    from unittest.mock import Mock
    from bci_control_signal.joystick import qt_gui as gui

    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = gui.application()
    window = gui.JoystickWindow(SimpleNamespace(gamepad=True))
    try:
        window._timer.stop()
        physical = {'left_stick_up': 1.}
        monkeypatch.setattr(window._usb, 'poll', lambda _: physical)
        source = Mock()
        window._manual_source = source
        if virtual:
            window._virtual_sample = {'home': 1.}
        else:
            physical['home'] = 1.
            window._virtual_sample = {'a': 1.}
        window._tick()
        window._tick()
        window._toggle_transport()
        source.close.assert_called_once()
        source.update_fields.assert_not_called()
        physical.clear()
        window._virtual_input(None)
        assert window._manual_source is None
        assert window.publication_label.text() == '未发布'
    finally:
        window.close()


def test_joystick_downstream_clicks_preserve_window_and_rates(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from bci_control_signal.joystick import qt_gui as gui

    app = gui.application()
    window = gui.JoystickWindow(SimpleNamespace(transport='paired'))
    try:
        window.show()
        window._timer.stop()
        fields = window._downstream_mtls
        fields.retry.stop()
        app.processEvents()
        size = window.size()
        fields.advanced_toggle.click()
        app.processEvents()
        assert window.size() == size
        fields.advanced_toggle.click()
        fields._set_indicator(True, 'localhost', 18765)
        app.processEvents()
        assert window.size() == size
        monkeypatch.setattr(fields, 'validate_and_build', lambda: SimpleNamespace(
            host='localhost', port=18765, ca_path=None, cert_path=None, key_path=None, password=''))
        channel = Mock()
        monkeypatch.setattr(gui, 'ArmMTLSTransport', lambda *a, **k: channel)
        for slider, value in zip(window.speeds.sliders, [85, 430, 10000]):
            slider.setValue(value)
        telemetry = SimpleNamespace(control_status={'timestamp': time.time(), 'manual_limits': [30, .2, 8000]}, close=lambda: None)
        monkeypatch.setattr(window, '_telemetry', telemetry)
        for connected in (True, False):
            window.tx_connect_btn.click()
            app.processEvents()
            assert (window._arm_transport is not None) == connected
            window._tick()
            assert window.speeds.values() == [85, .43, 10000]
            assert window.size() == size
        assert channel.send_action.call_args.kwargs['manual_rates'] == [30, .2, 8000]
        assert window.speeds.output_values(None) == [30, .2, 8000]
    finally:
        window.close()


@pytest.fixture
def manual_certs(tmp_path):
    ca = trustme.CA()
    for folder, name in [('host', 'localhost'), ('bridge', 'bridge')]:
        path = tmp_path / folder
        path.mkdir()
        cert = ca.issue_cert(name)
        ca.cert_pem.write_to_path(path / 'rootCA.crt')
        cert.cert_chain_pems[0].write_to_path(path / 'terminal.crt')
        cert.private_key_pem.write_to_path(path / 'terminal.key')
    return tmp_path


def test_publication_immediate_restart_after_server_close(manual_certs):
    from bci_control_signal.sm_bridge.tls_runtime import _open_input

    def publish(port):
        return ManualSource('0.0.0.0', port, manual_certs/'host', 'manual-gamepad')

    source = publish(0)
    port = source.port
    args = SimpleNamespace(host='127.0.0.1', port=port, server_name='localhost', certs=manual_certs/'bridge')

    async def stop_while_connected():
        reader, writer = await _open_input(args, '')
        try:
            await reader.readexactly(4)
            source.close()
            await reader.read()  # EOF from the publisher, not a client-initiated disconnect.
        finally:
            writer.close()
            await writer.wait_closed()

    try:
        with pytest.raises(OSError, match='地址已在使用|Address already in use'):
            publish(port)
        asyncio.run(asyncio.wait_for(stop_while_connected(), 3))
    finally:
        source.close()
    publish(port).close()


def test_classification_feedback_burst(manual_certs, monkeypatch):
    import json
    import struct
    from bci_control_signal.sm_bridge.peripheral_v1_pb2 import Envelope, DEC_LIVE_STATUS
    from bci_control_signal.sm_bridge.tls_runtime import _open_input, node

    received = []
    outlet = SimpleNamespace(push_sample=lambda row: received.append(json.loads(row[0])['seq']))
    monkeypatch.setattr('bci_control_signal.manual_source._telemetry_outlet', lambda _: outlet)
    source = ManualSource('127.0.0.1', 0, manual_certs/'host', 'manual-joystick')
    args = SimpleNamespace(host='127.0.0.1', port=source.port, server_name='localhost', certs=manual_certs/'bridge')

    async def exercise():
        reader, writer = await _open_input(args, '')
        async def read_packet():
            size, = struct.unpack('<I', await reader.readexactly(4))
            return await reader.readexactly(size)
        try:
            await read_packet()  # Authorization
            await read_packet()  # First input
            for i in range(96):
                packet = Envelope(send_from=node.NODE_ROBOTARM)
                packet.decoder.type = DEC_LIVE_STATUS
                packet.decoder.classification.stream.extra['arm_feedback'] = json.dumps(dict(seq=i,pad='x'*16384))
                raw = packet.SerializeToString()
                writer.write(struct.pack('<I', len(raw)) + raw)
            await writer.drain()
            await read_packet()
            while len(received) < 96:
                await asyncio.sleep(.01)
            assert received == list(range(96))
        finally:
            writer.close()
            await writer.wait_closed()
    try:
        asyncio.run(asyncio.wait_for(exercise(), 2))
    finally:
        source.close()


@pytest.mark.parametrize('name,labels,values', [
    ('manual-joystick', ('dx','dy','click'), (-.5,.75,1.)),
    ('manual-gamepad', ('dx','dy','dz','dtheta','dpsi'), (.3,-.4,-.2,-.5,.25)),
])
def test_bridge_reads_signed_regression_then_stale_zero(manual_certs, name, labels, values):
    from bci_control_signal.spatial_input import digital_velocity
    axes = (('left','right'), ('down','up'), ('back','front'))
    assert digital_velocity({'left','up','front'}, axes) == pytest.approx((-.57735027,.57735027,.57735027))
    source = ManualSource('127.0.0.1', 0, manual_certs/'host', name,
                          labels=labels, regression=True)
    args = SimpleNamespace(host='127.0.0.1', port=source.port, server_name='localhost', certs=manual_certs/'bridge')
    seen = []
    class Complete(Exception):
        pass
    def sample(stream, received):
        assert stream.is_value == (True,) * len(labels)
        assert tuple(received) == labels
        seen.append(tuple(received.values()))
        if len(seen) == 1:
            assert seen[-1] == (0.,) * len(labels)
            source.update_fields(dict(zip(labels, values, strict=True)))
        elif seen[-1] == (0.,) * len(labels) and any(row == pytest.approx(values) for row in seen):
            raise Complete
    try:
        with pytest.raises(Complete):
            asyncio.run(asyncio.wait_for(_read_input(args, '', sample, lambda _: None), 3))
    finally:
        source.close()


def test_gamepad_glove_bridge_routes_raw_inputs_and_releases(manual_certs, monkeypatch):
    from threading import Event
    from bci_control_signal.joystick.gamepad_widget import GAMEPAD_FIELDS
    from bci_control_signal.sm_bridge import tls_runtime as rt
    from bci_control_signal.sm_bridge.control_profiles import FINGER_ACTIONS, apply_profile

    cfg = rt.default_tls_config()
    apply_profile(cfg, 'gamepad_glove')
    source = ManualSource('127.0.0.1', 0, manual_certs/'host', 'manual-gamepad', labels=GAMEPAD_FIELDS)
    args = SimpleNamespace(host='127.0.0.1', port=source.port, server_name='localhost', certs=manual_certs/'bridge', mapping=None)
    stop = Event()
    seen = []
    class Channel:
        fields = ('IDLE', *FINGER_ACTIONS)
        descriptions = {}
        glove_hands = {'left','right'}
        def send(self, _, *, glove_commands):
            seen.append(glove_commands)
            if len(seen) == 1:
                source.update_fields({'left_stick_down':.4, 'left_stick_left':.3, 'r2':.1})
            elif glove_commands == {'left':'thumb_bend', 'right':'middle_bend'}:
                source.update_fields({})
            elif len(set(tuple(sorted(v.items())) for v in seen)) > 1 and set(glove_commands.values()) == {'IDLE'}:
                stop.set()
        def close(self): pass
    monkeypatch.setattr(rt, 'ArmChannel', lambda _: Channel())
    try:
        asyncio.run(asyncio.wait_for(rt.bridge(args, '', stop=stop, config=cfg), 4))
        assert seen[0] == seen[-1] == {'left':'IDLE', 'right':'IDLE'}
        assert {'left':'thumb_bend', 'right':'middle_bend'} in seen
    finally:
        source.close()


def test_bridge_reads_manual_input_and_stale_idle(manual_certs):
    tmp_path = manual_certs
    source = ManualSource('127.0.0.1', 0, tmp_path / 'host', 'manual-joystick')
    assert not source.connected
    args = SimpleNamespace(host='127.0.0.1', port=source.port, server_name='localhost', certs=tmp_path / 'bridge')

    async def receive():
        seen = []

        def sample(stream, scores):
            assert source.connected
            assert stream.action_names == LABELS
            assert stream.source_id == 'manual-joystick'
            seen.append(max(scores, key=scores.get))
            if seen == ['idle']:
                source.update('W')
            if 'w' in seen and seen[-1] == 'idle':
                raise StopIterationTest

        class StopIterationTest(Exception):
            pass

        try:
            await asyncio.wait_for(_read_input(args, '', sample, lambda _: None), 3)
        except StopIterationTest:
            async with asyncio.timeout(3):
                while source.connected:
                    await asyncio.sleep(.02)
            return
        raise AssertionError('stream ended prematurely')

    try:
        asyncio.run(receive())
    finally:
        source.close()
