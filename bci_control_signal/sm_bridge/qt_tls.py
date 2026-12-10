"""Session-only settings. Neither QR secrets nor key passwords enter QSettings."""
from pathlib import Path
from types import SimpleNamespace
from PySide6.QtWidgets import (QDialog,QDialogButtonBox,QFileDialog,QFormLayout,
    QLineEdit,QMessageBox,QPushButton,QSpinBox)
from .paired_arm import read_invitation


def configure(parent, previous, en):
    t=lambda zh,eng: eng if en else zh
    d=QDialog(parent); d.setWindowTitle(t('TLS 连接与配对','TLS connections and pairing')); form=QFormLayout(d)
    old=previous[0] if previous else None
    host=QLineEdit(old.host if old else ''); form.addRow(t('上游主机','Upstream host'),host)
    port=QSpinBox(); port.setRange(1,65535); port.setValue(old.port if old else 15215); form.addRow(t('主机端口','Host port'),port)
    dns=QLineEdit(old.server_name if old else ''); form.addRow(t('证书 DNS 名','Certificate DNS name'),dns)
    paths={key:getattr(old,key,None) for key in ('certs','qr','mapping')}
    def picker(key,label):
        b=QPushButton(str(paths[key]) if paths[key] else t('选择…','Select…')); form.addRow(label,b)
        def choose():
            value=(QFileDialog.getExistingDirectory(d,label) if key=='certs' else QFileDialog.getOpenFileName(d,label,filter='PNG (*.png)' if key=='qr' else 'JSON (*.json)')[0])
            if value: paths[key]=Path(value); b.setText(paths[key].name); b.setToolTip(value)
        b.clicked.connect(choose)
    picker('certs',t('上游 mTLS 身份目录','Upstream mTLS identity'))
    password=QLineEdit(); password.setEchoMode(QLineEdit.EchoMode.Password); form.addRow(t('上游私钥口令','Upstream key password'),password)
    picker('qr',t('机械臂配对二维码','Arm pairing QR image')); picker('mapping',t('类别映射（可选）','Class mapping (optional)'))
    actions=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel); form.addRow(actions)
    def accept():
        try:
            if not host.text().strip() or not dns.text().strip() or not paths['certs'] or not paths['qr']: raise ValueError(t('请填写两端连接信息','Both endpoints are required'))
            read_invitation(paths['qr'])
        except (ImportError,ValueError,OSError,KeyError,TypeError) as e: QMessageBox.warning(d,d.windowTitle(),str(e)); return
        d.accept()
    actions.accepted.connect(accept); actions.rejected.connect(d.reject)
    if d.exec(): return SimpleNamespace(host=host.text().strip(),port=port.value(),server_name=dns.text().strip(),config=None,**paths),password.text()
