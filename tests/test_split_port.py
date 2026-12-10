import json
import socket
import struct
from types import SimpleNamespace

from bci_control_signal.fence.geometry import empty_scene
from bci_control_signal.keyboard.data_message_pb2 import data_message
from bci_control_signal.keyboard.protobuf_transport import ProtobufPublisher


def test_tcp_publisher_sends_framed_event():
    with socket.create_server(('127.0.0.1', 0)) as server:
        server.settimeout(2)
        pub = ProtobufPublisher(*server.getsockname())
        try:
            pub.push_sample([json.dumps(dict(signal='idle', task='arm_reach', phase='stop', active=[], source_id='test', sequence=0))])
            sock, _ = server.accept()
            with sock, sock.makefile('rb') as stream:
                length, = struct.unpack('!I', stream.read(4))
                event = data_message.FromString(stream.read(length))
                assert event.decoder.motion.signal == 'idle'
        finally:
            pub.close()


def test_qt_fence_draft_is_not_applied_until_confirmed(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from bci_control_signal.fence.editor import FenceEditor
    from bci_control_signal.qt_ui import application
    from bci_control_signal.keyboard.language import LanguageState

    app = application()
    saved = []
    original = empty_scene()
    editor = FenceEditor(None, original, saved.append, SimpleNamespace(), LanguageState('en'))
    editor.add('extrusion')
    editor.sketch.snapshot()
    errors = []
    editor.error = errors.append
    editor.commit()
    assert errors and not saved and not original['zones']
    editor.sketch.confirm()
    editor.commit()
    assert len(saved) == 1 and len(saved[0]['zones']) == 1
    editor.deleteLater()
    app.processEvents()


def test_fence_preset_fit_shape_and_cancel(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from bci_control_signal.fence.editor import FenceEditor
    from bci_control_signal.qt_ui import application
    from bci_control_signal.keyboard.language import LanguageState
    from PySide6.QtWidgets import QToolButton

    app = application()
    original, saved = empty_scene(), []
    editor = FenceEditor(None, original, saved.append, SimpleNamespace(), LanguageState('zh'))
    editor.show()
    editor.left_default()
    zone = editor.zone()
    assert (zone['kind'], zone['color'], zone['height_mm']) == ('extrusion', 'red', [1270])
    assert '草稿预览，尚未应用' in editor.status.text()
    assert '接收端未确认' in editor.status.text()
    assert editor.ax.get_zlim()[1] >= 1200
    exact = next(b for b in editor.findChildren(QToolButton) if b.text() == '精确数值')
    exact.click(); assert editor.fields[0].isVisible()
    editor.kind.setCurrentIndex(0)
    assert editor.zone()['kind'] == 'sphere' and 'polygon_mm' not in editor.zone()
    editor.reject()
    assert not saved and not original['zones']
    editor.deleteLater(); app.processEvents()
