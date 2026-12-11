"""Session-only mTLS configuration dialog for keyboard-to-peripheral control."""

from PySide6.QtWidgets import (
    QDialog,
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
) -> PeripheralMTLSConfig | None:
    t = lambda zh, eng: eng if en else zh
    dialog = QDialog(parent)
    dialog.setWindowTitle(t("外设 mTLS 连接与配对", "Peripheral mTLS connection and pairing"))
    dialog.setMinimumWidth(560)
    form = QFormLayout(dialog)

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
        return result[0]
    return None
