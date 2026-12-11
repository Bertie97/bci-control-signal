import copy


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
        ui.choose('policy_type', 'none'); assert ui.graph_box.isHidden()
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
