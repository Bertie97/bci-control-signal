import copy


def test_tls_error_detail_listener_lock_and_tolerance(tmp_path):
    from bci_control_signal.qt_ui import application
    from bci_control_signal.sm_bridge.qt_gui import BridgeGUI
    from bci_control_signal.sm_bridge.tls_runtime import default_tls_config
    app = application()
    cfg = default_tls_config()
    ui = BridgeGUI(cfg)
    try:
        detail = 'ValueError · stale or future gamepad timestamp'
        ui.connection_status = 'publish_blocked', detail
        ui.render_connection()
        assert detail not in ui.status.text() and detail in ui.status.toolTip()
        assert ui.tolerance_box.currentData() == 2
        assert [ui.tolerance_box.itemText(i) for i in range(4)] == ['x1','x2','x5','x10']
        ui.tolerance_box.activated.emit(2)
        path = tmp_path/'bridge.json'
        cfg.save(path)
        assert cfg.load(path).latency_multiplier == 5
        from concurrent.futures import Future
        ui.listener = Future()
        ui.refresh()
        assert ui.header_start.isEnabled()
        ui.worker = object()
        ui.refresh()
        assert not ui.header_start.isEnabled()
        ui.finished()
        assert not ui.header_start.isEnabled()
        ui.toggle_listener()
        assert not ui.listener.cancelled()
        ui.listener.set_result(None)
        ui.redraw()
        assert ui.header_start.isEnabled()
        assert ui.header_start.text() == '启动监听'
    finally:
        ui.worker = ui.listener = None
        ui.close()


def test_manual_publish_stop_unlocks_active_listener():
    from concurrent.futures import Future
    from threading import Event
    from bci_control_signal.qt_ui import application
    from bci_control_signal.sm_bridge.qt_gui import BridgeGUI
    from bci_control_signal.sm_bridge.tls_runtime import default_tls_config

    app = application()
    ui = BridgeGUI(default_tls_config())
    try:
        ui.listener = Future()
        ui.worker = object()
        ui.stop = Event()
        ui.refresh()
        ui.start.click()
        assert ui.stop.is_set()
        assert not ui.header_start.isEnabled()
        ui.finished()
        assert ui.header_start.isEnabled()
        assert ui.header_start.text() == '停止监听'
        assert not ui.listener.done()
        ui.header_start.click()
        assert ui.listener.cancelled()
    finally:
        ui.worker = ui.listener = None
        ui.close()


def test_output_colors_are_distinct_and_persistent(tmp_path):
    from bci_control_signal.sm_bridge.bridge import ActionMapping, BridgeConfig, OutputSignal, sync_outputs

    names = [f's{i}' for i in range(16)]
    cfg = BridgeConfig(mappings=[ActionMapping(s, 'left', s) for s in names],
                       outputs=[OutputSignal(names[-1], '', 1., color='#167D8D')])
    sync_outputs(cfg, {})
    colors = [row.color for row in cfg.outputs]
    assert len({color.lower() for color in colors}) == len(names)
    assert colors[-1] == '#167D8D'
    path = tmp_path / 'colors.json'
    cfg.save(path)
    loaded = BridgeConfig.load(path)
    sync_outputs(loaded, {})
    assert [row.color for row in loaded.outputs] == colors


