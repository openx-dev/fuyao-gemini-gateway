"""Server-side secret handling: Fuyao API key file, Fernet envelopes, hashing.

The upstream key never lives in app_settings / logs / backups metadata. It is
kept either in the process environment or a chmod 0600 file next to the DB.
Rotation is atomic and only commits after a live validation succeeds.
"""

from __future__ import annotations

import hmac
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from ..observability.audit import sha256_text
from ..observability.timeutil import utcnow_iso


def mask_key(key: str) -> str:
    """Only ever surface the last 4 chars to the browser."""
    if not key:
        return ""
    tail = key[-4:]
    return f"••••••••{tail}" if len(key) > 4 else "••••"


def key_fingerprint(key: str) -> str:
    """Non-reversible fingerprint used to detect a change."""
    return sha256_text(f"fuyao-key|{key}")[:16]


def generate_fernet_key() -> str:
    return Fernet.generate_key().decode()


def fernet_from_b64(key_material: str) -> Fernet:
    return Fernet(key_material.encode() if isinstance(key_material, str) else key_material)


def fernet_derive(secret: str, salt: bytes) -> Fernet:
    """Derive a Fernet key from a stable high-entropy secret + fixed salt."""
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=200_000)
    import base64

    return Fernet(base64.urlsafe_b64encode(kdf.derive(secret.encode())))


class SecretStore:
    """Loads/persists the Fuyao key from env or a 0600 file."""

    def __init__(self, env_key: str, key_file: Path) -> None:
        self._env_key = env_key or ""
        self._key_file = Path(key_file)
        self._active = env_key
        self._source = "env" if env_key else ("file" if self._key_file.exists() else "none")

    @property
    def source(self) -> str:
        return self._source

    def get(self) -> str:
        return self._active

    def exists(self) -> bool:
        return bool(self._active)

    def masked(self) -> str:
        return mask_key(self._active)

    def fingerprint(self) -> str:
        return key_fingerprint(self._active) if self._active else ""

    @classmethod
    def from_settings(cls, settings) -> SecretStore:
        env_key = settings.fuyao_api_key
        return cls(env_key, settings.key_file_path)

    def load_from_file(self) -> str:
        if self._key_file.exists():
            val = self._key_file.read_text(encoding="utf-8").strip()
            self._active = val
            self._source = "file"
            return val
        return ""

    def persist_to_file(self, key: str) -> None:
        path = self._key_file
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(key)
        os.replace(tmp, path)
        os.chmod(path, 0o600)

    def rotate(self, new_key: str, *, validated: bool) -> str:
        """Atomically switch to new_key. Caller MUST have validated it first."""
        if not validated:
            raise RuntimeError("refusing to rotate an unvalidated upstream key")
        old_file = self._key_file.with_suffix(".key.bak")
        if self._key_file.exists():
            old_file.write_text(self._key_file.read_text(encoding="utf-8"))
            os.chmod(old_file, 0o600)
        self.persist_to_file(new_key)
        self._active = new_key
        self._source = "file"
        return self.fingerprint()

    def rollback_file(self) -> bool:
        old_file = self._key_file.with_suffix(".key.bak")
        if old_file.exists():
            os.replace(old_file, self._key_file)
            os.chmod(self._key_file, 0o600)
            self._active = self._key_file.read_text(encoding="utf-8").strip()
            self._source = "file"
            return True
        return False


def encrypt_envelope(fernet: Fernet, plaintext: bytes) -> bytes:
    return fernet.encrypt(plaintext)


def decrypt_envelope(fernet: Fernet, token: bytes) -> bytes:
    try:
        return fernet.decrypt(token)
    except InvalidToken:
        raise ValueError("invalid or tampered ciphertext") from None


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def rotated_at_tag() -> str:
    return utcnow_iso()
