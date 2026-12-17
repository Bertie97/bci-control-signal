"""Serializable endpoint options. Credential contents never belong here."""
from pathlib import Path
from types import SimpleNamespace

PATH_KEYS = ('certs', 'arm_ca', 'arm_cert', 'arm_key')
DEFAULT_CLOCK_PORT = 15410
DEFAULTS = dict(host='', server_name='', port=15215, clock_port=DEFAULT_CLOCK_PORT, arm_host='127.0.0.1', arm_port=18765, upstream_feedback=True)
KEYS = (*DEFAULTS, *PATH_KEYS, 'keyboard_relay')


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
        elif key in ('port', 'arm_port'):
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
