"""Decode panel data delivered by the authenticated keyboard connection."""
import base64
import json
import time
import zlib

from .arm_telemetry import decode_telemetry
from .arm_workspace import decode_workspace


class PanelFeedback:
    def __init__(self, telemetry, workspace, source, task):
        self.telemetry, self.workspace = telemetry, workspace
        self.source, self.task = source, task
        self.catalog_replies = {}

    def __call__(self, raw):
        if raw is None:
            self.telemetry.clear('TLS 已断开 / TLS disconnected')
            self.workspace.latest = None
            self.workspace.error = self.telemetry.error
            return
        try:
            packet = json.loads(raw)
            if not isinstance(packet, dict) or packet.get('control_source') != self.source or packet.get('task') != self.task:
                return
            if packet.get('event') == 'catalog_status':
                if len(self.catalog_replies) >= 8:
                    self.catalog_replies.clear()
                self.catalog_replies[packet['id']] = packet
                return
            if 'section_zlib' in packet:
                if not 0 <= time.time() - packet['timestamp'] < 3:
                    return
                decoder = zlib.decompressobj()
                section = decoder.decompress(base64.b64decode(packet.pop('section_zlib'), validate=True), 8 << 20)
                if not decoder.eof or decoder.unused_data:
                    return
                packet['section'] = json.loads(section)
                self.workspace.latest = decode_workspace(json.dumps(packet), self.source, self.task)
                self.workspace.updated = time.monotonic()
                self.workspace.error = ''
                return
            sample = decode_telemetry(raw, self.source, self.task)
            if sample.get('source_kind') == 'simulation':
                return
            with self.telemetry.lock:
                if self.telemetry.authority is None:
                    self.telemetry._reset_authority('tls')
            self.telemetry.accept(sample, 'tls')
        except (ValueError, TypeError, KeyError, zlib.error, OverflowError, RecursionError):
            return
