"""Open a production panel for desktop review without publishing LSL commands."""

import argparse
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', choices=('arm', 'sm'))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        cfg = Path(temp) / 'lsl.cfg'
        cfg.write_text(f'[lab]\nSessionID=desktop-review-{uuid.uuid4()}\n', encoding='ascii')
        os.environ['LSLAPICFG'] = str(cfg)
        import pylsl

        class OfflineOutlet:
            def __init__(self, *args, **kwargs):
                pass

            def push_sample(self, *args, **kwargs):
                pass

        with patch.object(pylsl, 'StreamOutlet', OfflineOutlet):
            if args.panel == 'sm':
                from bci_control_signal.sm_bridge.bridge import main as bridge
                return bridge(['--gui'])
            from bci_control_signal.keyboard.keyboard_lsl import main as keyboard
            with patch.object(sys, 'argv', ['keyboard', '--task', 'arm_reach']):
                return keyboard()


if __name__ == '__main__':
    main()