def test_unique_command_matching_and_state_roundtrip(tmp_path):
    from bci_control_signal.sm_bridge.bridge import (
        ActionMapping, BridgeConfig, build_policy, match_command, state_scores, sync_outputs,
    )
    catalog = {name: (name, 1.) for name in ('IDLE', 'control:tool_left', 'control:yaw_left', 'action:click')}
    assert match_command('left', catalog) == ''
    assert match_command('up', ['setup']) == ''
    cfg = BridgeConfig(mappings=[ActionMapping(name, 'left', name) for name in ('idle', 'tool_left', 'click')])
    cfg.policy_config.update(state_inputs={'idle': 'idle', 'go': 'tool_left'}, graph_edited=True,
                             transitions=[dict(source='idle', target='go', condition_config=dict(time_window_s=0.,
                                 conditions=[dict(variable='P_target', operator='≥', threshold=.6)]))])
    sync_outputs(cfg, catalog)
    assert [r.action for r in cfg.outputs] == ['IDLE', 'control:tool_left']
    cfg.outputs[1].automatic = False
    cfg.outputs[1].value_input = 'click'
    path = tmp_path / 'states.json'
    cfg.save(path)
    loaded = BridgeConfig.load(path)
    assert loaded == cfg
    policy = build_policy(loaded)
    assert policy.update({'tool_left': .8}, 0., stale=False) == 'go'
    assert policy.update({}, 1., stale=True) == 'idle'


def test_continuous_endpoint_and_intermediate_state():
    from bci_control_signal.sm_bridge.bridge import ActionMapping, BridgeConfig, build_policy, condition_states
    from bci_control_signal.sm_bridge.evidence import condition
    inputs = ('idle','speed','aux')
    cfg = BridgeConfig(mappings=[ActionMapping(s,'left',s) for s in inputs])
    cfg.policy_config.update(graph_edited=True, input_kind='value', state_inputs={'idle':'idle','drive':'speed','hold':''},
        transitions=[dict(source=a,target=b,condition_config={'conditions':[r]}) for a,b,r in [
            ('idle','drive',condition('V_target','<',-5.,window=0.)),
            ('drive','hold',condition('V_X','>',2.,window=0.,state='aux')),
            ('hold','idle',condition('V_source','≥',0.,window=0.))]])
    assert condition_states(cfg,'idle','drive') == ['idle','drive','aux','hold']
    policy = build_policy(cfg)
    for i, expected in enumerate(('drive','hold','hold')):
        policy.observe({'speed':1.}, i, 2., values={'speed':-12.,'aux':3.,'hold':1.})
        assert policy.update({'speed':1.},i,stale=False) == expected
    assert policy.update({}, 1., stale=True) == 'idle'


def test_operator_workflows_and_certificate_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QSettings, QTimer, Qt
    from PySide6.QtWidgets import QFileDialog, QMessageBox, QPushButton
    from cryptography import x509
    from bci_control_signal.qt_ui import application
    from bci_control_signal.sm_bridge import qt_gui, qt_certificates

    app = application()
    monkeypatch.setattr(qt_gui.LSLValueMonitor, 'start', lambda self: None)
    ui = qt_gui.BridgeGUI()
    ui.show()
    try:
        tree = ui.lists[0]
        tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Unchecked)
        app.processEvents()
        assert tree.topLevelItem(0).text(2) == '禁用'
        tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
        app.processEvents()
        assert tree.topLevelItem(0).text(2).startswith('LSL')
        ui.choose('policy_type', 'none'); assert not ui.graph_box.isHidden()
        ui.choose('policy_type', 'classification_state_machine'); assert not ui.graph_box.isHidden()
        ui.graph.layout_timer.stop()
        app.processEvents()
        baseline = copy.deepcopy(ui.config)
        monkeypatch.setattr(qt_certificates, 'QSettings', lambda *_: QSettings(str(tmp_path/'settings.ini'), QSettings.Format.IniFormat))
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *_: str(tmp_path))
        warnings = []
        monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[-1]))
        monkeypatch.setattr(QMessageBox, 'information', lambda *_: None)
        observed = []

        def exercise_cert_dialog(parent_dlg):
            cert_dlg = app.activeModalWidget()
            try:
                observed.append(cert_dlg.windowTitle())
                cert_dlg.generate()
                cert_dlg.password.setText('offline-test')
                cert_dlg.confirm.setText('offline-test')
                cert_dlg.generate()
            finally:
                cert_dlg.reject()
                parent_dlg.reject()

        def exercise():
            dlg = app.activeModalWidget()
            observed.append(dlg.windowTitle())
            adv_btn = next(b for b in dlg.findChildren(QPushButton) if '高级配置' in b.text())
            adv_btn.click()
            gen_btn = next(b for b in dlg.findChildren(QPushButton) if 'CSR' in b.text())
            QTimer.singleShot(0, lambda: exercise_cert_dialog(dlg))
            gen_btn.click()

        QTimer.singleShot(0, exercise); ui.certificates.click()
        assert observed == ['TLS 连接与配对', 'TLS 证书'] and len(warnings) == 1
        assert x509.load_pem_x509_csr((tmp_path/'arm-01/terminal.csr').read_bytes()).is_signature_valid
        assert b'ENCRYPTED PRIVATE KEY' in (tmp_path/'arm-01/terminal.key').read_bytes()
        assert ui.config == baseline and not ui.worker
    finally:
        ui.close()


