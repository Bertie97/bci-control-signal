"""Serializable endpoint options. Credential contents never belong here."""
from pathlib import Path
from types import SimpleNamespace

PATH_KEYS = ('certs', 'arm_ca', 'arm_cert', 'arm_key')
DEFAULT_CLOCK_PORT = 15410
DEFAULTS = dict(host='', server_name='', port=15215, clock_port=DEFAULT_CLOCK_PORT, arm_host='127.0.0.1', arm_port=18765, upstream_feedback=True)
KEYS = (*DEFAULTS, *PATH_KEYS, 'keyboard_relay')


def downstream_ports(value, *, keyboard_relay=False):
    parts = str(value).split('/')
    if not all(p.strip().isascii() and p.strip().isdigit() for p in parts):
        raise ValueError('下游端口格式：18765 或 18765/18775')
    ports = tuple(int(p) for p in parts)
    if len(ports) > 16 or len(set(ports)) != len(ports) or not all(1 <= p <= 65535 for p in ports):
        raise ValueError('下游端口必须在 1–65535 之间，不可重复，最多 16 个')
    if keyboard_relay and len(ports) != 1:
        raise ValueError('完整键盘指令转发仅支持一个下游端口')
    return ports


def validate_settings(settings):
    if not isinstance(settings, dict) or set(settings).difference(KEYS):
        raise ValueError('TLS 配置包含未知字段')
    for key, value in settings.items():
        if key in ('upstream_feedback', 'keyboard_relay'):
            if type(value) is not bool:
                raise ValueError('upstream_feedback: expected boolean')
        elif key == 'clock_port':
            if type(value) is not int or not 0 <= value <= 65535:
                raise ValueError('clock_port: expected 0–65535')
        elif key == 'arm_port':
            downstream_ports(value, keyboard_relay=settings.get('keyboard_relay', False))
        elif key == 'port':
            if type(value) is not int or not 1 <= value <= 65535:
                raise ValueError(f'{key}: expected port 1–65535')
        elif not isinstance(value, str) or (key in (*PATH_KEYS, 'arm_host') and not value.strip()):
            raise ValueError(f'{key}: invalid TLS setting')


def snapshot(options):
    return {key: str(value) if key in PATH_KEYS else value for key in KEYS
            if (value := getattr(options, key, None)) is not None}


def options_for(settings):
    validate_settings(settings)
    return SimpleNamespace(**(DEFAULTS | settings | {
        key: Path(settings[key]).expanduser() if key in settings else None for key in PATH_KEYS}))
