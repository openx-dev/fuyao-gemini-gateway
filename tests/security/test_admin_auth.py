"""Security: Argon2id admin auth, session storage, lockout (admin console)."""

from __future__ import annotations

from starlette.requests import Request

from app.security.admin_auth import (
    AdminAuthenticator,
    hash_password,
    verify_password,
)


def test_password_hash_is_argon2id_and_verifies():
    h = hash_password("Sup3rSecret!!")
    assert h.startswith("$argon2id$")
    assert h != "Sup3rSecret!!"
    assert verify_password(h, "Sup3rSecret!!")
    assert not verify_password(h, "wrong")


async def test_session_stores_only_hashes_and_csrf_double_submit(db):
    auth = AdminAuthenticator(db, secure_cookie=False)
    admin_id = await auth.create_admin("admin", "Sup3rSecret!!")
    info = await auth.create_session(admin_id, "admin")

    # Raw session id must never be persisted (only sha256).
    row = await db.fetch_one("SELECT * FROM admin_sessions WHERE admin_id=?", (admin_id,))
    assert row["id_hash"] != info.sid
    assert info.sid not in str(dict(row))
    assert row["csrf_secret_hash"] != info.csrf

    # Production loads the session from the raw sid cookie; the loaded
    # SessionInfo.csrf is the DB-stored sha256 of the double-submit secret.
    def _scope(extra_headers, cookies, method="POST", path="/admin/api/x"):
        # Starlette parses cookies only from the Cookie request header.
        cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()
        headers = list(extra_headers)
        if cookie_header:
            headers.append((b"cookie", cookie_header))
        return _make_request(
            {
                "type": "http",
                "headers": headers,
                "method": method,
                "path": path,
                "query_string": b"",
                "client": ("test", 0),
                "scheme": "http",
                "server": ("t", 80),
            }
        )

    sid_req = _scope([], {"fuyao_admin": info.sid}, method="GET", path="/admin/")
    found = await auth.current_session(sid_req)
    assert found is not None and found.admin_id == admin_id

    # validate_csrf: header must equal the raw cookie secret.
    good_req = _scope(
        [(b"x-csrf-token", info.csrf.encode())],
        {"fuyao_admin": info.sid, "fuyao_csrf": info.csrf},
    )
    assert auth.validate_csrf(good_req, found)

    bad_req = _scope(
        [(b"x-csrf-token", b"forged")],
        {"fuyao_admin": info.sid, "fuyao_csrf": info.csrf},
    )
    assert not auth.validate_csrf(bad_req, found)

    # revoke kills the session
    await auth.revoke(info.sid)
    assert await auth.current_session(sid_req) is None


async def test_failed_attempts_lock_account(db):
    auth = AdminAuthenticator(db, secure_cookie=False)
    await auth.create_admin("admin", "Sup3rSecret!!")
    # 5 wrong attempts: the fifth commits the lock but reports the generic
    # credential error; every subsequent attempt (even with the right password)
    # is refused with the lockout message.
    for _ in range(5):
        ok, _ = await auth.authenticate("admin", "bad")
        assert not ok
    ok, msg = await auth.authenticate("admin", "Sup3rSecret!!")
    assert not ok and "锁定" in msg


async def test_unknown_account_generic_error(db):
    auth = AdminAuthenticator(db, secure_cookie=False)
    ok, msg = await auth.authenticate("ghost", "x")
    assert not ok and msg == "账号或密码错误"


def _make_request(scope):
    return Request(scope)