def test_local_auto_pairing_generates_valid_mtls_bundle(tmp_path):
    from bci_control_signal.mtls import build_local_mtls_config, ensure_local_pairing, build_client_context

    bundle = ensure_local_pairing(tmp_path)
    for key in ('ca_path', 'cert_path', 'key_path', 'server_cert_path', 'server_key_path'):
        assert bundle[key].is_file()
    cfg = build_local_mtls_config(directory=tmp_path)
    ctx = build_client_context(cfg.ca_path, cfg.cert_path, cfg.key_path, cfg.password)
    assert ctx is not None


def test_upstream_request_generation_and_status(tmp_path):
    from cryptography import x509
    from bci_control_signal.mtls import generate_upstream_request, upstream_identity_status

    state, target = upstream_identity_status(tmp_path)
    assert state == 'missing' and target == tmp_path

    key_path, csr_path = generate_upstream_request(tmp_path, name='arm-bridge-01', password=None)
    assert key_path == tmp_path / 'smbridge.key' and key_path.is_file()
    assert csr_path == tmp_path / 'smbridge.csr' and csr_path.is_file()
    assert b'PRIVATE KEY' in key_path.read_bytes()
    assert x509.load_pem_x509_csr(csr_path.read_bytes()).is_signature_valid

    state, _ = upstream_identity_status(tmp_path)
    assert state == 'pending'

    (tmp_path / 'rootCA.crt').write_text('ca', encoding='utf-8')
    (tmp_path / 'smbridge.crt').write_text('cert', encoding='utf-8')
    state, _ = upstream_identity_status(tmp_path)
    assert state == 'ready'


