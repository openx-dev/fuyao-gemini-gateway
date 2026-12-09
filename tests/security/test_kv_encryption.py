"""Security: OAuth KV encrypted at rest, TTL semantics, tamper detection."""

from __future__ import annotations

import time

import pytest
from cryptography.fernet import Fernet

from app.security.sqlite_kv import EncryptedSqliteKV


async def test_values_are_fernet_encrypted_on_disk(db):
    fernet = Fernet(Fernet.generate_key())
    kv = EncryptedSqliteKV(db, fernet)
    await kv.put(
        "client:abc",
        {"refresh_token": "ya29.secret-token", "sub": "s1"},
        collection="registrations",
    )
    got = await kv.get("client:abc", collection="registrations")
    assert got["refresh_token"] == "ya29.secret-token"

    raw_rows = await db.fetch_all("SELECT key_hash, encrypted_value FROM auth_kv")
    assert raw_rows, "auth_kv row expected"
    for row in raw_rows:
        value = row["encrypted_value"]
        blob = bytes(value) if isinstance(value, (bytes, bytearray)) else str(value).encode()
        assert b"ya29.secret-token" not in blob
        assert "client:abc" not in row["key_hash"]
        # Fernet.encrypt() returns the urlsafe-base64 token text, which starts
        # with "gAAAAA"; the 0x80 version byte is inside the decoded token.
        assert blob.startswith(b"gAAAAA")
        # round-trips through Fernet and the 0x80 version byte is present decoded
        import base64

        assert base64.urlsafe_b64decode(blob)[0] == 0x80
        decrypted = fernet.decrypt(blob)
        assert b"ya29.secret-token" in decrypted  # only after decryption


async def test_ttl_expiry(db):
    kv = EncryptedSqliteKV(db, Fernet(Fernet.generate_key()))
    await kv.put("k1", {"v": 1}, ttl=0.2)
    assert (await kv.ttl("k1"))[0] == {"v": 1}
    time.sleep(0.3)
    assert await kv.get("k1") is None


async def test_missing_fernet_refuses(db):
    kv = EncryptedSqliteKV(db, None)
    with pytest.raises(RuntimeError):
        await kv.put("k", {"a": 1})


async def test_tampered_ciphertext_rejected(db):
    fernet = Fernet(Fernet.generate_key())
    kv = EncryptedSqliteKV(db, fernet)
    await kv.put("k", {"v": 1})
    await db.execute(
        "UPDATE auth_kv SET encrypted_value=? WHERE 1=1", (b"gAAAAAgarbagegarbagegarbage",)
    )
    with pytest.raises(ValueError, match="tampered"):
        await kv.get("k")


async def test_delete_and_purge(db):
    kv = EncryptedSqliteKV(db, Fernet(Fernet.generate_key()))
    await kv.put("a", {"v": 1})
    await kv.put("b", {"v": 2}, ttl=0.1)
    assert await kv.delete("a")
    assert await kv.get("a") is None
    assert not await kv.delete("a")
    time.sleep(0.2)
    assert (await kv.purge_expired()) >= 1
