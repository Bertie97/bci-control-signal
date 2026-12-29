"""Reusable Qt widgets for peripheral downstream mTLS configuration."""

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .mtls import (
    PeripheralMTLSConfig,
    ensure_local_pairing,
    probe_peripheral_mtls,
    read_certificate,
)
from .sm_bridge.qt_certificates import CertificateDialog


class DialogJob:
    """Run serial network checks; deliver only the latest result on the UI thread."""

    def __init__(self, dialog):
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.timer = QTimer(dialog)
        self.timer.setInterval(25)
        self.timer.timeout.connect(self.poll)
        dialog.finished.connect(self.close)

    def invalidate(self):
        self.timer.stop()
        if self.future is not None:
            self.future.cancel()
        self.future = self.callback = None

    def start(self, work, callback):
        self.invalidate()
        self.future = self.pool.submit(work)
        self.callback = callback
        self.timer.start()

    def poll(self):
        if self.future is not None and self.future.done():
            future, callback = self.future, self.callback
            self.invalidate()
            try:
                result = future.result()
            except Exception as exc:
                callback(None, str(exc))
            else:
                callback(result, None)

    def close(self):
        self.invalidate()
        self.pool.shutdown(wait=False, cancel_futures=True)


def reserve_error_space(label):
    label.setFixedHeight(label.fontMetrics().lineSpacing() * 2 + 4)
    policy = label.sizePolicy()
    policy.setRetainSizeWhenHidden(True)
    label.setSizePolicy(policy)