def test_tls_dialog_displays_auth_status_and_error_reason(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QDialog, QFormLayout, QLabel
    from bci_control_signal.qt_ui import application
    from bci_control_signal import qt_mtls

    app = application()
    dlg = QDialog()
    form = QFormLayout(dlg)

    monkeypatch.setattr(qt_mtls, 'probe_peripheral_mtls', lambda cfg, timeout=0.15: (False, 'self-signed certificate in certificate chain'))
    fields = qt_mtls.DownstreamMTLSFields(dlg, form, False)
    assert '证书认证失败' in fields.status_label.text()
    assert not fields.error_label.isHidden()
    assert 'self-signed certificate in certificate chain' in fields.error_label.text()
    assert not fields.retry.isActive()

    dlg.show()
    monkeypatch.setattr(qt_mtls, 'probe_peripheral_mtls', lambda cfg, timeout: (False, ConnectionRefusedError(111, 'Connection refused')))
    assert not fields.refresh_connection_status()
    assert '下游不可达' in fields.status_label.text()
    assert '尚未进行证书认证' in fields.error_label.text()
    assert fields.retry.isActive()

    monkeypatch.setattr(qt_mtls, 'probe_peripheral_mtls', lambda cfg, timeout=0.15: (True, ''))
    fields.retry.timeout.emit()
    assert not fields.retry.isActive()
    assert '证书认证成功' in fields.status_label.text()
    assert fields.error_label.isHidden()
    dlg.close()
    app.processEvents()


def test_multiport_probe_retries_refused_endpoint(monkeypatch):
    from PySide6.QtWidgets import QDialog, QFormLayout
    from bci_control_signal.qt_ui import application
    from bci_control_signal.sm_bridge import qt_tls

    app = application()
    dlg = QDialog()
    calls = []
    def probe(peer, timeout):
        calls.append(peer.port)
        return (False, ConnectionRefusedError('refused')) if calls == [18765, 18775] else (True, '')
    monkeypatch.setattr(qt_tls, 'probe_pairing', probe)
    fields = qt_tls.DownstreamMTLSFields(dlg, QFormLayout(dlg), False, host='test',
        port='18765/18775', multi_port=True,
        probe=lambda cfg, timeout: qt_tls.probe_outputs(cfg, timeout, keyboard_relay=False))
    try:
        assert fields.retry.isActive() and 'test:18775' in fields.error_label.text()
        dlg.show()
        fields.retry.timeout.emit()
        assert calls == [18765, 18775] * 2
        assert not fields.retry.isActive() and '证书认证成功' in fields.status_label.text()
    finally:
        dlg.close()
        app.processEvents()


def test_select_upstream_source_loads_dynamic_classes(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from types import SimpleNamespace
    from bci_control_signal.qt_ui import application
    from bci_control_signal.sm_bridge import qt_gui
    from bci_control_signal.sm_bridge.tls_runtime import default_tls_config
    from bci_control_signal.sm_bridge.tls_runtime import UpstreamStreamInfo, LiveSources

    app = application()
    monkeypatch.setattr(qt_gui.LSLValueMonitor, 'start', lambda self: None)
    monkeypatch.setattr(qt_gui.LSLValueMonitor, 'close', lambda self: None)

    ui = qt_gui.BridgeGUI(default_tls_config())
    ui.show()
    try:
        assert ui.select_source.isVisible()
        assert not ui.select_source.isEnabled()
        assert not ui.edit_catalog()
        ui.apply_config(default_tls_config())
        assert not ui.edit_catalog()
        assert '选取数据源' in ui.select_source.text()
        stream = UpstreamStreamInfo(
            stream_session=b'1' * 16,
            source_id='emg_decoder_01',
            name='EMG Stream',
            model_type='svm',
            model_version='2.1',
            action_names=('idle', 'fist', 'open_palm', 'pinch'),
            nominal_srate=50.0,
        )
        ui.live_sources = LiveSources()
        ui.refresh()
        assert ui.select_source.isEnabled() and not ui.live_sources.streams()
        ui.live_sources.observe(stream)
        ui.live_sources.fields = ('IDLE', 'up', 'action:RemoteOnly')
        ui.redraw()
        assert [o.action for o in ui.config.outputs] == ['IDLE', '', '', '']
        assert set(ui.protocol_catalog) == set(ui.live_sources.fields)
        assert [m.signal for m in ui.config.mappings] == ['idle', 'fist', 'open_palm', 'pinch']
        assert [m.input_value for m in ui.config.mappings] == ['idle', 'fist', 'open_palm', 'pinch']
        assert ui.config.input_rate_hz == 50.0
        assert ui.live_sources.selection()[0] == stream
        assert 'emg_decoder_01' in ui.select_source.text()
        outputs = list(ui.config.outputs)
        def select_classes(dialog):
            _, classes = dialog.findChildren(qt_gui.QListWidget)
            classes.item(1).setCheckState(qt_gui.Qt.CheckState.Unchecked)
            return qt_gui.QDialog.DialogCode.Accepted
        monkeypatch.setattr(qt_gui.QDialog, 'exec', select_classes)
        ui.choose_upstream_source()
        assert [m.signal for m in ui.config.mappings if m.input_mode == 'disabled'] == ['fist']
        assert ui.config.outputs == outputs
    finally:
        ui.close()
        app.processEvents()
