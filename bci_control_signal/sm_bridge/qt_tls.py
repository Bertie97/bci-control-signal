"""Session-only settings. Neither QR secrets nor key passwords enter QSettings."""
from types import SimpleNamespace
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QWidget,
)
from ..mtls import default_upstream_identity_dir, discover_upstream_tls_hosts
from ..qt_mtls import DownstreamMTLSFields


def configure(parent, previous, en, *, include_upstream: bool = True):
    t = lambda zh, eng: eng if en else zh
    d = QDialog(parent)
    d.setWindowTitle(t('TLS 连接与配对', 'TLS connections and pairing'))
    d.setMinimumWidth(760)
    form = QFormLayout(d)
    old = previous[0] if previous else None

    host_combo = None
    port = None
    dns = None
    password = None
    certs_dir = default_upstream_identity_dir()

    if include_upstream:
        port = QSpinBox()
        port.setRange(1, 65535)
        port.setValue(old.port if old else 15215)

        host_combo = QComboBox()
        host_combo.setEditable(True)
        host_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        host_row = QWidget(d)
        host_layout = QHBoxLayout(host_row)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.addWidget(host_combo, 1)
        refresh_btn = QPushButton(t('刷新', 'Refresh'))
        host_layout.addWidget(refresh_btn)
        form.addRow(t('上游主机', 'Upstream host'), host_row)
        form.addRow(t('主机端口', 'Host port'), port)

        dns = QLineEdit(old.server_name if old else '')
        form.addRow(t('证书 DNS 名', 'Certificate DNS name'), dns)

        discovered_map: dict[str, tuple[int, str]] = {}

        def refresh_hosts() -> None:
            current = (host_combo.currentData() or host_combo.currentText()).strip() or (old.host if old else '')
            discovered = discover_upstream_tls_hosts(port=port.value(), role='robotarm')
            discovered_map.clear()
            host_combo.blockSignals(True)
            host_combo.clear()
            for item in discovered:
                discovered_map[item.host] = (item.port, item.server_name)
                meta = []
                if item.server_name:
                    meta.append(item.server_name)
                elif item.service_name:
                    meta.append(item.service_name)
                if item.via_mdns:
                    meta.append(f'mDNS:{item.port}')
                label = f"{item.host} ({', '.join(meta)})" if meta else item.host
                host_combo.addItem(label, item.host)
            if current and current not in discovered_map:
                host_combo.addItem(current, current)
            idx = host_combo.findData(current) if current else (0 if host_combo.count() else -1)
            if idx >= 0:
                host_combo.setCurrentIndex(idx)
            elif current:
                host_combo.setEditText(current)
            host_combo.blockSignals(False)
            selected = host_combo.currentData() or host_combo.currentText().strip()
            if selected in discovered_map:
                disc_port, disc_dns = discovered_map[selected]
                port.setValue(disc_port)
                if disc_dns and not dns.text().strip():
                    dns.setText(disc_dns)

        def on_host_changed(index: int) -> None:
            if index < 0:
                return
            selected = host_combo.itemData(index)
            if selected in discovered_map:
                disc_port, disc_dns = discovered_map[selected]
                port.setValue(disc_port)
                if disc_dns:
                    dns.setText(disc_dns)

        host_combo.currentIndexChanged.connect(on_host_changed)
        refresh_btn.clicked.connect(refresh_hosts)
        refresh_hosts()

        open_certs = QPushButton(t('打开身份目录', 'Open identity folder'))
        open_certs.setToolTip(str(certs_dir))

        def open_identity_dir() -> None:
            try:
                certs_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                QMessageBox.warning(d, d.windowTitle(), str(exc))
                return
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(certs_dir))):
                QMessageBox.warning(
                    d,
                    d.windowTitle(),
                    t('无法打开目录：', 'Cannot open folder: ') + str(certs_dir),
                )

        open_certs.clicked.connect(open_identity_dir)
        form.addRow(t('上游 mTLS 身份目录', 'Upstream mTLS identity'), open_certs)

        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t('上游私钥口令', 'Upstream key password'), password)

        divider = QFrame(d)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)
        form.addRow(divider)

    downstream = DownstreamMTLSFields(
        d,
        form,
        en,
        host=old.arm_host if old else '127.0.0.1',
        port=old.arm_port if old else 18765,
        key_path=getattr(old, 'arm_key', None),
        cert_path=getattr(old, 'arm_cert', None),
        ca_path=getattr(old, 'arm_ca', None),
    )

    actions = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    form.addRow(actions)

    built_downstream = []

    def accept() -> None:
        try:
            if include_upstream:
                selected_host = (host_combo.currentData() or host_combo.currentText()).strip()
                if not selected_host or not dns.text().strip():
                    raise ValueError(t('请填写上游主机与证书 DNS 名', 'Upstream host and certificate DNS name are required'))
            built_downstream.clear()
            built_downstream.append(downstream.validate_and_build())
        except (ImportError, ValueError, OSError, KeyError, TypeError) as exc:
            QMessageBox.warning(d, d.windowTitle(), str(exc))
            return
        d.accept()

    actions.accepted.connect(accept)
    actions.rejected.connect(d.reject)
    d.resize(max(780, d.sizeHint().width()), d.sizeHint().height())
    if d.exec() and built_downstream:
        ds = built_downstream[0]
        selected_host = (
            (host_combo.currentData() or host_combo.currentText()).strip()
            if include_upstream and host_combo is not None
            else ''
        )
        return (
            SimpleNamespace(
                host=selected_host,
                port=port.value() if port is not None else 15215,
                server_name=dns.text().strip() if dns is not None else '',
                certs=certs_dir,
                config=None,
                arm_host=ds.host,
                arm_port=ds.port,
                arm_key=ds.key_path,
                arm_cert=ds.cert_path,
                arm_ca=ds.ca_path,
                arm_password=ds.password,
                mapping=None,
            ),
            password.text() if password is not None else '',
        )
    return None
