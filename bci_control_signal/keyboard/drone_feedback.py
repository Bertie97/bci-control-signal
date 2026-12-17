"""Decode only samples returned by the selected, authenticated drone."""
import json
from time import monotonic

from .fence_estimate import parse_fence_estimate
from .runtime import parse_heartbeat
from .tello_state import parse_tello_state
from .visual_stream import decode_visual_frame


class Source:
    def __init__(self, decode):
        self.decode = decode
        self.current = self.latest = None
        self.seen = 0

    def read_latest(self, identity=None):
        value, self.latest = self.latest, None
        if hasattr(value, 'runtime_id') and identity is not None and value.runtime_id != identity:
            return None
        return value

    def live_heartbeats(self):
        return (self.current,) if self.current and monotonic() - self.seen < 1.25 else ()


class DroneFeedback:
    def __init__(self):
        self.sources = {k: Source(f) for k, f in (
            ('runtime', parse_heartbeat), ('visual', decode_visual_frame),
            ('telemetry', parse_tello_state), ('estimate', parse_fence_estimate),
            ('safety', json.loads))}

    def receive(self, raw):
        if raw is None:
            for source in self.sources.values():
                source.current = source.latest = None
            return
        topic, text = json.loads(raw)
        source = self.sources[topic]
        source.latest = source.current = source.decode(text)
        source.seen = monotonic()
