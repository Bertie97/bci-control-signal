"""Session-only settings. Neither QR secrets nor key passwords enter QSettings."""
from pathlib import Path
from types import SimpleNamespace
from PySide6.QtWidgets import (QDialog,QDialogButtonBox,QFileDialog,QFormLayout,
    QLineEdit,QMessageBox,QPushButton,QSpinBox)
from .paired_arm import read_certificate
from .qt_certificates import CertificateDialog


def configure(parent, previous, en):
    t=lambda zh,eng: eng if en else zh
    d=QDialog(parent); d.setWindowTitle(t('TLS 连接与配对','TLS connections and pairing')); form=QFormLayout(d)
    old=previous[0] if previous else None
    host=QLineEdit(old.host if old else ''); form.addRow(t('上游主机','Upstream host'),host)
    port=QSpinBox(); port.setRange(1,65535); port.setValue(old.port if old else 15215); form.addRow(t('主机端口','Host port'),port)
    dns=QLineEdit(old.server_name if old else ''); form.addRow(t('证书 DNS 名','Certificate DNS name'),dns)
    paths={key:getattr(old,key,None) for key in ('certs','arm_key','arm_cert','arm_ca','mapping')}
    def picker(key,label):
        b=QPushButton(str(paths[key]) if paths[key] else t('选择…','Select…')); form.addRow(label,b)
        def choose():
            value=(QFileDialog.getExistingDirectory(d,label) if key=='certs' else QFileDialog.getOpenFileName(d,label,filter={'arm_cert':'Certificate (*.crt *.png *.jpg *.jpeg)', 'arm_key':'Key (*.key *.pem)', 'arm_ca':'CA (*.crt *.pem)', 'mapping':'JSON (*.json)'}[key])[0])
            if value: paths[key]=Path(value); b.setText(paths[key].name); b.setToolTip(value)
        b.clicked.connect(choose)
    picker('certs',t('上游 mTLS 身份目录','Upstream mTLS identity'))
    password=QLineEdit(); password.setEchoMode(QLineEdit.EchoMode.Password); form.addRow(t('上游私钥口令','Upstream key password'),password)
    arm_host=QLineEdit(old.arm_host if old else '127.0.0.1'); form.addRow(t('机械臂地址','Arm host'),arm_host)
    arm_port=QSpinBox(); arm_port.setRange(1,65535); arm_port.setValue(old.arm_port if old else 18765); form.addRow(t('机械臂端口','Arm port'),arm_port)
    generate=QPushButton(t('生成下游密钥和 CSR…','Generate downstream key and CSR…')); form.addRow(generate)
    generate.clicked.connect(lambda: CertificateDialog(d,en).exec())
    picker('arm_key',t('下游 SM 私钥','Downstream SM key')); picker('arm_cert',t('SM 证书或二维码','SM certificate or QR image')); picker('arm_ca',t('机械臂可信 CA','Trusted arm CA'))
    arm_password=QLineEdit(); arm_password.setEchoMode(QLineEdit.EchoMode.Password); form.addRow(t('下游私钥口令','Downstream key password'),arm_password)
    picker('mapping',t('类别映射（可选）','Class mapping (optional)'))
    actions=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel); form.addRow(actions)
    def accept():
        try:
            if not host.text().strip() or not dns.text().strip() or not paths['certs'] or not arm_host.text().strip() or not all(paths[k] for k in ('arm_key','arm_cert','arm_ca')): raise ValueError(t('请填写两端连接信息','Both endpoints are required'))
            read_certificate(paths['arm_cert'])
        except (ImportError,ValueError,OSError,KeyError,TypeError) as e: QMessageBox.warning(d,d.windowTitle(),str(e)); return
        d.accept()
    actions.accepted.connect(accept); actions.rejected.connect(d.reject)
    if d.exec(): return SimpleNamespace(host=host.text().strip(),port=port.value(),server_name=dns.text().strip(),config=None,arm_host=arm_host.text().strip(),arm_port=arm_port.value(),arm_password=arm_password.text(),**paths),password.text()
