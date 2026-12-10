"""Capture one production Qt entry point against its reference, without publishing."""

import argparse
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from contextlib import ExitStack
from unittest.mock import patch
import uuid

from PIL import Image, ImageDraw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', choices=('arm','drone','sm'))
    parser.add_argument('--telemetry-replay', action='store_true', help='Check connected, stale and recovered drone readings')
    parser.add_argument('--directory', type=Path, default=Path(__file__).resolve().parents[1]/'ui-review')
    args = parser.parse_args()
    name = args.panel
    if args.telemetry_replay and name != 'drone':
        parser.error('--telemetry-replay requires the drone panel')
    reference = Image.open(args.directory/f'{name}-original.png').convert('RGB')
    os.environ['QT_QPA_PLATFORM']='offscreen'
    with tempfile.TemporaryDirectory() as temp:
        cfg = Path(temp)/'lsl.cfg'
        cfg.write_text(f'[lab]\nSessionID=ui-review-{uuid.uuid4()}\n',encoding='ascii')
        os.environ['LSLAPICFG']=str(cfg)
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QMainWindow
        from bci_control_signal.qt_ui import application
        from bci_control_signal.version import BUILD
        import pylsl
        app=application()
        errors=[]
        def capture():
            try:
                w=next(w for w in app.topLevelWidgets() if isinstance(w,QMainWindow) and w.isVisible())
                w.resize(*reference.size)
                app.processEvents()
                dest=args.directory/f'{name}-qt-build{BUILD}.png'
                if not w.grab().save(str(dest)):
                    raise OSError(dest)
                current=Image.open(dest).convert('RGB')
                if current.size!=reference.size:
                    raise ValueError(f'window geometry mismatch: {current.size} vs {reference.size}')
                sheet=Image.new('RGB',(reference.width*2,reference.height+30),'white')
                labels=ImageDraw.Draw(sheet)
                for i,(im,title) in enumerate([(reference,'Original / 82dca36'),(current,f'Qt / build {BUILD}')]):
                    labels.text((i*im.width+10,6),title,fill='black')
                    sheet.paste(im,(i*im.width,30))
                sheet.save(args.directory/f'{name}-compare-build{BUILD}.png')
                w.close()
            except Exception as exc:
                errors.append(exc)
            finally:
                app.quit()
        with ExitStack() as mocks:
            mocks.enter_context(patch.object(pylsl,'StreamOutlet'))
            if args.telemetry_replay:
                from bci_control_signal.keyboard import keyboard_lsl
                from bci_control_signal.keyboard.qt_drone import DroneWindow
                sample = SimpleNamespace(x=0, y=0, tof=0, yaw=0, bat=73)
                source = mocks.enter_context(patch.object(keyboard_lsl,'LSLTelloTelemetrySource')).return_value
                source.read_latest.return_value = sample

                def check(stage):
                    try:
                        w = next(w for w in app.topLevelWidgets() if isinstance(w, DroneWindow))
                        label = w.telemetry
                        stale = stage == 'stale'
                        assert ('遥测中断' if stale else '遥测已连接') in label.text(), label.text()
                        assert label.font().pointSize() == (12 if stale else 10)
                        assert label.font().bold() == stale
                        assert label.font().family() == 'Noto Sans CJK SC'
                        w.resize(*reference.size)
                        assert w.grab().save(str(args.directory/f'drone-{stage}-build{BUILD}.png'))
                        if stage == 'connected':
                            source.read_latest.return_value = None
                            QTimer.singleShot(1500, lambda: check('stale'))
                        elif stale:
                            source.read_latest.return_value = sample
                            QTimer.singleShot(250, lambda: check('recovered'))
                        else:
                            w.close()
                            app.quit()
                    except Exception as exc:
                        errors.append(exc)
                        app.quit()

                QTimer.singleShot(500, lambda: check('connected'))
            else:
                QTimer.singleShot(1000,capture)
            if name=='sm':
                from bci_control_signal.sm_bridge.bridge import main as bridge_main
                bridge_main(['--gui'])
            else:
                from bci_control_signal.keyboard.keyboard_lsl import main as keyboard_main
                argv=['keyboard','--task','arm_reach' if name=='arm' else 'quadrotor_hover']
                if name=='drone':
                    from cryptography.hazmat.primitives import serialization
                    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
                    key=Path(temp)/'preview.pem'
                    key.write_bytes(Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
                    argv+=['--3d','--takeoff-private-key',str(key)]
                with patch.object(sys,'argv',argv):
                    keyboard_main()
        if errors:
            raise errors[0]


if __name__=='__main__':
    main()
