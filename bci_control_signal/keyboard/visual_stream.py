"""Compressed visual-result transport shared by drone runtimes and the controller."""

from __future__ import annotations

import base64
import json
import math
from dataclasses import dataclass
from time import monotonic, time
from typing import Any

import numpy as np

STREAM_NAME = "BCI Quadrotor Visual"
STREAM_TYPE = "BCIControlVisualStream"
PROTOCOL_VERSION = 1


@dataclass(frozen=True)
class VisualFrame:
    runtime_id: str
    sequence: int
    timestamp: float
    camera_rgb: np.ndarray
    map_rgb: np.ndarray
    status: str
    fused_keyframes: int
    rejected_keyframes: int
    skipped_keyframes: int
    coverage: float
    camera_overlay_rgb: np.ndarray | None = None


def _encode_jpeg(image_rgb: np.ndarray, quality: int) -> str:
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - visual optional dependency
        raise RuntimeError("visual streaming requires `uv sync --extra visual`.") from exc
    image = np.asarray(image_rgb, dtype=np.uint8)
    if image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("visual stream images must have shape HxWx3")
    ok, encoded = cv2.imencode(
        ".jpg",
        cv2.cvtColor(image, cv2.COLOR_RGB2BGR),
        [cv2.IMWRITE_JPEG_QUALITY, int(quality)],
    )
    if not ok:
        raise ValueError("could not encode visual stream image")
    return base64.b64encode(encoded.tobytes()).decode("ascii")


def _decode_jpeg(value: object) -> np.ndarray:
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - visual optional dependency
        raise RuntimeError("visual streaming requires `uv sync --extra visual`.") from exc
    if not isinstance(value, str):
        raise ValueError("visual stream image is not a string")
    encoded = np.frombuffer(base64.b64decode(value, validate=True), dtype=np.uint8)
    image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("could not decode visual stream image")
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def encode_visual_frame(
    *,
    runtime_id: str,
    sequence: int,
    camera_rgb: np.ndarray,
    map_rgb: np.ndarray,
    status: str,
    fused_keyframes: int,
    rejected_keyframes: int,
    coverage: float,
    skipped_keyframes: int = 0,
    jpeg_quality: int = 78,
    timestamp: float | None = None,
    camera_overlay_rgb: np.ndarray | None = None,
) -> str:
    if not runtime_id or sequence < 0:
        raise ValueError("visual stream identity and sequence are invalid")
    if not 1 <= jpeg_quality <= 100:
        raise ValueError("JPEG quality must be between 1 and 100")
    if not math.isfinite(coverage) or not 0.0 <= coverage <= 1.0:
        raise ValueError("visual map coverage must be between zero and one")
    payload = {
        "version": PROTOCOL_VERSION,
        "runtime_id": runtime_id,
        "seq": int(sequence),
        "timestamp": time() if timestamp is None else float(timestamp),
        "codec": "jpeg",
        "camera": _encode_jpeg(camera_rgb, jpeg_quality),
        "map": _encode_jpeg(map_rgb, jpeg_quality),
        "status": str(status),
        "fused_keyframes": int(fused_keyframes),
        "rejected_keyframes": int(rejected_keyframes),
        "skipped_keyframes": int(skipped_keyframes),
        "coverage": float(coverage),
    }
    if camera_overlay_rgb is not None:
        payload["camera_overlay"] = _encode_jpeg(camera_overlay_rgb, jpeg_quality)
    return json.dumps(payload, separators=(",", ":"))


