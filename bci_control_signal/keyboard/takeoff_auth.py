"""Ed25519 single-packet authorization for remote takeoff."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from time import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

AUTHORIZATION_VERSION = 2
_PEM_PUBLIC_KEY_PATTERN = re.compile(
    rb"-----BEGIN PUBLIC KEY-----.*?-----END PUBLIC KEY-----", re.DOTALL
)


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def public_key_id(public_key: Ed25519PublicKey) -> str:
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def _load_public_keys(paths: Path | Iterable[Path]) -> dict[str, Ed25519PublicKey]:
    configured_paths = [paths] if isinstance(paths, Path) else list(paths)
    if not configured_paths:
        raise ValueError("at least one takeoff public key file is required")
    keys: dict[str, Ed25519PublicKey] = {}
    for path in configured_paths:
        data = Path(path).read_bytes()
        candidates = _PEM_PUBLIC_KEY_PATTERN.findall(data)
        if not candidates:
            candidates = []
            for raw_line in data.splitlines():
                line = raw_line.strip()
                if not line or line.startswith(b"#"):
                    continue
                fields = line.split()
                if len(fields) < 2 or fields[0] != b"ssh-ed25519":
                    raise ValueError(f"unsupported takeoff public key or key options in {path}")
                candidates.append(b" ".join(fields[:2]))
        for encoded in candidates:
            loader = (
                serialization.load_pem_public_key
                if encoded.startswith(b"-----BEGIN")
                else serialization.load_ssh_public_key
            )
            key = loader(encoded)
            if not isinstance(key, Ed25519PublicKey):
                raise ValueError(f"takeoff public key must be Ed25519: {path}")
            key_id = public_key_id(key)
            keys[key_id] = key
    if not keys:
        raise ValueError("no takeoff public keys were loaded")
    return keys


def generate_keypair(private_path: Path, public_path: Path, *, public_format: str = "pem") -> None:
    private_key = Ed25519PrivateKey.generate()
    private_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    private_path.chmod(0o600)
    if public_format == "pem":
        public_bytes = private_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    elif public_format == "openssh":
        public_bytes = (
            private_key.public_key().public_bytes(
                serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
            )
            + b"\n"
        )
    else:
        raise ValueError("public format must be 'pem' or 'openssh'")
    public_path.write_bytes(public_bytes)


class TakeoffAuthorizationSigner:
    def __init__(self, private_key_path: Path) -> None:
        key = serialization.load_pem_private_key(private_key_path.read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("takeoff private key must be Ed25519")
        self._key = key
        self.key_id = public_key_id(key.public_key())

    def sign_request(
        self,
        *,
        task: str,
        controller_source_id: str,
        sequence: int,
        issued_at: float | None = None,
        lifetime_seconds: float = 30.0,
    ) -> dict[str, Any]:
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("takeoff sequence must be a non-negative integer")
        if lifetime_seconds <= 0.0:
            raise ValueError("takeoff authorization lifetime must be positive")
        now = time() if issued_at is None else float(issued_at)
        request = {
            "version": AUTHORIZATION_VERSION,
            "action": "takeoff",
            "request_id": str(uuid.uuid4()),
            "nonce": secrets.token_urlsafe(32),
            "task": str(task),
            "controller_source_id": str(controller_source_id),
            "sequence": sequence,
            "issued_at": now,
            "expires_at": now + float(lifetime_seconds),
            "key_id": self.key_id,
        }
        authorization = dict(request)
        authorization["signature"] = base64.b64encode(self._key.sign(_canonical(request))).decode(
            "ascii"
        )
        return authorization

    def sign_challenge(self, challenge: dict[str, Any]) -> dict[str, Any]:
        request = dict(challenge)
        request.pop("signature", None)
        request.update(key_id=self.key_id, action="takeoff", version=AUTHORIZATION_VERSION)
        authorization = dict(request)
        authorization["signature"] = base64.b64encode(self._key.sign(_canonical(request))).decode(
            "ascii"
        )
        return authorization


class TakeoffAuthorizationVerifier:
    def __init__(
        self,
        public_key_paths: Path | Iterable[Path],
        *,
        clock: Callable[[], float] = time,
        lifetime_seconds: float = 30.0,
    ) -> None:
        if lifetime_seconds <= 0.0:
            raise ValueError("takeoff authorization lifetime must be positive")
        self._keys = _load_public_keys(public_key_paths)
        self.key_ids = frozenset(self._keys)
        self.key_id = next(iter(self.key_ids)) if len(self.key_ids) == 1 else None
        self._clock = clock
        self._lifetime_seconds = float(lifetime_seconds)
        self._consumed: dict[str, float] = {}

    def clear(self) -> None:
        now = float(self._clock())
        self._consumed = {
            request_id: expires_at
            for request_id, expires_at in self._consumed.items()
            if expires_at >= now
        }

    def verify(
        self,
        authorization: Any,
        *,
        task: str,
        controller_source_id: str,
        sequence: int,
    ) -> tuple[bool, str]:
        if not isinstance(authorization, dict):
            return False, "missing_authorization"
        signature_text = authorization.get("signature")
        signed = {key: value for key, value in authorization.items() if key != "signature"}
        request_id = str(signed.get("request_id", ""))
        now = float(self._clock())
        self._consumed = {
            consumed_id: expires_at
            for consumed_id, expires_at in self._consumed.items()
            if expires_at >= now
        }
        if not request_id or request_id in self._consumed:
            return False, "replayed_request"
        key_id = str(signed.get("key_id", ""))
        key = self._keys.get(key_id)
        if key is None:
            return False, "unauthorized_key"
        expected = {
            "task": task,
            "controller_source_id": controller_source_id,
            "sequence": sequence,
            "key_id": key_id,
            "action": "takeoff",
            "version": AUTHORIZATION_VERSION,
        }
        if any(signed.get(key) != value for key, value in expected.items()):
            return False, "authorization_context_mismatch"
        try:
            issued_at = float(signed["issued_at"])
            expires_at = float(signed["expires_at"])
        except (KeyError, TypeError, ValueError):
            return False, "invalid_authorization_time"
        if issued_at > now + 5.0:
            return False, "authorization_from_future"
        if expires_at < now or now - issued_at > self._lifetime_seconds:
            return False, "authorization_expired"
        if expires_at <= issued_at or expires_at - issued_at > self._lifetime_seconds:
            return False, "invalid_authorization_lifetime"
        try:
            signature = base64.b64decode(str(signature_text), validate=True)
            key.verify(signature, _canonical(signed))
        except (InvalidSignature, ValueError, TypeError):
            return False, "invalid_signature"
        self._consumed[request_id] = expires_at
        return True, "authorized"
