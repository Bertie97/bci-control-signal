"""Session-only settings. Neither QR secrets nor key passwords enter QSettings."""
from types import SimpleNamespace
from functools import partial
from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from ..mtls import (
    default_upstream_identity_dir,
    discover_upstream_tls_hosts,
    generate_upstream_request,
    probe_upstream_mtls,
    upstream_identity_status,
    default_local_pairing_dir, ensure_local_pairing, probe_peripheral_mtls,
)
from ..qt_mtls import DialogJob, DownstreamMTLSFields, reserve_error_space
from .paired_arm import endpoint_configs, probe_pairing
from .tls_settings import DEFAULT_CLOCK_PORT, downstream_ports


def probe_outputs(cfg, timeout, *, keyboard_relay):
    try:
        downstream_ports(cfg.port, keyboard_relay=keyboard_relay)
        for peer in endpoint_configs(cfg):
            ok, err = (probe_peripheral_mtls if keyboard_relay else probe_pairing)(peer, timeout)
            if not ok:
                detail = f'{peer.host}:{peer.port}: {err}'
                return False, ConnectionRefusedError(detail) if isinstance(err, ConnectionRefusedError) else detail
        return True, ''
    except (ValueError, OSError) as exc:
        return False, str(exc)


def configure(parent, previous, en, *, include_upstream: bool = True, input_only=False):
    t = lambda zh, eng: eng if en else zh
    d = QDialog(parent)
    d.setWindowTitle(t('TLS 连接与配对', 'TLS connections and pairing'))
    d.setMinimumWidth(760)
    form = QFormLayout(d)
    old = previous[0] if previous else None

    host_combo = None
    port = None
    clock_port = None
    dns = None
    password = None
    certs_dir = getattr(old, 'certs', None) or default_upstream_identity_dir()

    if include_upstream:
        port = QSpinBox()
        port.setRange(1, 65535)
        port.setValue(old.port if old else 15215)
        clock_port = QSpinBox()
        clock_port.setRange(0, 65535)
        clock_port.setSpecialValueText(t('关闭', 'Off'))
        clock_port.setValue(getattr(old, 'clock_port', DEFAULT_CLOCK_PORT))

        host_combo = QComboBox()
        host_combo.setEditable(True)
        host_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        host_row = QWidget(d)
        host_layout = QHBoxLayout(host_row)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.addWidget(host_combo, 1)
        refresh_btn = QPushButton(t('刷新', 'Refresh'))
        host_layout.addWidget(refresh_btn)

        dns = QLineEdit(old.server_name if old else '')

        identity_box = QWidget(d)
        identity_layout = QVBoxLayout(identity_box)
        identity_layout.setContentsMargins(0, 0, 0, 0)
        identity_layout.setSpacing(6)

        btn_row = QWidget(identity_box)
        btn_layout = QHBoxLayout(btn_row)
        btn_layout.setContentsMargins(0, 0, 0, 0)
        gen_req_btn = QPushButton(t('生成证书申请', 'Generate certificate request'))
        open_certs = QPushButton(t('打开身份文件夹', 'Open identity folder'))
        open_certs.setToolTip(str(certs_dir))
        btn_layout.addWidget(gen_req_btn)
        btn_layout.addWidget(open_certs)
        btn_layout.addStretch(1)
        identity_layout.addWidget(btn_row)

        status_label = QLabel(identity_box)
        status_label.setWordWrap(True)
        identity_layout.addWidget(status_label)

        up_auth_row = QWidget(identity_box)
        up_auth_layout = QHBoxLayout(up_auth_row)
        up_auth_layout.setContentsMargins(0, 0, 0, 0)
        up_auth_layout.setSpacing(6)
        up_indicator = QLabel('●', up_auth_row)
        up_indicator.setFixedWidth(14)
        up_auth_layout.addWidget(up_indicator)
        up_auth_label = QLabel(up_auth_row)
        up_auth_layout.addWidget(up_auth_label, 1)
        up_probe_btn = QPushButton(t('检测认证', 'Check auth'), up_auth_row)
        up_auth_layout.addWidget(up_probe_btn)
        identity_layout.addWidget(up_auth_row)

        up_error_label = QLabel(identity_box)
        up_error_label.setWordWrap(True)
        up_error_label.setStyleSheet('color: #c24141; font-size: 11px;')
        up_error_label.setVisible(False)
        reserve_error_space(up_error_label)
        identity_layout.addWidget(up_error_label)
        discovery_job = DialogJob(d)
        auth_job = DialogJob(d)

        discovered_map: dict[str, tuple[int, str]] = {}
        def selected_address():
            text = host_combo.currentText().strip()
            index = host_combo.findText(text)
            return host_combo.itemData(index) if index >= 0 else text

        last_identity_state: list[str | None] = [None]

        def refresh_identity_status(*, probe: bool = True) -> None:
            state, target = upstream_identity_status(certs_dir)
            state_changed = state != last_identity_state[0]
            last_identity_state[0] = state
            if state == 'ready':
                id_text = t(
                    f'已授权就绪：{target}（已检测到 smbridge.key、smbridge.crt、rootCA.crt）',
                    f'Ready: {target} (smbridge.key, smbridge.crt, rootCA.crt found)',
                )
            elif state == 'pending':
                id_text = t(
                    f'待授权：已生成 smbridge.key 与 smbridge.csr，请将签发后的 rootCA.crt 和 smbridge.crt 放入 {target}',
                    f'Pending: smbridge.key & smbridge.csr generated. Place rootCA.crt and smbridge.crt into {target}',
                )
            else:
                id_text = t(
                    f'未初始化：点击“生成证书申请”在 {target} 生成本机密钥与 CSR',
                    f'Not initialized: click "Generate request files" to create key and CSR in {target}',
                )
            selected = selected_address()
            if selected in discovered_map:
                disc_port, disc_dns = discovered_map[selected]
                suffix = f' ({disc_dns})' if disc_dns else ''
                host_text = t(
                    f'已自动发现上游：{selected}:{disc_port}{suffix}',
                    f'Auto-discovered upstream: {selected}:{disc_port}{suffix}',
                )
            elif selected:
                host_text = t(f'手动上游：{selected}:{port.value()}', f'Manual upstream: {selected}:{port.value()}')
            else:
                host_text = t(
                    '上游主机：启动桥接时将自动扫描局域网/本机 TLS 证书并匹配连接',
                    'Upstream host: auto-scanned and matched by TLS certificate on start',
                )
            status_label.setText(f'{id_text}\n{host_text}')

        def refresh_upstream_auth():
            selected = selected_address()
            target_port = port.value()
            target_dns = dns.text().strip()
            pw = password.text() if password is not None else ''
            auth_job.start(partial(probe_upstream_mtls,
                certs_dir,
                selected,
                target_port,
                server_name=target_dns,
                password=pw,
                timeout=0.2,
            ), lambda result, error: show_auth(selected, target_port, *(result or (False, error))))

        def show_auth(selected, target_port, ok, err):
            color = '#1e9e5a' if ok else '#c24141'
            up_indicator.setStyleSheet(f'color: {color}; font-size: 14px;')
            endpoint = f'{selected}:{target_port}' if selected else t('未指定主机', 'no host')
            if ok:
                up_auth_label.setText(
                    t(f'上游证书认证成功 ({endpoint})', f'Upstream certificate authenticated ({endpoint})')
                )
                up_auth_label.setToolTip(t('上游 mTLS 握手成功', 'Upstream mTLS handshake succeeded'))
                up_error_label.clear()
                up_error_label.setVisible(False)
            else:
                up_auth_label.setText(
                    t(f'上游证书认证失败 ({endpoint})', f'Upstream certificate auth failed ({endpoint})')
                )
                if err:
                    up_auth_label.setToolTip(err)
                    up_error_label.setText(t(f'报错原因：{err}', f'Error: {err}'))
                    up_error_label.setVisible(True)
                else:
                    up_error_label.clear()
                    up_error_label.setVisible(False)

        def refresh_hosts() -> None:
            discovery_job.start(partial(discover_upstream_tls_hosts, port=port.value(), role='robotarm'), show_hosts)

        def show_hosts(discovered, error):
            if error is not None:
                refresh_btn.setToolTip(error)
                schedule_probe()
                return
            current = selected_address()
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
            selected = selected_address()
            if selected in discovered_map:
                disc_port, disc_dns = discovered_map[selected]
                port.setValue(disc_port)
                if disc_dns and not dns.text().strip():
                    dns.setText(disc_dns)
            refresh_identity_status()

            schedule_probe()

        def on_host_changed(index: int) -> None:
            if index < 0:
                return
            selected = host_combo.itemData(index)
            if selected in discovered_map:
                disc_port, disc_dns = discovered_map[selected]
                port.setValue(disc_port)
                if disc_dns:
                    dns.setText(disc_dns)
            refresh_identity_status()

        host_combo.currentIndexChanged.connect(on_host_changed)
        refresh_btn.clicked.connect(refresh_hosts)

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
            refresh_identity_status()

        def generate_request() -> None:
            pw_bytes = password.text().encode('utf-8') if password and password.text() else None
            try:
                _, csr_path = generate_upstream_request(certs_dir, password=pw_bytes, overwrite=False)
            except FileExistsError:
                ans = QMessageBox.question(
                    d,
                    d.windowTitle(),
                    t(
                        f'身份目录 {certs_dir} 中已存在密钥或申请文件，是否重新生成并覆盖？',
                        f'Key or CSR already exists in {certs_dir}. Regenerate and overwrite?',
                    ),
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
                try:
                    _, csr_path = generate_upstream_request(certs_dir, password=pw_bytes, overwrite=True)
                except (ValueError, OSError) as exc:
                    QMessageBox.warning(d, d.windowTitle(), str(exc))
                    return
            except (ValueError, OSError) as exc:
                QMessageBox.warning(d, d.windowTitle(), str(exc))
                return
            refresh_identity_status()
            QMessageBox.information(
                d,
                d.windowTitle(),
                t(
                    f'已生成本机密钥与申请文件：\n{csr_path}\n\n请将 smbridge.csr 提交给上游签发方，并将签发得到的 rootCA.crt 与 smbridge.crt 放入该目录即可完成授权。',
                    f'Generated local key and CSR:\n{csr_path}\n\nSend smbridge.csr to the upstream issuer, then place rootCA.crt and smbridge.crt into this folder to complete authorization.',
                ),
            )

        password = QLineEdit(previous[1] if previous else '')
        password.setEchoMode(QLineEdit.EchoMode.Password)
        password.setPlaceholderText(t('可选；留空则使用无口令私钥', 'Optional; leave blank for unencrypted key'))
        up_probe_btn.clicked.connect(refresh_upstream_auth)
        up_auth_row.setVisible(True)

        probe_timer = QTimer(d)
        probe_timer.setSingleShot(True)
        probe_timer.setInterval(650)
        probe_timer.timeout.connect(refresh_upstream_auth)

        def schedule_probe(*_):
            auth_job.invalidate()
            probe_timer.stop()
            up_error_label.hide()
            if selected_address():
                up_auth_label.setText(t('等待检测', 'Check pending'))
                probe_timer.start()
            else:
                up_auth_label.setText(t('未指定主机', 'No host'))

        d.finished.connect(probe_timer.stop)
        host_combo.editTextChanged.connect(schedule_probe)
        port.valueChanged.connect(schedule_probe)
        dns.textChanged.connect(schedule_probe)
        password.textChanged.connect(schedule_probe)
        if old and old.host:
            host_combo.setEditText(old.host)

        gen_req_btn.clicked.connect(generate_request)
        open_certs.clicked.connect(open_identity_dir)
        refresh_identity_status()
        refresh_hosts()
        upstream_auto_timer = QTimer(d)
        upstream_auto_timer.setInterval(2000)
        upstream_auto_timer.timeout.connect(lambda: refresh_identity_status(probe=False))
        upstream_auto_timer.start()
        d.finished.connect(upstream_auto_timer.stop)
        form.addRow(t('上游 mTLS 身份', 'Upstream mTLS identity'), identity_box)
        form.addRow(t('上游私钥口令', 'Upstream key password'), password)

        upstream_adv_btn = QPushButton(t('上游高级配置 ▸', 'Upstream advanced ▸'))
        upstream_adv_btn.setCheckable(True)
        upstream_adv_btn.setFlat(True)
        upstream_adv_box = QWidget(d)
        upstream_adv_form = QFormLayout(upstream_adv_box)
        upstream_adv_form.setContentsMargins(0, 0, 0, 0)
        upstream_adv_form.addRow(t('上游主机', 'Upstream host'), host_row)
        upstream_adv_form.addRow(t('主机端口', 'Host port'), port)
        upstream_adv_form.addRow(t('本机 UDP 校时端口', 'Local UDP clock port'), clock_port)
        upstream_adv_form.addRow(t('证书 DNS 名', 'Certificate DNS name'), dns)
        upstream_adv_box.setVisible(False)

        def toggle_upstream_adv(checked: bool) -> None:
            upstream_adv_box.setVisible(checked)
            upstream_adv_btn.setText(
                t('上游高级配置 ▾', 'Upstream advanced ▾')
                if checked
                else t('上游高级配置 ▸', 'Upstream advanced ▸')
            )
            d.adjustSize()

        upstream_adv_btn.toggled.connect(toggle_upstream_adv)
        form.addRow('', upstream_adv_btn)
        form.addRow(upstream_adv_box)

        divider = QFrame(d)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)
        form.addRow(divider)

    mode = QComboBox()
    mode.addItem(t('分类输出', 'Classification'), False)
    mode.addItem(t('完整键盘指令转发', 'Keyboard relay'), True)
    mode.setCurrentIndex(int(bool(getattr(old, 'keyboard_relay', False))))
    if not input_only:
        form.addRow(t('下游协议', 'Downstream protocol'), mode)

    downstream = None if input_only else DownstreamMTLSFields(
        d,
        form,
        en,
        host=old.arm_host if old else '127.0.0.1',
        async_probe_factory=lambda: partial(probe_outputs, keyboard_relay=mode.currentData()), multi_port=True,
        port=old.arm_port if old else 18765,
        key_path=getattr(old, 'arm_key', None),
        cert_path=getattr(old, 'arm_cert', None),
        ca_path=getattr(old, 'arm_ca', None),
    )

    if downstream:
        mode.currentIndexChanged.connect(lambda _: downstream.refresh_connection_status())
        def set_local_identity(port):
            if downstream.host.text().strip() not in ('localhost', '127.0.0.1'):
                return
            base = default_local_pairing_dir()
            dirs = (base, base.with_name('smbridge-drone-mtls'), base.with_name('rm75-sim-mtls'))
            if downstream.paths['ca_path'] not in [d / 'ca.crt' for d in dirs]:
                return
            paths = ensure_local_pairing(dirs[2 if port == 18775 else int(port in (18766, 18767))])
            downstream.paths.update({k: paths[k] for k in downstream.paths})
            downstream.refresh_connection_status()
        def refresh_identity():
            try:
                ports = downstream_ports(downstream.port.text())
            except ValueError:
                return
            set_local_identity(ports[0])
        downstream.port.editingFinished.connect(refresh_identity)
        refresh_identity()

    actions = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    form.addRow(actions)

    built_downstream = []

    def accept() -> None:
        try:
            if include_upstream:
                selected_host = selected_address()
                if selected_host and not dns.text().strip():
                    disc_dns = discovered_map.get(selected_host, (15215, ''))[1]
                    dns.setText(disc_dns or selected_host)
            built_downstream.clear()
            built_downstream.append(downstream.validate_and_build() if downstream else None)
            if downstream:
                downstream_ports(built_downstream[0].port, keyboard_relay=mode.currentData())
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
            selected_address()
            if include_upstream and host_combo is not None
            else ''
        )
        return (
            SimpleNamespace(
                host=selected_host,
                port=port.value() if port is not None else 15215,
                clock_port=clock_port.value() if clock_port is not None else 0,
                server_name=dns.text().strip() if dns is not None else '',
                certs=certs_dir,
                config=None,
                keyboard_relay=bool(mode.currentData()),
                arm_host=ds.host if ds else '127.0.0.1',
                arm_port=ds.port if ds else 18765,
                arm_key=ds.key_path if ds else None,
                arm_cert=ds.cert_path if ds else None,
                arm_ca=ds.ca_path if ds else None,
                arm_password=ds.password if ds else '',
                mapping=None,
                upstream_feedback=getattr(old, 'upstream_feedback', True),
            ),
            password.text() if password is not None else '',
        )
    return None
