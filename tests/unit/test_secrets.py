"""Unit: key masking, fingerprints, atomic validated rotation, Fernet envelope."""

from __future__ import annotations

import os
import stat

import pytest
from cryptography.fernet import Fernet

from app.security.secrets import (
    SecretStore,
    constant_time_equals,
    decrypt_envelope,
    fernet_from_b64,
    key_fingerprint,
    mask_key,
)


def test_mask_and_fingerprint_are_non_reversible():
    key = "sk-fuyao-1234567890"  # gitleaks:allow test-only fake credential
    masked = mask_key(key)
    assert masked.endswith("7890")
    assert "123456" not in masked
    fp = key_fingerprint(key)
    assert len(fp) == 16 and key not in fp
    assert key_fingerprint(key) == fp
    assert key_fingerprint(key + "x") != fp


def test_rotate_requires_validation(tmp_path):
    store = SecretStore("", tmp_path / "fuyao_api_key")
    with pytest.raises(RuntimeError):
        store.rotate("new-key", validated=False)


def test_rotate_and_rollback_file(tmp_path):
    key_file = tmp_path / "fuyao_api_key"
    store = SecretStore("", key_file)
    store.persist_to_file("old-file-secret")
    store.load_from_file()
    store.rotate("new-secret", validated=True)
    assert store.get() == "new-secret"
    mode = stat.S_IMODE(os.stat(key_file).st_mode)
    assert mode == 0o600
    assert store.rollback_file() is True
    assert store.get() == "old-file-secret"
    # second rollback has no backup file left
    assert store.rollback_file() is False


def test_persist_is_atomic_and_0600(tmp_path):
    key_file = tmp_path / "nested" / "fuyao_api_key"
    store = SecretStore("", key_file)
    store.persist_to_file("abc")
    assert key_file.read_text() == "abc"
    assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600
    assert not (tmp_path / "nested" / "fuyao_api_key.tmp").exists()


def test_fernet_envelope_roundtrip_and_tamper():
    f = fernet_from_b64(Fernet.generate_key().decode())
    token = f.encrypt(b"secret payload")
    assert b"secret payload" not in token
    assert decrypt_envelope(f, token) == b"secret payload"
    tampered = token[:-2] + b"XX"
    with pytest.raises(ValueError):
        decrypt_envelope(f, tampered)


def test_constant_time_equals():
    assert constant_time_equals("abc", "abc")
    assert not constant_time_equals("abc", "abd")
