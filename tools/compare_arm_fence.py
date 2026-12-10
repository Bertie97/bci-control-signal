"""Exercise the production RM Qt fence editor without publishing device commands."""
import os, sys, tempfile, uuid
from pathlib import Path
from unittest.mock import patch

def main():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    with tempfile.TemporaryDirectory() as temp:
        os.environ['XDG_CONFIG_HOME'] = temp  # The editor must never save review zones to the operator profile.
        cfg = Path(temp) / "lsl.cfg"
        cfg.write_text("[lab]" + chr(10) + f"SessionID=fence-review-{uuid.uuid4()}" + chr(10), encoding="ascii")
        os.environ["LSLAPICFG"] = str(cfg)
        import pylsl
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QDialog, QMainWindow, QPushButton
        from bci_control_signal.fence.geometry import revision
        from bci_control_signal.fence import store
        from bci_control_signal.keyboard.keyboard_lsl import main as keyboard_main
        from bci_control_signal.qt_ui import application
        from bci_control_signal.version import BUILD
        out = Path(__file__).resolve().parents[1] / "ui-review"
        def dialog():
            return next(w for w in application().topLevelWidgets() if isinstance(w, QDialog) and w.isVisible())
        def capture(name):
            dialog().resize(1180, 780)
            application().processEvents()
            if not dialog().grab().save(str(out / name)): raise OSError(name)
        def open_editor():
            main = next(w for w in application().topLevelWidgets() if isinstance(w, QMainWindow) and w.isVisible())
            next(b for b in main.findChildren(QPushButton) if b.text() in ("3D fence", "三维围栏")).click()
        def exercise():
            d = dialog(); d.add("sphere"); capture(f"rm-fence-sphere-build{BUILD}.png"); d.add("extrusion"); d.tabs.setCurrentIndex(1); capture(f"rm-fence-sketch-build{BUILD}.png"); d.tabs.setCurrentIndex(0)
            if len(d.scene["zones"]) < 2: raise AssertionError("fence editor did not create both zone types")
            before = revision(store.load()); d.commit(); after = revision(store.load())
            if before == after: raise AssertionError("applying a fence did not update the persisted revision")
            application().quit()
        with patch.object(pylsl, "StreamOutlet"):
            application(); QTimer.singleShot(500, open_editor); QTimer.singleShot(900, lambda: capture(f"rm-fence-empty-build{BUILD}.png")); QTimer.singleShot(1200, exercise)
            with patch.object(sys, "argv", ["keyboard", "--task", "arm_reach"]): keyboard_main()
if __name__ == "__main__": main()
