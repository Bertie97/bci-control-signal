"""Replay drone telemetry against the archived Tk entry and the production Qt entry on Windows."""

import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import patch
import uuid
import zipfile

from PIL import Image, ImageDraw, ImageGrab


def main():
    from bci_control_signal.version import BUILD

    root = Path(__file__).resolve().parents[1]
    review = root / 'ui-review'
    subprocess.run([sys.executable, '-m', 'tools.compare_qt', 'drone', '--telemetry-replay'], check=True, cwd=root)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        archive = subprocess.check_output(['git', 'archive', '--format=zip', '82dca36'], cwd=root)
        with zipfile.ZipFile(io.BytesIO(archive)) as frozen:
            frozen.extractall(folder)
        sys.path.insert(0, tmp)
        cfg = folder / 'lsl.cfg'
        cfg.write_text(f'[lab]\nSessionID=review-{uuid.uuid4()}\n', encoding='ascii')
        os.environ['LSLAPICFG'] = str(cfg)
        import pylsl
        from ctrlsignal.keyboard import keyboard_lsl as original
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = folder / 'preview.pem'
        key.write_bytes(Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        sample = SimpleNamespace(x=0, y=0, tof=0, yaw=0, bat=73)
        size = Image.open(review / 'drone-original.png').size
        errors = []
        loop = tk.Tk.mainloop

        def replay(window):
            window.geometry(f'{size[0]}x{size[1]}')

            def capture(stage):
                try:
                    window.update_idletasks()
                    image = ImageGrab.grab(window=window.winfo_id()).convert('RGB')
                    assert image.size == size, (image.size, size)
                    labels = []
                    def visit(w):
                        if isinstance(w, tk.Label):
                            labels.append(w.cget('text'))
                        for child in w.winfo_children():
                            visit(child)
                    visit(window)
                    assert any(('遥测中断' if stage == 'stale' else '遥测已连接') in t for t in labels)
                    image.save(review / f'drone-{stage}-original.png')
                    qt = Image.open(review / f'drone-{stage}-build{BUILD}.png')
                    sheet = Image.new('RGB', (size[0]*2, size[1]+24), 'white')
                    for i,(im,label) in enumerate([(image,'82dca36'),(qt,f'Qt build {BUILD}')]):
                        ImageDraw.Draw(sheet).text((i*size[0]+5,4),f'{stage}: {label}',fill='black')
                        sheet.paste(im, (i*size[0],24))
                    sheet.save(review / f'drone-{stage}-compare-build{BUILD}.png')
                    if stage == 'connected':
                        source.read_latest.return_value = None
                        window.after(1500, capture, 'stale')
                    elif stage == 'stale':
                        source.read_latest.return_value = sample
                        window.after(250, capture, 'recovered')
                    else:
                        window.quit()
                except Exception as exc:
                    errors.append(exc)
                    window.quit()

            window.after(500, capture, 'connected')
            loop(window)
            window.destroy()

        argv = ['keyboard', '--task', 'quadrotor_hover', '--3d', '--takeoff-private-key', str(key)]
        with patch.object(pylsl, 'StreamOutlet'), patch.object(original, 'LSLTelloTelemetrySource') as mock, patch.object(tk.Tk, 'mainloop', replay), patch.object(sys, 'argv', argv):
            source = mock.return_value
            source.read_latest.return_value = sample
            original.main()
        if errors:
            raise errors[0]


if __name__ == '__main__':
    main()
