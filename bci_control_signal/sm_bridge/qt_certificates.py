from pathlib import Path

from PySide6.QtCore import QSettings, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QFileDialog, QFormLayout, QLineEdit,
                               QMessageBox, QPushButton)

from ..terminal_bindings.create_csr import create_identity


class CertificateDialog(QDialog):
    def __init__(self, parent, en):
        super().__init__(parent)
        self.label = lambda zh, english: english if en else zh
        t = self.label
        self.settings = QSettings('BCI-Control', 'SM-Bridge')
        self.setWindowTitle(t('TLS 证书', 'TLS certificates'))
        form = QFormLayout(self)
        self.name = QLineEdit('arm-01')
        self.password = QLineEdit()
        self.confirm = QLineEdit()
        for field in (self.password, self.confirm):
            field.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t('设备名', 'Device name'), self.name)
        form.addRow(t('私钥口令', 'Key password'), self.password)
        form.addRow(t('确认口令', 'Confirm password'), self.confirm)
        generate = QPushButton(t('生成密钥和 CSR…', 'Generate key and CSR…'))
        generate.clicked.connect(self.generate)
        form.addRow(generate)
        folder = QPushButton(t('打开密钥文件夹', 'Open key folder'))
        folder.clicked.connect(self.open_folder)
        form.addRow(folder)

    def generate(self):
        t = self.label
        if not self.password.text() or self.password.text() != self.confirm.text():
            QMessageBox.warning(self, self.windowTitle(), t('请输入两次相同的非空口令。', 'Enter a matching, non-empty password.'))
            return
        parent = QFileDialog.getExistingDirectory(self, t('选择设备目录的上级文件夹', 'Select parent folder'), str(Path.home()))
        if not parent:
            return
        name = self.name.text().strip()
        directory = Path(parent) / name
        try:
            create_identity(directory, name, self.password.text().encode('utf-8'))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        self.password.clear()
        self.confirm.clear()
        self.settings.setValue('tls/keyFolder', str(directory))
        QMessageBox.information(self, self.windowTitle(), t('仅将此请求交给签发方：', 'Send only this request to the issuer:') + '\n' + str(directory / 'terminal.csr'))

    def open_folder(self):
        directory = self.settings.value('tls/keyFolder', '')
        if not directory or not Path(directory).is_dir():
            directory = QFileDialog.getExistingDirectory(self, self.windowTitle(), str(Path.home()))
        if directory and not QDesktopServices.openUrl(QUrl.fromLocalFile(directory)):
            QMessageBox.warning(self, self.windowTitle(), self.label('无法打开目录：', 'Cannot open folder: ') + directory)
