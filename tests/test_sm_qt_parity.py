import copy


def test_operator_workflows_and_certificate_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QSettings, QTimer, Qt
    from PySide6.QtWidgets import QFileDialog, QMessageBox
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
        baseline = copy.deepcopy(ui.config)
        monkeypatch.setattr(qt_certificates, 'QSettings', lambda *_: QSettings(str(tmp_path/'settings.ini'), QSettings.Format.IniFormat))
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *_: str(tmp_path))
        warnings = []
        monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[-1]))
        monkeypatch.setattr(QMessageBox, 'information', lambda *_: None)
        observed = []
        def exercise():
            dlg = app.activeModalWidget()
            try:
                observed.append(dlg.windowTitle()); dlg.generate()
                dlg.password.setText('offline-test'); dlg.confirm.setText('offline-test'); dlg.generate()
            finally:
                dlg.reject()
        QTimer.singleShot(0, exercise); ui.certificates.click()
        assert observed == ['TLS 证书'] and len(warnings) == 1
        assert x509.load_pem_x509_csr((tmp_path/'arm-01/terminal.csr').read_bytes()).is_signature_valid
        assert b'ENCRYPTED PRIVATE KEY' in (tmp_path/'arm-01/terminal.key').read_bytes()
        assert ui.config == baseline and not ui.worker
    finally:
        ui.close()
