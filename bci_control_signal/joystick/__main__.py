"""CLI entry point for the serial joystick controller."""

from __future__ import annotations

import argparse
from pathlib import Path

from .qt_gui import run_gui
from ..manual_source import add_host_options


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Serial joystick controller with Qt radar UI and mTLS/LSL output",
    )
    parser.add_argument("--task", default="arm_reach", help="Task config name (default: arm_reach)")
    parser.add_argument("--port", default=None, help="Preferred serial port device path")
    parser.add_argument("--baud", type=int, default=9600, help="Serial baudrate")
    parser.add_argument("--deadzone", type=float, help="Deadzone [0.00-0.90]")
    parser.add_argument("--invert-x", action=argparse.BooleanOptionalAction, help="Invert joystick X axis")
    parser.add_argument("--invert-y", action=argparse.BooleanOptionalAction, help="Invert joystick Y axis")
    parser.add_argument("--swap-xy", action=argparse.BooleanOptionalAction, help="Swap joystick X and Y axes")
    parser.add_argument(
        "--button-active-low",
        action=argparse.BooleanOptionalAction,
        help="Treat center button value 0 as pressed",
    )
    parser.add_argument(
        "--transport",
        choices=("smbridge", "tls", "paired", "lsl"),
        default="smbridge",
        help="Control output transport (default: host an SMbridge input)",
    )
    parser.add_argument("--arm-host", default="127.0.0.1", help="Paired arm TLS host")
    parser.add_argument("--arm-port", type=int, default=18765, help="Paired arm TLS port")
    parser.add_argument("--arm-ca", type=Path, default=None, help="Trusted arm CA certificate")
    parser.add_argument("--arm-cert", type=Path, default=None, help="Client cert or QR image")
    parser.add_argument("--arm-key", type=Path, default=None, help="Client private key")
    add_host_options(parser)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    run_gui(args)


def gamepad_main() -> None:
    args = build_parser().parse_args()
    args.gamepad = True
    run_gui(args)


if __name__ == "__main__":
    main()
