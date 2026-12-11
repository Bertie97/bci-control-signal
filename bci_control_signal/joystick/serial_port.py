"""Serial port discovery and lightweight POSIX serial reader for joystick controllers."""

from __future__ import annotations

import glob
import os
import select
import sys
import time
from dataclasses import dataclass
from pathlib import Path

if sys.platform != "win32":
    import termios
else:
    termios = None  # type: ignore[assignment]


@dataclass(frozen=True)
class SerialPortInfo:
    """Metadata for a discovered serial port."""

    device: str
    description: str = ""
    hwid: str = ""

    @property
    def label(self) -> str:
        if self.description and self.description != self.device:
            return f"{self.device} ({self.description})"
        return self.device


def list_serial_ports() -> list[SerialPortInfo]:
    """Enumerate available serial ports on the current machine."""
    try:
        from serial.tools import list_ports  # type: ignore[import-not-found]

        ports = [
            SerialPortInfo(
                device=p.device,
                description=p.description or "",
                hwid=p.hwid or "",
            )
            for p in list_ports.comports()
        ]
        if ports:
            return sorted(ports, key=lambda item: item.device)
    except Exception:
        pass

    discovered: dict[str, SerialPortInfo] = {}

    by_id_dir = Path("/dev/serial/by-id")
    if by_id_dir.is_dir():
        for entry in sorted(by_id_dir.iterdir()):
            try:
                target = str(entry.resolve())
            except OSError:
                continue
            discovered[target] = SerialPortInfo(
                device=target,
                description=entry.name,
                hwid=str(entry),
            )

    patterns = (
        "/dev/ttyACM*",
        "/dev/ttyUSB*",
        "/dev/cu.usb*",
        "/dev/cu.SLAB*",
        "/dev/cu.wchusbserial*",
    )
    for pattern in patterns:
        for path in sorted(glob.glob(pattern)):
            if path not in discovered:
                discovered[path] = SerialPortInfo(device=path, description=Path(path).name)

    return sorted(discovered.values(), key=lambda item: item.device)


def _extract_binary_frame(buf: bytearray) -> bytes | None:
    """Extract a 9-byte 0xFF-framed binary joystick packet with checksum."""
    idx = 0
    while True:
        pos = buf.find(b"\xff", idx)
        if pos == -1 or len(buf) - pos < 9:
            return None
        candidate = bytes(buf[pos : pos + 9])
        if (sum(candidate[1:8]) & 0xFF) == candidate[8]:
            del buf[: pos + 9]
            return candidate
        idx = pos + 1


class SerialLineReader:
    """Serial reader supporting both 9-byte binary joystick frames and text lines."""

    def __init__(self, port: str, baudrate: int = 9600, timeout: float = 0.05):
        self.port = port
        self.baudrate = int(baudrate)
        self.timeout = float(timeout)
        self._pyserial = None
        self._fd: int | None = None
        self._original_termios = None
        self._buffer = bytearray()

        try:
            import serial  # type: ignore[import-not-found]

            self._pyserial = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                timeout=self.timeout,
            )
            return
        except ModuleNotFoundError:
            if termios is None:
                raise RuntimeError(
                    "pyserial is required on Windows to open serial ports"
                ) from None

        fd = os.open(self.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self._fd = fd
        try:
            self._original_termios = termios.tcgetattr(fd)
            attr = termios.tcgetattr(fd)
            attr[0] = 0
            attr[1] = 0
            attr[2] = termios.CLOCAL | termios.CREAD | termios.CS8
            attr[3] = 0
            baud_const = getattr(termios, f"B{self.baudrate}", None)
            if baud_const is None:
                raise ValueError(f"Unsupported baudrate: {self.baudrate}")
            attr[4] = baud_const
            attr[5] = baud_const
            attr[6][termios.VMIN] = 0
            attr[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attr)
            termios.tcflush(fd, termios.TCIFLUSH)
        except BaseException:
            self.close()
            raise

    @property
    def is_open(self) -> bool:
        if self._pyserial is not None:
            return bool(self._pyserial.is_open)
        return self._fd is not None

    def _read_chunk(self, remaining: float) -> bytes:
        if self._pyserial is not None:
            waiting = getattr(self._pyserial, "in_waiting", 0)
            return bytes(self._pyserial.read(max(1, min(256, waiting))))
        if self._fd is None:
            return b""
        readable, _, _ = select.select([self._fd], [], [], remaining)
        if not readable:
            return b""
        chunk = os.read(self._fd, 256)
        if not chunk:
            raise OSError(f"Serial device disconnected: {self.port}")
        return chunk

    def read_frame(self) -> bytes | str | None:
        """Read either a 9-byte binary joystick packet or a newline-delimited text line."""
        deadline = time.monotonic() + self.timeout
        while True:
            frame = _extract_binary_frame(self._buffer)
            if frame is not None:
                return frame

            nl_idx = self._buffer.find(b"\n")
            if nl_idx != -1 and b"\xff" not in self._buffer[:nl_idx]:
                line = bytes(self._buffer[:nl_idx])
                del self._buffer[: nl_idx + 1]
                return line.decode("utf-8", errors="replace").strip()

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None

            chunk = self._read_chunk(remaining)
            if not chunk:
                return None
            self._buffer.extend(chunk)
            if len(self._buffer) > 4096:
                del self._buffer[:-1024]

    def read_line(self) -> str | None:
        """Read a single newline-delimited text frame, or None on timeout."""
        item = self.read_frame()
        if isinstance(item, str):
            return item
        return None

    def close(self) -> None:
        if self._pyserial is not None:
            try:
                self._pyserial.close()
            finally:
                self._pyserial = None
        if self._fd is not None:
            fd, self._fd = self._fd, None
            try:
                if termios is not None and self._original_termios is not None:
                    termios.tcsetattr(fd, termios.TCSANOW, self._original_termios)
            except OSError:
                pass
            finally:
                os.close(fd)
