"""Pairing credentials and authenticated encryption for device synchronization."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
from pathlib import Path
from typing import Any


class DeviceSecurityError(RuntimeError):
    """Pairing or authenticated encryption is unavailable/invalid."""


def new_pairing_token() -> str:
    return secrets.token_urlsafe(32)


def _cryptography():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives import hashes
    except ImportError as exc:
        raise DeviceSecurityError(
            "Для защищённой синхронизации установите cryptography"
        ) from exc
    return AESGCM, HKDF, hashes


def derive_key(token: str, device_id: str) -> bytes:
    if not token or not device_id:
        raise DeviceSecurityError("Нужны pairing token и device id")
    AESGCM, HKDF, hashes = _cryptography()
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=hashlib.sha256(device_id.encode("utf-8")).digest(),
        info=b"jarvis-device-sync-v1",
    ).derive(token.encode("utf-8"))


def encrypt_json(value: Any, token: str, device_id: str, *, associated_data: str = "") -> str:
    """Encrypt a JSON-compatible value; return base64(nonce || ciphertext)."""
    AESGCM, _HKDF, _hashes = _cryptography()
    nonce = os.urandom(12)
    plaintext = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    aad = associated_data.encode("utf-8")
    encrypted = AESGCM(derive_key(token, device_id)).encrypt(nonce, plaintext, aad)
    return base64.b64encode(nonce + encrypted).decode("ascii")


def decrypt_json(payload: str, token: str, device_id: str, *, associated_data: str = "") -> Any:
    """Authenticate and decrypt a payload; never fall back to plaintext."""
    AESGCM, _HKDF, _hashes = _cryptography()
    try:
        raw = base64.b64decode(payload, validate=True)
        if len(raw) < 12 + 16:
            raise ValueError("short encrypted payload")
        plaintext = AESGCM(derive_key(token, device_id)).decrypt(
            raw[:12], raw[12:], associated_data.encode("utf-8")
        )
        return json.loads(plaintext.decode("utf-8"))
    except Exception as exc:
        raise DeviceSecurityError("Не удалось authentify/расшифровать device payload") from exc


def verify_token(stored: str, presented: str | None) -> bool:
    if not stored or not presented:
        return False
    return hmac.compare_digest(stored.strip(), presented.strip())


def write_secret(path: Path, value: str) -> None:
    """Atomically write a pairing secret with owner-only permissions."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(value)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        try:
            path.chmod(0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_secret(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise DeviceSecurityError("Pairing key is not available") from exc


__all__ = [
    "DeviceSecurityError",
    "decrypt_json",
    "derive_key",
    "encrypt_json",
    "new_pairing_token",
    "read_secret",
    "verify_token",
    "write_secret",
]
