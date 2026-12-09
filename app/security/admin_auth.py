"""Independent admin console identity (PRD-F13 / design M11).

- Argon2id password hashing; no self-registration.
- Random session id; only SHA-256(session id) persisted; cookie holds raw id.
- Double-submit CSRF (cookie + header).
- Failed-attempt lockout persisted in SQLite (survives restart).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from starlette.requests import Request
from starlette.responses import Response

from ..observability.audit import stable_hash
from ..observability.timeutil import parse_iso, utcnow, utcnow_iso
from ..storage.db import Database, new_id

SESSION_COOKIE = "fuyao_admin"
CSRF_COOKIE = "fuyao_csrf"
CSRF_HEADER = "x-csrf-token"
SESSION_TTL_MINUTES = 30
MAX_FAILED_ATTEMPTS = 5
LOCK_MINUTES = 15
# Per-IP brute-force throttle (PRD-F17), independent of the per-account lock.
MAX_IP_FAILURES = 10
IP_WINDOW_MINUTES = 15

ph = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2)


def hash_password(password: str) -> str:
    return ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return ph.verify(stored_hash, password)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def _sid_hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


@dataclass
class SessionInfo:
    sid: str
    admin_id: str
    login_name: str
    csrf: str
    expires_at: str


class AdminAuthenticator:
    def __init__(self, db: Database, *, secure_cookie: bool = True) -> None:
        self.db = db
        self.secure_cookie = secure_cookie

    async def has_admin(self) -> bool:
        row = await self.db.fetch_one("SELECT 1 FROM admin_accounts WHERE is_active=1 LIMIT 1")
        return row is not None

    async def create_admin(self, login_name: str, password: str) -> str:
        admin_id = new_id("adm_")
        now = utcnow_iso()
        await self.db.execute(
            "INSERT INTO admin_accounts(id,login_name,password_hash,is_active,"
            "failed_attempts,created_at,updated_at) VALUES(?,?,?,1,0,?,?)",
            (admin_id, login_name, hash_password(password), now, now),
        )
        return admin_id

    async def reset_password(self, login_name: str, password: str) -> None:
        await self.db.execute(
            "UPDATE admin_accounts SET password_hash=?, failed_attempts=0, "
            "locked_until=NULL, updated_at=? WHERE login_name=?",
            (hash_password(password), utcnow_iso(), login_name),
        )

    async def is_locked(self, admin_row) -> bool:
        if admin_row["locked_until"]:
            until = parse_iso(admin_row["locked_until"])
            if until and until > utcnow():
                return True
        return False

    async def ip_throttled(self, ip: str) -> bool:
        """True while `ip` has too many failures inside the rolling window."""
        if not ip:
            return False
        row = await self.db.fetch_one(
            "SELECT fail_count,last_at FROM login_ip_failures WHERE ip=?", (ip,)
        )
        if row is None:
            return False
        last = parse_iso(row["last_at"])
        if last is None or utcnow() - last >= timedelta(minutes=IP_WINDOW_MINUTES):
            return False
        return int(row["fail_count"]) >= MAX_IP_FAILURES

    async def record_ip_failure(self, ip: str) -> int:
        if not ip:
            return 0
        now = utcnow_iso()
        row = await self.db.fetch_one(
            "SELECT fail_count,first_at,last_at FROM login_ip_failures WHERE ip=?", (ip,)
        )
        last = parse_iso(row["last_at"]) if row else None
        if row is None or last is None or utcnow() - last >= timedelta(minutes=IP_WINDOW_MINUTES):
            await self.db.execute(
                "INSERT INTO login_ip_failures(ip,fail_count,first_at,last_at) "
                "VALUES(?,1,?,?) ON CONFLICT(ip) DO UPDATE SET fail_count=1,"
                "first_at=excluded.first_at,last_at=excluded.last_at",
                (ip, now, now),
            )
            return 1
        count = int(row["fail_count"]) + 1
        await self.db.execute(
            "UPDATE login_ip_failures SET fail_count=?, last_at=? WHERE ip=?",
            (count, now, ip),
        )
        return count

    async def clear_ip_failures(self, ip: str) -> None:
        if ip:
            await self.db.execute("DELETE FROM login_ip_failures WHERE ip=?", (ip,))

    async def authenticate(self, login_name: str, password: str) -> tuple[bool, str]:
        row = await self.db.fetch_one(
            "SELECT * FROM admin_accounts WHERE login_name=? AND is_active=1", (login_name,)
        )
        if row is None:
            return False, "账号或密码错误"
        if await self.is_locked(row):
            return False, f"账号已锁定，请 {LOCK_MINUTES} 分钟后再试"
        if not verify_password(row["password_hash"], password):
            attempts = int(row["failed_attempts"]) + 1
            locked = None
            if attempts >= MAX_FAILED_ATTEMPTS:
                locked = (utcnow() + timedelta(minutes=LOCK_MINUTES)).isoformat()
            await self.db.execute(
                "UPDATE admin_accounts SET failed_attempts=?, locked_until=?, updated_at=? WHERE id=?",
                (attempts, locked, utcnow_iso(), row["id"]),
            )
            return False, "账号或密码错误"
        await self.db.execute(
            "UPDATE admin_accounts SET failed_attempts=0, locked_until=NULL, updated_at=? WHERE id=?",
            (utcnow_iso(), row["id"]),
        )
        return True, "ok"

    async def create_session(self, admin_id: str, login_name: str) -> SessionInfo:
        sid = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        expires = (utcnow() + timedelta(minutes=SESSION_TTL_MINUTES)).isoformat()
        await self.db.execute(
            "INSERT INTO admin_sessions(id_hash,admin_id,csrf_secret_hash,created_at,expires_at) "
            "VALUES(?,?,?,?,?)",
            (_sid_hash(sid), admin_id, _sid_hash(csrf), utcnow_iso(), expires),
        )
        return SessionInfo(sid, admin_id, login_name, csrf, expires)

    def set_cookies(self, response: Response, info: SessionInfo) -> None:
        response.set_cookie(
            SESSION_COOKIE,
            info.sid,
            max_age=SESSION_TTL_MINUTES * 60,
            httponly=True,
            secure=self.secure_cookie,
            samesite="strict",
            path="/admin",
        )
        response.set_cookie(
            CSRF_COOKIE,
            info.csrf,
            max_age=SESSION_TTL_MINUTES * 60,
            httponly=False,
            secure=self.secure_cookie,
            samesite="strict",
            path="/admin",
        )

    def clear_cookies(self, response: Response) -> None:
        response.delete_cookie(SESSION_COOKIE, path="/admin")
        response.delete_cookie(CSRF_COOKIE, path="/admin")

    async def current_session(self, request: Request) -> SessionInfo | None:
        sid = request.cookies.get(SESSION_COOKIE)
        if not sid:
            return None
        row = await self.db.fetch_one(
            "SELECT s.*, a.login_name FROM admin_sessions s "
            "JOIN admin_accounts a ON a.id=s.admin_id "
            "WHERE s.id_hash=? AND s.revoked_at IS NULL AND a.is_active=1",
            (_sid_hash(sid),),
        )
        if row is None:
            return None
        if parse_iso(row["expires_at"]) <= utcnow():
            return None
        return SessionInfo(
            sid=sid,
            admin_id=row["admin_id"],
            login_name=row["login_name"],
            csrf=row["csrf_secret_hash"],
            expires_at=row["expires_at"],
        )

    async def revoke(self, sid: str) -> None:
        await self.db.execute(
            "UPDATE admin_sessions SET revoked_at=? WHERE id_hash=?",
            (utcnow_iso(), _sid_hash(sid)),
        )

    def validate_csrf(self, request: Request, session: SessionInfo) -> bool:
        token = request.headers.get(CSRF_HEADER) or ""
        cookie = request.cookies.get(CSRF_COOKIE) or ""
        if not token or not cookie:
            return False
        # session.csrf stores sha256 of the csrf secret; cookie carries raw secret
        if not hmac.compare_digest(_sid_hash(cookie), session.csrf):
            return False
        return hmac.compare_digest(token, cookie)


def actor_digest(session: SessionInfo | None) -> str | None:
    return stable_hash(session.admin_id) if session else None
