"""Protocol catalogs and read-only LSL source discovery shared by both UIs."""

import json
from pathlib import Path

from .bridge import BridgeConfig


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def resolve_output_protocol_path(path: str | Path) -> Path:
    if str(path) == 'arm-library':
        raise ValueError('机械臂动作库须通过下游 mTLS 连接获取')
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        return candidate
    project_path = PROJECT_ROOT / candidate
    return project_path if project_path.exists() else candidate.resolve()


def load_output_protocol(path: str | Path) -> tuple[str, str, dict[str, tuple[str, float]]]:
    resolved = resolve_output_protocol_path(path)
    data = json.loads(resolved.read_text(encoding="utf-8"))
    if 'actions' in data:
        from ..actions.catalog import smbridge_output_catalog
        return 'BCI Arm Control', 'BCIControlSignal', smbridge_output_catalog(data)
    mappings = data.get("mappings")
    if not isinstance(mappings, dict) or not mappings:
        raise ValueError("protocol mappings must be a non-empty object")
    catalog: dict[str, tuple[str, float]] = {}
    for raw in mappings.values():
        if not isinstance(raw, dict):
            raise ValueError("protocol mapping entries must be objects")
        signal, action = raw.get("signal"), raw.get("action")
        value = raw.get("value")
        if not isinstance(signal, str) or not signal or not isinstance(action, str) or not action:
            raise ValueError("protocol mappings require signal and action strings")
        if not isinstance(value, (int, float)):
            raise ValueError("protocol mapping values must be numeric")
        definition = (action, float(value))
        if signal in catalog and catalog[signal] != definition:
            raise ValueError(f"conflicting protocol definition for signal: {signal}")
        catalog[signal] = definition
    stream_name = data.get("stream_name")
    stream_type = data.get("stream_type")
    if not isinstance(stream_name, str) or not stream_name:
        raise ValueError("protocol stream_name must be a non-empty string")
    if not isinstance(stream_type, str) or not stream_type:
        raise ValueError("protocol stream_type must be a non-empty string")
    return stream_name, stream_type, catalog


def discover_lsl_streams(timeout: float = 0.2) -> list[dict[str, str]]:
    """Return a stable, user-facing snapshot of all currently visible LSL outlets."""
    try:
        from pylsl import resolve_streams
    except ImportError:
        return []
    try:
        streams = resolve_streams(wait_time=timeout)
    except Exception:
        return []
    result = []
    seen: set[tuple[str, str, str, str]] = set()
    for stream in streams:
        try:
            item = {
                "name": str(stream.name()),
                "type": str(stream.type()),
                "source_id": str(stream.source_id()),
                "channels": str(stream.channel_count()),
                "nominal_srate": str(float(stream.nominal_srate())),
            }
        except Exception:
            continue
        key = tuple(item.values())
        if key not in seen:
            seen.add(key)
            result.append(item)
    return sorted(result, key=lambda item: (item["name"], item["type"], item["source_id"]))


def adopt_lsl_rate(config: BridgeConfig, streams: list[dict[str, str]]) -> float | None:
    """Use the first configured regular-rate LSL source as the default bridge clock."""
    for mapping in config.mappings:
        if mapping.input_mode != "lsl":
            continue
        stream = next(
            (
                candidate
                for candidate in streams
                if candidate.get(mapping.stream_property) == mapping.stream_name
                and candidate["type"] == mapping.stream_type
            ),
            None,
        )
        if stream is None:
            continue
        rate_hz = float(stream.get("nominal_srate", "0"))
        if rate_hz > 0:
            config.input_rate_hz = rate_hz
            config.output_rate_hz = rate_hz
            return rate_hz
    return None
