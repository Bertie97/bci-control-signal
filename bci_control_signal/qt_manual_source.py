"""Shared host setup and keyboard input for SMbridge."""
from pathlib import Path
import os

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QWidget

from .manual_source import LABELS, ManualSource
from .mtls import default_upstream_device_name, generate_upstream_request, manual_identity_dir
from .qt_ui import RoundedComboBox, application


def publication_status(source):
    if source is None:
        return '未发布'
    state = ('客户端已接入' if source.connected else
             'TLS 握手失败，等待接入' if source.tls_error else '等待 SMbridge 接入')
    return f'{state} · 端口 {source.port}'


class SourceTLSPanel(QWidget):
    def __init__(self, args):
        super().__init__()
        self.directory = Path(getattr(args, 'host_certs', None) or manual_identity_dir()).resolve()
        self.host = RoundedComboBox()
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(getattr(args, 'listen_port', 15215))
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        endpoint = QHBoxLayout()
        endpoint.addWidget(self.host, 1)
        endpoint.addWidget(self.port)
        refresh = QPushButton('刷新')
        refresh.clicked.connect(self.refresh_current_host)
        endpoint.addWidget(refresh)
        form.addRow('发布地址', endpoint)
        self.output_mode = RoundedComboBox()
        self.output_mode.addItem('原有输出', False)
        self.output_mode.addItem('Regression · 连续值', True)
        form.addRow('输出模式', self.output_mode)
        self.refresh_hosts(getattr(args, 'listen_host', '0.0.0.0'))
        actions = QHBoxLayout()
        self.generate = QPushButton('生成证书申请')
        self.generate.clicked.connect(self.generate_request)
        folder = QPushButton('打开身份文件夹')
        folder.setToolTip(str(self.directory))
        folder.clicked.connect(self.open_directory)
        actions.addWidget(self.generate)
        actions.addWidget(folder)
        form.addRow('服务端身份', actions)
        self.identity = QLabel()
        form.addRow('证书状态', self.identity)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh_identity)
        self._timer.start(1000)
        self.refresh_identity()

    def refresh_current_host(self):
        self.refresh_hosts(self.host.currentData())

    def refresh_hosts(self, selected):
        self.host.clear()
        self.host.addItem('全部本机网卡', '0.0.0.0')
        for address in QNetworkInterface.allAddresses():
            if address.protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                ip = address.toString()
                if self.host.findData(ip) < 0:
                    self.host.addItem(ip, ip)
        if selected and self.host.findData(selected) < 0:
            self.host.addItem(selected, selected)
        self.host.setCurrentIndex(max(0, self.host.findData(selected)))

    def refresh_identity(self):
        files = {name for name in ('rootCA.crt', 'terminal.crt', 'terminal.key', 'terminal.csr')
                 if (self.directory / name).is_file()}
        ready = {'rootCA.crt', 'terminal.crt', 'terminal.key'} <= files
        self.generate.setEnabled(not files.intersection({'terminal.crt', 'terminal.key', 'terminal.csr'}))
        pending = {'terminal.key', 'terminal.csr'} <= files
        self.identity.setText('证书文件齐全' if ready else '等待签发' if pending else '身份文件不完整' if files else '未生成申请')

    def generate_request(self):
        try:
            generate_upstream_request(self.directory, server=True,
                                      password=os.getenv('MANUAL_TLS_KEY_PASSWORD', '').encode() or None)
            self.refresh_identity()
            QMessageBox.information(self, '申请已生成', f'签发服务名：{default_upstream_device_name()}\n仅提交 terminal.csr。将签发的 terminal.crt 和 rootCA.crt 放入身份目录。')
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, '生成申请失败', str(exc))

    def open_directory(self):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory))):
                raise OSError(str(self.directory))
        except OSError as exc:
            QMessageBox.warning(self, '无法打开身份目录', str(exc))

    def start(self, name, *, labels=LABELS, keyboard=False, feedback=None):
        regression = bool(self.output_mode.currentData())
        source = ManualSource(self.host.currentData(), self.port.value(), self.directory, name, labels=labels, keyboard=keyboard and not regression, feedback=feedback, regression=regression)
        self.set_running(True)
        return source

    def set_running(self, running):
        self.host.setEnabled(not running)
        self.output_mode.setEnabled(not running)
        self.port.setEnabled(not running)


