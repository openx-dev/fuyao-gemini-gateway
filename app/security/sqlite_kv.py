"""Encrypted SQLite implementation of the py-key-value ``AsyncKeyValue`` protocol.

Used as FastMCP GoogleProvider ``client_storage`` so OAuth client registrations
and token state survive process restarts without Redis or any external service.

Values are JSON dicts; each value is Fernet-encrypted. Keys are stored only as a
SHA-256 digest. TTL is expressed by an absolute expiry timestamp.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from ..observability.audit import sha256_text
from ..observability.timeutil import parse_iso, utcnow, utcnow_iso
from ..storage.db import Database
from .secrets import decrypt_envelope, encrypt_envelope

MAX_VALUE_BYTES = 512 * 1024


class EncryptedSqliteKV:
    """Protocol-compatible with ``key_value.aio.AsyncKeyValue``."""

    def __init__(self, db: Database, fernet, *, namespace_prefix: str = "oauth") -> None:
        self.db = db
        self._fernet = fernet
        self._ns_prefix = namespace_prefix

    def _require_fernet(self):
        if self._fernet is None:
            raise RuntimeError("OAuth storage Fernet key is not configured")
        return self._fernet

    def _ns(self, collection: str | None) -> str:
        return f"{self._ns_prefix}:{collection}" if collection else self._ns_prefix

    @staticmethod
    def _kh(key: str) -> str:
        return sha256_text(key)

    def _enc(self, value: Mapping[str, Any], ttl: float | None) -> tuple[bytes, str | None]:
        raw = json.dumps(dict(value), ensure_ascii=False, default=str).encode()
        if len(raw) > MAX_VALUE_BYTES:
            raise ValueError("oauth KV value exceeds 512KiB limit")
        expires = None
        if ttl is not None:
            from datetime import timedelta

            expires = (utcnow() + timedelta(seconds=float(ttl))).isoformat()
        return encrypt_envelope(self._require_fernet(), raw), expires

    def _dec(self, blob: bytes) -> dict[str, Any]:
        return json.loads(decrypt_envelope(self._require_fernet(), blob).decode())

    def _expired(self, expires_at: str | None) -> bool:
        if not expires_at:
            return False
        dt = parse_iso(expires_at)
        return dt is not None and dt <= utcnow()

    async def get(self, key: str, *, collection: str | None = None) -> dict[str, Any] | None:
        row = await self.db.fetch_one(
            "SELECT encrypted_value, expires_at FROM auth_kv WHERE namespace=? AND key_hash=?",
            (self._ns(collection), self._kh(key)),
        )
        if row is None:
            return None
        if self._expired(row["expires_at"]):
            await self.delete(key, collection=collection)
            return None
        return self._dec(row["encrypted_value"])

    async def ttl(
        self, key: str, *, collection: str | None = None
    ) -> tuple[dict[str, Any] | None, float | None]:
        row = await self.db.fetch_one(
            "SELECT encrypted_value, expires_at FROM auth_kv WHERE namespace=? AND key_hash=?",
            (self._ns(collection), self._kh(key)),
        )
        if row is None:
            return None, None
        if self._expired(row["expires_at"]):
            await self.delete(key, collection=collection)
            return None, None
        remaining = None
        if row["expires_at"]:
            remaining = max(0.0, (parse_iso(row["expires_at"]) - utcnow()).total_seconds())
        return self._dec(row["encrypted_value"]), remaining

    async def put(
        self,
        key: str,
        value: Mapping[str, Any],
        *,
        collection: str | None = None,
        ttl: float | None = None,
    ) -> None:
        blob, expires = self._enc(value, ttl)
        await self.db.execute(
            "INSERT INTO auth_kv(namespace,key_hash,encrypted_value,expires_at,updated_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(namespace,key_hash) DO UPDATE SET "
            "encrypted_value=excluded.encrypted_value, expires_at=excluded.expires_at, "
            "updated_at=excluded.updated_at",
            (self._ns(collection), self._kh(key), blob, expires, utcnow_iso()),
        )

    async def delete(self, key: str, *, collection: str | None = None) -> bool:
        rows = await self.db.execute(
            "DELETE FROM auth_kv WHERE namespace=? AND key_hash=?",
            (self._ns(collection), self._kh(key)),
        )
        return rows > 0

    async def get_many(
        self, keys: Sequence[str], *, collection: str | None = None
    ) -> list[dict[str, Any] | None]:
        return [await self.get(k, collection=collection) for k in keys]

    async def ttl_many(
        self, keys: Sequence[str], *, collection: str | None = None
    ) -> list[tuple[dict[str, Any] | None, float | None]]:
        return [await self.ttl(k, collection=collection) for k in keys]

    async def put_many(
        self,
        keys: Sequence[str],
        values: Sequence[Mapping[str, Any]],
        *,
        collection: str | None = None,
        ttl: float | None = None,
    ) -> None:
        if len(keys) != len(values):
            raise ValueError("keys/values length mismatch")
        for k, v in zip(keys, values, strict=True):
            await self.put(k, v, collection=collection, ttl=ttl)

    async def delete_many(self, keys: Sequence[str], *, collection: str | None = None) -> int:
        count = 0
        for k in keys:
            if await self.delete(k, collection=collection):
                count += 1
        return count

    async def purge_expired(self) -> int:
        now = utcnow_iso()
        return await self.db.execute(
            "DELETE FROM auth_kv WHERE expires_at IS NOT NULL AND expires_at < ?", (now,)
        )
