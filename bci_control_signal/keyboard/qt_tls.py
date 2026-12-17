"""Session-only mTLS configuration dialog for keyboard-to-peripheral control."""

from PySide6.QtWidgets import (
    QDialog,
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QMessageBox,
)

from ..mtls import PeripheralMTLSConfig
from ..qt_mtls import DownstreamMTLSFields


def configure(
    parent,
    previous: PeripheralMTLSConfig | None,
    en: bool,
    *,
    default_host: str = "127.0.0.1",
    default_port: int = 18765,
    choose_task: str | None = None,
):
    t = lambda zh, eng: eng if en else zh
    dialog = QDialog(parent)
    dialog.setWindowTitle(t("外设 mTLS 连接与配对", "Peripheral mTLS connection and pairing"))
    dialog.setMinimumWidth(560)
    form = QFormLayout(dialog)

    if choose_task is not None:
        device = QComboBox()
        device.addItem(t('机械臂', 'Robot arm'), 'arm_reach')
        device.addItem(t('无人机', 'Drone'), 'quadrotor_hover')
        device.setCurrentIndex(max(0, device.findData(choose_task)))
        form.addRow(t('外设种类', 'Peripheral'), device)
        default_port = 18767 if device.currentIndex() else 18765

    downstream = DownstreamMTLSFields(
        dialog,
        form,
        en,
        host=previous.host if previous else default_host,
        port=previous.port if previous else default_port,
        key_path=previous.key_path if previous else None,
        cert_path=previous.cert_path if previous else None,
        ca_path=previous.ca_path if previous else None,
    )

    if choose_task is not None:
        device.currentIndexChanged.connect(lambda index: downstream.port.setValue(18767 if index else 18765))

    actions = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    form.addRow(actions)

    result: list[PeripheralMTLSConfig] = []

    def accept() -> None:
        try:
            result.append(downstream.validate_and_build())
        except (ImportError, ValueError, OSError, KeyError, TypeError) as exc:
            QMessageBox.warning(dialog, dialog.windowTitle(), str(exc))
            return
        dialog.accept()

    actions.accepted.connect(accept)
    actions.rejected.connect(dialog.reject)
    if dialog.exec() and result:
        return (device.currentData(), result[0]) if choose_task is not None else result[0]
    return None