def decode_visual_frame(payload: str) -> VisualFrame | None:
    try:
        value = json.loads(payload)
        if int(value["version"]) != PROTOCOL_VERSION or value["codec"] != "jpeg":
            return None
        runtime_id = str(value["runtime_id"])
        sequence = int(value["seq"])
        timestamp = float(value["timestamp"])
        coverage = float(value["coverage"])
        fused = int(value["fused_keyframes"])
        rejected = int(value["rejected_keyframes"])
        skipped = int(value.get("skipped_keyframes", 0))
        camera = _decode_jpeg(value["camera"])
        map_image = _decode_jpeg(value["map"])
        camera_overlay = (
            None if value.get("camera_overlay") is None else _decode_jpeg(value["camera_overlay"])
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if (
        not runtime_id
        or sequence < 0
        or not math.isfinite(timestamp)
        or fused < 0
        or rejected < 0
        or skipped < 0
        or not 0.0 <= coverage <= 1.0
    ):
        return None
    return VisualFrame(
        runtime_id=runtime_id,
        sequence=sequence,
        timestamp=timestamp,
        camera_rgb=camera,
        map_rgb=map_image,
        status=str(value.get("status", "tracking")),
        fused_keyframes=fused,
        rejected_keyframes=rejected,
        skipped_keyframes=skipped,
        coverage=coverage,
        camera_overlay_rgb=camera_overlay,
    )


class LSLVisualStreamOutlet:
    def __init__(
        self,
        runtime_id: str,
        rate_hz: float = 8.0,
        *,
        jpeg_quality: int = 78,
        stream_outlet: Any | None = None,
    ) -> None:
        if rate_hz <= 0.0:
            raise ValueError("visual stream rate must be positive")
        if stream_outlet is None:
            from pylsl import StreamInfo, StreamOutlet

            info = StreamInfo(STREAM_NAME, STREAM_TYPE, 1, 0, "string", runtime_id)
            stream_outlet = StreamOutlet(info)
        self.runtime_id = runtime_id
        self._outlet = stream_outlet
        self._interval = 1.0 / float(rate_hz)
        self._jpeg_quality = int(jpeg_quality)
        self._last_sent = float("-inf")
        self._sequence = 0

    def publish(
        self,
        camera_rgb: np.ndarray,
        map_rgb: np.ndarray,
        *,
        status: str,
        fused_keyframes: int,
        rejected_keyframes: int,
        coverage: float,
        skipped_keyframes: int = 0,
        now: float | None = None,
    ) -> bool:
        current = monotonic() if now is None else float(now)
        if current - self._last_sent < self._interval - 1e-9:
            return False
        self._last_sent = current
        payload = encode_visual_frame(
            runtime_id=self.runtime_id,
            sequence=self._sequence,
            camera_rgb=camera_rgb,
            map_rgb=map_rgb,
            status=status,
            fused_keyframes=fused_keyframes,
            rejected_keyframes=rejected_keyframes,
            skipped_keyframes=skipped_keyframes,
            coverage=coverage,
            jpeg_quality=self._jpeg_quality,
        )
        self._outlet.push_sample([payload])
        self._sequence += 1
        return True

    def close(self) -> None:
        self._outlet = None


class LSLVisualStreamSource:
    def __init__(
        self,
        *,
        resolve_byprop: Any | None = None,
        stream_inlet: Any | None = None,
        clock: Any = monotonic,
        resolve_interval: float = 0.5,
        stream_timeout: float = 1.0,
    ) -> None:
        if resolve_byprop is None or stream_inlet is None:
            from pylsl import StreamInlet
            from pylsl import resolve_byprop as pylsl_resolve_byprop

            resolve_byprop = resolve_byprop or pylsl_resolve_byprop
            stream_inlet = stream_inlet or StreamInlet
        self._resolve_byprop = resolve_byprop
        self._stream_inlet = stream_inlet
        self._clock = clock
        self._resolve_interval = float(resolve_interval)
        self._stream_timeout = float(stream_timeout)
        self._last_resolve = float("-inf")
        self._inlets: dict[str, Any] = {}
        self._latest: dict[str, VisualFrame] = {}
        self._last_sample_at: dict[str, float] = {}

    @staticmethod
    def _stream_id(stream: Any) -> str:
        source_id = getattr(stream, "source_id", None)
        return str(source_id() if callable(source_id) else id(stream))

    def _ensure_inlets(self) -> None:
        now = float(self._clock())
        if now - self._last_resolve < self._resolve_interval:
            return
        self._last_resolve = now
        for stream in self._resolve_byprop("type", STREAM_TYPE, timeout=0.05):
            stream_id = self._stream_id(stream)
            if stream_id not in self._inlets:
                self._inlets[stream_id] = self._stream_inlet(stream, max_buflen=1)

    def read_latest(self, runtime_id: str | None = None) -> VisualFrame | None:
        self._ensure_inlets()
        now = float(self._clock())
        for stream_id, inlet in tuple(self._inlets.items()):
            raw_latest: list[str] | None = None
            try:
                while True:
                    sample, _ = inlet.pull_sample(timeout=0.0)
                    if not sample:
                        break
                    raw_latest = sample
            except Exception:
                del self._inlets[stream_id]
                self._latest.pop(stream_id, None)
                self._last_sample_at.pop(stream_id, None)
                continue
            if raw_latest:
                frame = decode_visual_frame(raw_latest[0])
                previous = self._latest.get(stream_id)
                if (
                    frame is not None
                    and frame.runtime_id == stream_id
                    and (previous is None or frame.sequence > previous.sequence)
                ):
                    self._latest[stream_id] = frame
                    self._last_sample_at[stream_id] = now
        candidates = [
            frame
            for stream_id, frame in self._latest.items()
            if now - self._last_sample_at.get(stream_id, float("-inf")) <= self._stream_timeout
            and (runtime_id is None or frame.runtime_id == runtime_id)
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda frame: (frame.timestamp, frame.sequence))