class DownstreamMTLSFields:
    """Unified downstream mTLS form rows shared by arm, drone, and glove panels.

    Defaults to local loopback auto-pairing; manual host/port/certificate controls
    are tucked inside a collapsible Advanced section.
    """

    def __init__(
        self,
        dialog,
        form: QFormLayout,
        en: bool,
        *,
        host: str = "127.0.0.1",
        port: int = 18765,
        key_path: Path | None = None,
        cert_path: Path | None = None,
        ca_path: Path | None = None,
        probe=None,
        async_probe_factory=None,
        multi_port=False,
        resize_on_change: bool = True,
    ) -> None:
        self.dialog = dialog
        self.en = en
        self.probe = probe
        self.probe_factory = async_probe_factory
        self.job = DialogJob(dialog) if async_probe_factory else None
        self.resize_on_change = resize_on_change
        t = lambda zh, eng: eng if en else zh

        local = ensure_local_pairing()
        self.paths: dict[str, Path | None] = {
            "key_path": key_path or local["key_path"],
            "cert_path": cert_path or local["cert_path"],
            "ca_path": ca_path or local["ca_path"],
        }

        summary_container = QWidget(dialog)
        summary_vbox = QVBoxLayout(summary_container)
        summary_vbox.setContentsMargins(0, 0, 0, 0)
        summary_vbox.setSpacing(4)

        summary_row = QWidget(summary_container)
        summary_layout = QHBoxLayout(summary_row)
        summary_layout.setContentsMargins(0, 0, 0, 0)
        summary_layout.setSpacing(6)

        self.indicator = QLabel("●")
        self.indicator.setFixedWidth(14)
        summary_layout.addWidget(self.indicator)

        self.status_label = QLabel()
        self.status_label.setToolTip(str(local["dir"]))
        summary_layout.addWidget(self.status_label, 1)

        probe_btn = QPushButton(t("检测", "Check"))
        summary_layout.addWidget(probe_btn)

        reset_btn = QPushButton(t("重置本地证书", "Reset local certs"))
        summary_layout.addWidget(reset_btn)

        self.advanced_toggle = QPushButton(t("高级配置 ▸", "Advanced ▸"))
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setChecked(False)
        summary_layout.addWidget(self.advanced_toggle)
        summary_vbox.addWidget(summary_row)

        self.error_label = QLabel(summary_container)
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet("color: #c24141; font-size: 11px;")
        self.error_label.setVisible(False)
        if self.job:
            reserve_error_space(self.error_label)
        summary_vbox.addWidget(self.error_label)

        self.summary_container = summary_container
        form.addRow(t("下游连接", "Downstream"), summary_container)

        self.advanced_box = QWidget(dialog)
        adv_form = QFormLayout(self.advanced_box)
        adv_form.setContentsMargins(0, 4, 0, 0)
        self.advanced_box.setVisible(False)

        self.host = QLineEdit(host)
        adv_form.addRow(t("外设地址", "Peripheral host"), self.host)

        self.multi_port = multi_port
        if multi_port:
            self.port = QLineEdit(str(port))
            self.port.setPlaceholderText('18765/18775')
        else:
            self.port = QSpinBox()
            self.port.setRange(1, 65535)
            self.port.setValue(port)
        adv_form.addRow(t("外设端口", "Peripheral port"), self.port)

        generate = QPushButton(t("生成下游密钥和 CSR…", "Generate client key and CSR…"))
        generate.clicked.connect(lambda: CertificateDialog(dialog, en).exec())
        adv_form.addRow(generate)

        filters = {
            "key_path": "Key (*.key *.pem)",
            "cert_path": "Certificate (*.crt *.png *.jpg *.jpeg)",
            "ca_path": "CA (*.crt *.pem)",
        }
        self._picker_buttons: dict[str, QPushButton] = {}

        def add_picker(key: str, label: str) -> None:
            current = self.paths[key]
            button = QPushButton(current.name if current else t("选择…", "Select…"))
            if current:
                button.setToolTip(str(current))
            self._picker_buttons[key] = button
            adv_form.addRow(label, button)

            def choose() -> None:
                value = QFileDialog.getOpenFileName(dialog, label, filter=filters[key])[0]
                if value:
                    self.paths[key] = Path(value)
                    button.setText(self.paths[key].name)
                    button.setToolTip(value)
                    self.refresh_connection_status()

            button.clicked.connect(choose)

        add_picker("key_path", t("下游客户端私钥", "Client private key"))
        add_picker("cert_path", t("客户端证书或二维码", "Client certificate or QR image"))
        add_picker("ca_path", t("外设可信 CA", "Trusted peripheral CA"))

        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        adv_form.addRow(t("下游私钥口令", "Key password"), self.password)

        form.addRow(self.advanced_box)

        self.host.editingFinished.connect(self.refresh_connection_status)
        if multi_port:
            self.port.editingFinished.connect(self.refresh_connection_status)
        else:
            self.port.valueChanged.connect(lambda _: self.refresh_connection_status())
        probe_btn.clicked.connect(self.refresh_connection_status)

        def toggle_advanced(checked: bool) -> None:
            self.advanced_box.setVisible(checked)
            self.advanced_toggle.setText(
                t("高级配置 ▾", "Advanced ▾") if checked else t("高级配置 ▸", "Advanced ▸")
            )
            if self.resize_on_change:
                dialog.adjustSize()

        self.advanced_toggle.toggled.connect(toggle_advanced)

        def reset_local_certs() -> None:
            try:
                regenerated = ensure_local_pairing(force=True)
            except OSError as exc:
                QMessageBox.warning(dialog, dialog.windowTitle(), str(exc))
                return
            for key in ("key_path", "cert_path", "ca_path"):
                self.paths[key] = regenerated[key]
                btn = self._picker_buttons[key]
                btn.setText(regenerated[key].name)
                btn.setToolTip(str(regenerated[key]))
            self.password.clear()
            self.refresh_connection_status()
            QMessageBox.information(
                dialog,
                dialog.windowTitle(),
                t("已重新生成本机 mTLS 证书。", "Local mTLS certificates regenerated."),
            )

        reset_btn.clicked.connect(reset_local_certs)
        self.retry = QTimer(dialog)
        self.retry.setSingleShot(True)
        self.retry.setInterval(1000)
        self.retry.timeout.connect(self._retry_probe)
        if self.job:
            dialog.finished.connect(self.retry.stop)
        self.refresh_connection_status()

    def _retry_probe(self):
        if self.dialog.isVisible():
            self._check()

    def refresh_connection_status(self) -> bool:
        self.retries_left = 10
        return self._check()

    def _check(self) -> bool:
        self.retry.stop()
        t = lambda zh, eng: eng if self.en else zh
        h = self.host.text().strip() or "127.0.0.1"
        p = self.port.text().strip() if self.multi_port else self.port.value()
        if not all(self.paths.values()):
            self._set_indicator(False, h, p, t("缺少证书文件", "Missing certificate files"))
            return False
        cfg = PeripheralMTLSConfig(
            host=h,
            port=p,
            ca_path=self.paths["ca_path"],
            cert_path=self.paths["cert_path"],
            key_path=self.paths["key_path"],
            password=self.password.text(),
        )
        if self.job:
            probe = self.probe_factory()
            self.status_label.setText(t(f'正在检测 ({h}:{p})', f'Checking ({h}:{p})'))
            self.indicator.setStyleSheet('color: gray;')
            self.error_label.hide()
            self.job.start(lambda: probe(cfg, timeout=0.15),
                           lambda result, error: self._apply_result(h, p, *(result or (False, error))))
            return False
        return self._apply_result(h, p, *(self.probe or probe_peripheral_mtls)(cfg, timeout=0.15))

    def _apply_result(self, h, p, ok, err):
        t = lambda zh, eng: eng if self.en else zh
        if isinstance(err, ConnectionRefusedError):
            detail = t('TCP 连接被拒绝，尚未进行证书认证。请确认接收端已启动且监听此地址和端口。',
                       'TCP connection refused before certificate authentication. Check that the receiver is listening at this address and port.')
            self._set_indicator(False, h, p, f'{detail}\n{err}')
            self.status_label.setText(t(f'下游不可达 ({h}:{p})', f'Downstream unreachable ({h}:{p})'))
            if self.retries_left:
                self.retries_left -= 1
                self.retry.start()
            return False
        self._set_indicator(ok, h, p, err)
        return ok

    def _set_indicator(self, connected: bool, host: str, port: int, detail: str = "") -> None:
        t = lambda zh, eng: eng if self.en else zh
        color = "#1e9e5a" if connected else "#c24141"
        self.indicator.setStyleSheet(f"color: {color}; font-size: 14px;")
        if connected:
            self.status_label.setText(
                t(f"证书认证成功 ({host}:{port})", f"Certificate authenticated ({host}:{port})")
            )
            self.status_label.setToolTip(t("下游 mTLS 握手成功", "Downstream mTLS handshake succeeded"))
            self.error_label.clear()
            self.error_label.setVisible(False)
        else:
            self.status_label.setText(
                t(f"证书认证失败 ({host}:{port})", f"Certificate auth failed ({host}:{port})")
            )
            if detail:
                self.status_label.setToolTip(detail)
                self.error_label.setText(t(f"报错原因：{detail}", f"Error: {detail}"))
                self.error_label.setVisible(True)
            else:
                self.error_label.clear()
                self.error_label.setVisible(False)
        if self.resize_on_change and not self.job:
            self.dialog.adjustSize()

    def validate_and_build(self) -> PeripheralMTLSConfig:
        t = lambda zh, eng: eng if self.en else zh
        host = self.host.text().strip()
        if not host or not all(self.paths.values()):
            raise ValueError(
                t("请填写外设地址并选择全部下游证书文件", "Peripheral host and all certificate files are required")
            )
        read_certificate(self.paths["cert_path"])
        return PeripheralMTLSConfig(
            host=host,
            port=self.port.text().strip() if self.multi_port else self.port.value(),
            ca_path=self.paths["ca_path"],
            cert_path=self.paths["cert_path"],
            key_path=self.paths["key_path"],
            password=self.password.text(),
        )
