"""Admin console routes: HTML pages + JSON API (PRD F01-F14 / design 8).

Every /admin/api/* requires an admin session; mutating calls additionally
require a valid CSRF token. Errors never include tracebacks, keys or tokens.
"""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import FileResponse, RedirectResponse, Response
from starlette.routing import Route

from ..constants import (
    AUDIT_BACKUP,
    AUDIT_CONFIG_CHANGE,
    AUDIT_EXPORT,
    AUDIT_KEY_ROTATE,
    AUDIT_LOGIN,
    AUDIT_LOGIN_FAIL,
    AUDIT_LOGOUT,
    AUDIT_POLICY,
    AUDIT_SETUP,
    AUDIT_SYNC,
    OUTCOME_ERROR,
    OUTCOME_OK,
    SERVICE_IDS,
)
from ..health.probes import HealthMonitor, raw_http_probe, readiness
from ..observability.audit import new_trace_id, redact
from ..registry import publish_ready, services
from ..storage.backup import BackupManager
from .common import clamp_pagination, envelope, error_response, read_json

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

_DANGEROUS = {
    "/admin/api/credentials/rotate",
    "/admin/api/catalog/publish",
    "/admin/api/policies/rollback",
}


# ---------------------------------------------------------------------------
# Auth guards
# ---------------------------------------------------------------------------
def _templates(request: Request):
    return request.app.state.templates


async def _guard_api(request: Request):
    svc = services()
    session = await svc.admin_auth.current_session(request)
    if session is None:
        return None, error_response("AUTH_REQUIRED", "请先登录", 401, new_trace_id())
    if request.method in {"POST", "PUT", "DELETE", "PATCH"} and not svc.admin_auth.validate_csrf(
        request, session
    ):
        await svc.auditor.record(
            trace_id=new_trace_id(),
            event_type="CSRF_REJECTED",
            outcome=OUTCOME_ERROR,
            http_status=403,
        )
        return None, error_response(
            "CSRF_INVALID", "安全校验失败，请刷新页面重试", 403, new_trace_id()
        )
    if request.method in {"POST", "PUT", "DELETE", "PATCH"} and getattr(svc, "disk_low", False):
        return None, error_response(
            "DB_READONLY",
            "磁盘剩余空间低于阈值，已暂停配置写入（审计记录不受影响），请清理空间后重试",
            503,
            new_trace_id(),
        )
    return session, None


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
async def page_login(request: Request):
    svc = services()
    has_admin = await svc.admin_auth.has_admin()
    if not has_admin:
        return RedirectResponse("/admin/setup", status_code=302)
    tmpl = _templates(request)
    return tmpl.TemplateResponse(request, "login.html", {"error": "", "csrf": ""})


async def page_logout(request: Request):
    svc = services()
    session = await svc.admin_auth.current_session(request)
    if session:
        await svc.admin_auth.revoke(session.sid)
        await svc.auditor.record(
            trace_id=new_trace_id(),
            event_type=AUDIT_LOGOUT,
            outcome=OUTCOME_OK,
            actor_hash=session.admin_id,
        )
    resp = RedirectResponse("/admin/login", status_code=302)
    svc.admin_auth.clear_cookies(resp)
    return resp


async def page_setup(request: Request):
    svc = services()
    if await svc.admin_auth.has_admin():
        return RedirectResponse("/admin", status_code=302)
    tmpl = _templates(request)
    missing = svc.settings.missing_critical_config()
    return tmpl.TemplateResponse(
        request,
        "setup.html",
        {"missing": missing, "services": SERVICE_IDS, "official": _official_urls(svc)},
    )


def _official_urls(svc) -> dict[str, str]:
    return {sid: svc.settings.upstream_url(sid) for sid in SERVICE_IDS}


async def _page_guarded(request: Request, template: str, ctx: dict[str, Any] | None = None):
    svc = services()
    session = await svc.admin_auth.current_session(request)
    if session is None:
        return RedirectResponse("/admin/login", status_code=302)
    ctx = dict(ctx or {})
    ctx.update({"login_name": session.login_name, "csrf": request.cookies.get("fuyao_csrf", "")})
    return _templates(request).TemplateResponse(request, template, ctx)


async def page_dashboard(request: Request):
    svc = services()
    monitor = HealthMonitor(svc)
    stats = await monitor.stats()
    alerts = await monitor.list_alerts("OPEN")
    return await _page_guarded(
        request,
        "dashboard.html",
        {
            "stats": stats,
            "alerts": alerts,
            "state": svc.state,
            "published": svc.published,
        },
    )


async def page_upstreams(request: Request):
    svc = services()
    rows = await svc.db.fetch_all("SELECT * FROM upstream_servers ORDER BY id")
    counts = {
        r["upstream_id"]: r["c"]
        for r in await svc.db.fetch_all(
            "SELECT upstream_id, COUNT(*) c FROM discovered_tools WHERE lifecycle_state!='REMOVED' "
            "GROUP BY upstream_id"
        )
    }
    approved = {
        r["upstream_id"]: r["c"]
        for r in await svc.db.fetch_all(
            "SELECT t.upstream_id, COUNT(*) c FROM tool_policy p JOIN discovered_tools t "
            "ON t.tool_id=p.tool_id WHERE p.enabled=1 GROUP BY t.upstream_id"
        )
    }
    return await _page_guarded(
        request,
        "upstreams.html",
        {
            "servers": [dict(r) for r in rows],
            "counts": counts,
            "approved": approved,
            "official": _official_urls(svc),
        },
    )


async def page_tools(request: Request):
    return await _page_guarded(request, "tools.html", {"services": SERVICE_IDS})


async def page_diagnostics(request: Request):
    svc = services()
    rd = await readiness(svc)
    return await _page_guarded(request, "diagnostics.html", {"ready": rd})


async def page_audit(request: Request):
    return await _page_guarded(request, "audit.html", {"services": SERVICE_IDS})


async def page_settings(request: Request):
    svc = services()
    backups = await BackupManager(svc.db, svc.settings.backup_dir, svc.fernet_backup).list_backups()
    subjects = await svc.allowlist.list_subjects()
    settings_rows = await svc.db.fetch_all("SELECT key,value_json FROM app_settings")
    nonsecret = {r["key"]: json.loads(r["value_json"]) for r in settings_rows}
    return await _page_guarded(
        request,
        "settings.html",
        {
            "backups": backups,
            "subjects": subjects,
            "key_masked": svc.secrets.masked(),
            "key_source": svc.secrets.source,
            "nonsecret": nonsecret,
            "retention": svc.settings.audit_retention_days,
        },
    )


async def page_connect(request: Request):
    svc = services()
    base = svc.settings.public_base_url
    mcp_url = f"{base}/mcp" if base else ""
    callback_url = f"{base}/auth/callback" if base else ""
    oauth_configured = bool(
        base.startswith("https://")
        and svc.settings.google_client_id
        and svc.settings.google_client_secret
        and svc.settings.gateway_jwt_signing_key
    )
    return await _page_guarded(
        request,
        "connect.html",
        {
            "mcp_url": mcp_url,
            "callback_url": callback_url,
            "oauth_configured": oauth_configured,
        },
    )


# ---------------------------------------------------------------------------
# Auth API
# ---------------------------------------------------------------------------
async def api_login(request: Request):
    svc = services()
    form = await request.form()
    login_name = (form.get("login_name") or "").strip()
    password = form.get("password") or ""
    trace = new_trace_id()
    ip = request.client.host if request.client else ""
    if await svc.admin_auth.ip_throttled(ip):
        await svc.auditor.record(
            trace_id=trace, event_type=AUDIT_LOGIN_FAIL, outcome=OUTCOME_ERROR, http_status=429
        )
        tmpl = _templates(request)
        return tmpl.TemplateResponse(
            request,
            "login.html",
            {"error": "失败次数过多，请 15 分钟后再试", "csrf": ""},
            status_code=429,
        )
    ok, msg = await svc.admin_auth.authenticate(login_name, password)
    if not ok:
        await svc.admin_auth.record_ip_failure(ip)
        await svc.auditor.record(
            trace_id=trace, event_type=AUDIT_LOGIN_FAIL, outcome=OUTCOME_ERROR, http_status=401
        )
        tmpl = _templates(request)
        return tmpl.TemplateResponse(
            request, "login.html", {"error": msg, "csrf": ""}, status_code=401
        )
    await svc.admin_auth.clear_ip_failures(ip)
    row = await svc.db.fetch_one("SELECT id FROM admin_accounts WHERE login_name=?", (login_name,))
    info = await svc.admin_auth.create_session(row["id"], login_name)
    await svc.auditor.record(
        trace_id=trace,
        event_type=AUDIT_LOGIN,
        outcome=OUTCOME_OK,
        actor_hash=info.admin_id,
        http_status=200,
    )
    resp = RedirectResponse("/admin", status_code=302)
    svc.admin_auth.set_cookies(resp, info)
    return resp


# ---------------------------------------------------------------------------
# JSON APIs
# ---------------------------------------------------------------------------
async def api_status(request: Request):
    _, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    monitor = HealthMonitor(svc)
    return envelope(
        {
            "state": svc.state,
            "published": svc.published,
            "health": await monitor.stats(),
            "alerts": await monitor.list_alerts("OPEN"),
            "ready": await readiness(svc),
            "revision_no": svc.policy.revision_no,
            "approved_tool_count": len(svc.policy.public_names()),
        }
    )


async def api_upstreams(request: Request):
    _, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    rows = await svc.db.fetch_all("SELECT * FROM upstream_servers ORDER BY id")
    return envelope({"items": [dict(r) for r in rows]})


async def api_probe(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    sid = request.path_params["service"]
    if sid not in SERVICE_IDS:
        return error_response("INPUT_INVALID", "未知服务", 400, new_trace_id())
    result = await HealthMonitor(svc).probe_service(sid)
    status_code = 200 if result["status"] == "UP" else 502
    return envelope(result, ok=result["status"] == "UP", status_code=status_code)


async def api_set_upstream_enabled(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    sid = request.path_params["service"]
    if sid not in SERVICE_IDS:
        return error_response("INPUT_INVALID", "未知服务", 400, new_trace_id())
    body = await read_json(request)
    enabled = bool(body.get("enabled"))
    trace = new_trace_id()
    await svc.db.execute(
        "UPDATE upstream_servers SET enabled=?, updated_at=? WHERE id=?",
        (1 if enabled else 0, __now(), sid),
    )
    await svc.policy.reload()
    await svc.auditor.record(
        trace_id=trace,
        event_type=AUDIT_CONFIG_CHANGE,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
        service_id=sid,
    )
    return envelope(
        {
            "service": sid,
            "enabled": enabled,
            "affected_tools": svc.policy.count_for_service(sid),
            "trace_id": trace,
        }
    )


async def api_catalog_sync(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    body = await read_json(request)
    only = body.get("services") or None
    trace = new_trace_id()
    result = await svc.discovery.sync_all(session.login_name, services=only)
    await svc.policy.reload()
    await svc.auditor.record(
        trace_id=trace,
        event_type=AUDIT_SYNC,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
    )
    payload = result.to_dict()
    payload["trace_id"] = trace
    return envelope(payload)


async def api_catalog(request: Request):
    _, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    page, page_size = clamp_pagination(request)
    where, params = [], []
    service = request.query_params.get("service")
    if service in SERVICE_IDS:
        where.append("t.upstream_id=?")
        params.append(service)
    q = request.query_params.get("q")
    if q:
        where.append("(t.original_name LIKE ? OR t.public_name LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    risk = request.query_params.get("risk")
    if risk:
        where.append("t.risk_level=?")
        params.append(risk)
    state = request.query_params.get("state")
    if state == "approved":
        where.append("p.enabled=1")
    elif state == "pending":
        where.append("(p.enabled=0 OR p.approved_schema_sha256 IS NULL)")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total_row = await svc.db.fetch_one(
        f"SELECT COUNT(*) c FROM discovered_tools t LEFT JOIN tool_policy p "
        f"ON p.tool_id=t.tool_id{clause}",
        tuple(params),
    )
    total = int(total_row["c"])
    rows = await svc.db.fetch_all(
        f"SELECT t.*, p.enabled AS approved, p.approved_schema_sha256, p.reason, "
        f"CASE WHEN p.approved_schema_sha256=t.input_schema_sha256 THEN 1 ELSE 0 END "
        f"AS schema_current, "
        f"CASE WHEN p.enabled=0 AND p.reason LIKE '%schema 变更%' THEN 1 ELSE 0 END AS frozen "
        f"FROM discovered_tools t LEFT JOIN tool_policy p "
        f"ON p.tool_id=t.tool_id{clause} ORDER BY t.upstream_id,t.original_name "
        f"LIMIT ? OFFSET ?",
        tuple(params) + (page_size, (page - 1) * page_size),
    )
    return envelope(
        {"items": [dict(r) for r in rows], "page": page, "page_size": page_size, "total": total}
    )


async def api_policy_tool(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    tool_id = request.path_params["tool_id"]
    body = await read_json(request)
    enabled = bool(body.get("enabled"))
    reason = (body.get("reason") or "").strip()
    if enabled and not reason:
        return error_response("INPUT_INVALID", "审批必须填写理由", 400, new_trace_id())
    trace = new_trace_id()
    try:
        result = await svc.policy.set_tool_policy(
            tool_id,
            enabled=enabled,
            reason=reason or "停用",
            approved_by=session.login_name,
        )
    except KeyError:
        return error_response("NOT_FOUND", "工具不存在", 404, trace)
    except ValueError as ve:
        return error_response("POLICY_INVALID", str(ve), 400, trace)
    await svc.auditor.record(
        trace_id=trace,
        event_type=AUDIT_POLICY,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
        tool_id=tool_id,
        policy_revision_no=result["revision_no"],
    )
    result["trace_id"] = trace
    return envelope(result)


async def api_policy_versions(request: Request):
    _, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    page, page_size = clamp_pagination(request)
    items, total = await svc.policy.list_revisions(page, page_size)
    return envelope({"items": items, "page": page, "page_size": page_size, "total": total})


async def api_policy_rollback(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    body = await read_json(request)
    try:
        rev = int(body.get("revision_no"))
    except (TypeError, ValueError):
        return error_response("INPUT_INVALID", "版本号无效", 400, new_trace_id())
    trace = new_trace_id()
    try:
        new_rev = await svc.policy.rollback_to_revision(rev, by=session.login_name)
    except KeyError:
        return error_response("NOT_FOUND", "版本不存在", 404, trace)
    await svc.auditor.record(
        trace_id=trace,
        event_type=AUDIT_POLICY,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
        policy_revision_no=new_rev,
    )
    return envelope({"rolled_back_to": rev, "new_revision_no": new_rev, "trace_id": trace})


async def api_credentials_rotate(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    body = await read_json(request)
    new_key = (body.get("new_api_key") or "").strip()
    confirm = (body.get("password") or "").strip()
    if not new_key or not confirm:
        return error_response("INPUT_INVALID", "新密钥与管理员密码必填", 400, new_trace_id())
    row = await svc.db.fetch_one(
        "SELECT password_hash FROM admin_accounts WHERE id=?", (session.admin_id,)
    )
    from ..security.admin_auth import verify_password

    if not verify_password(row["password_hash"], confirm):
        return error_response("AUTH_REQUIRED", "管理员密码复核失败", 403, new_trace_id())
    trace = new_trace_id()
    # Validate the new key with a live tools/list on each reachable upstream
    # BEFORE switching. Any failure keeps the old key in place.
    validation_failures: dict[str, str] = {}
    for sid in SERVICE_IDS:
        try:
            tools = await svc.upstreams.discover(sid, new_key)
            if not isinstance(tools, list):
                raise RuntimeError("unexpected tools/list shape")
        except Exception as exc:
            validation_failures[sid] = f"{type(exc).__name__}: {str(exc)[:120]}"
    if validation_failures:
        await svc.auditor.record(
            trace_id=trace,
            event_type=AUDIT_KEY_ROTATE,
            outcome=OUTCOME_ERROR,
            actor_hash=session.admin_id,
        )
        return envelope(
            ok=False,
            data={
                "validated": False,
                "failures": validation_failures,
                "kept_old_key": True,
                "trace_id": trace,
            },
            status_code=400,
            error={"code": "KEY_INVALID", "message": "新 Key 验证失败，已保留旧 Key"},
        )
    svc.secrets.rotate(new_key, validated=True)
    await svc.upstreams.rebuild_all(new_key)
    await svc.auditor.record(
        trace_id=trace, event_type=AUDIT_KEY_ROTATE, outcome=OUTCOME_OK, actor_hash=session.admin_id
    )
    return envelope(
        {"validated": True, "fingerprint": svc.secrets.fingerprint(), "trace_id": trace}
    )


async def api_audit(request: Request):
    _, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    page, page_size = clamp_pagination(request)
    items, total = await svc.auditor.list_events(
        page=page,
        page_size=page_size,
        service=request.query_params.get("service"),
        outcome=request.query_params.get("outcome"),
        event_type=request.query_params.get("event_type"),
        trace_id=request.query_params.get("trace_id"),
        start=request.query_params.get("start"),
        end=request.query_params.get("end"),
        tool=request.query_params.get("tool"),
        subject=request.query_params.get("subject"),
    )
    return envelope({"items": items, "page": page, "page_size": page_size, "total": total})


async def api_audit_export(request: Request):
    """Redacted audit export (PRD F11): same filters as the audit page.

    Rows are redacted again at export time (defense in depth); the download is
    a JSON document, never an executable format. Capped to keep memory bounded.
    """
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    trace = new_trace_id()
    filters = {
        "service": request.query_params.get("service"),
        "outcome": request.query_params.get("outcome"),
        "event_type": request.query_params.get("event_type"),
        "trace_id": request.query_params.get("trace_id"),
        "start": request.query_params.get("start"),
        "end": request.query_params.get("end"),
        "tool": request.query_params.get("tool"),
        "subject": request.query_params.get("subject"),
    }
    items, total = await svc.auditor.list_events(page=1, page_size=10000, **filters)
    document = {
        "exported_at": datetime.now(UTC).isoformat(),
        "trace_id": trace,
        "filters": {k: v for k, v in filters.items() if v},
        "matched": total,
        "exported_rows": len(items),
        "truncated": total > len(items),
        "items": [redact(dict(row)) for row in items],
    }
    await svc.auditor.record(
        trace_id=trace,
        event_type=AUDIT_EXPORT,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
    )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return Response(
        json.dumps(document, ensure_ascii=False, indent=2, default=str),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="fuyao-audit-{stamp}.json"',
            "Cache-Control": "no-store",
        },
    )


async def api_backups_create(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    mgr = BackupManager(svc.db, svc.settings.backup_dir, svc.fernet_backup)
    result = await mgr.create_backup(created_by=session.login_name)
    await svc.auditor.record(
        trace_id=new_trace_id(),
        event_type=AUDIT_BACKUP,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
    )
    return envelope(result)


async def api_backups(request: Request):
    _, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    mgr = BackupManager(svc.db, svc.settings.backup_dir, svc.fernet_backup)
    return envelope({"items": await mgr.list_backups()})


async def api_backup_download(request: Request):
    """F14: download the sealed .enc snapshot (never the plaintext DB)."""
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    bid = request.path_params["bid"]
    row = await svc.db.fetch_one("SELECT * FROM backups WHERE id=?", (bid,))
    if row is None:
        return error_response("NOT_FOUND", "备份不存在", 404, new_trace_id())
    path = Path(svc.settings.backup_dir) / row["filename"]
    if not path.is_file():
        return error_response("NOT_FOUND", "备份文件缺失", 404, new_trace_id())
    await svc.auditor.record(
        trace_id=new_trace_id(),
        event_type=AUDIT_BACKUP,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
    )
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=row["filename"],
        headers={"Cache-Control": "no-store"},
    )


async def api_backup_delete(request: Request):
    """F14: remove a sealed snapshot (file + catalog row); live DB untouched."""
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    bid = request.path_params["bid"]
    row = await svc.db.fetch_one("SELECT * FROM backups WHERE id=?", (bid,))
    if row is None:
        return error_response("NOT_FOUND", "备份不存在", 404, new_trace_id())
    path = Path(svc.settings.backup_dir) / row["filename"]
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    await svc.db.execute("DELETE FROM backups WHERE id=?", (bid,))
    await svc.auditor.record(
        trace_id=new_trace_id(),
        event_type=AUDIT_BACKUP,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
    )
    return envelope({"deleted": bid})


async def api_subjects(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    if request.method == "GET":
        return envelope({"items": await svc.allowlist.list_subjects()})
    body = await read_json(request)
    sub = (body.get("google_sub") or "").strip()
    enabled = bool(body.get("enabled", True))
    if not sub:
        return error_response("INPUT_INVALID", "google_sub 必填", 400, new_trace_id())
    await svc.allowlist.set_enabled(sub, enabled)
    return envelope({"google_sub": sub, "enabled": enabled})


async def api_oauth_clients(request: Request):
    """Manually provisioned public OAuth clients (non-DCR fallback)."""
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    if request.method == "GET":
        return envelope({"items": await svc.manual_clients.list_clients()})
    body = await read_json(request)
    name = (body.get("client_name") or "").strip()
    redirect_uri = (body.get("redirect_uri") or "").strip()
    if not redirect_uri:
        return error_response("INPUT_INVALID", "redirect_uri 必填", 400, new_trace_id())
    trace = new_trace_id()
    try:
        item = await svc.manual_clients.provision(name, redirect_uri)
    except Exception as exc:
        await svc.auditor.record(
            trace_id=trace,
            event_type=AUDIT_CONFIG_CHANGE,
            outcome=OUTCOME_ERROR,
            actor_hash=session.admin_id,
            http_status=400,
        )
        return error_response("OAUTH_CLIENT_INVALID", str(exc), 400, trace)
    await svc.auditor.record(
        trace_id=trace,
        event_type=AUDIT_CONFIG_CHANGE,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
        http_status=201,
    )
    return envelope({"item": item})


async def api_oauth_client_revoke(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    body = await read_json(request)
    client_id = (body.get("client_id") or "").strip()
    if not client_id:
        return error_response("INPUT_INVALID", "client_id 必填", 400, new_trace_id())
    await svc.manual_clients.revoke(client_id)
    await svc.auditor.record(
        trace_id=new_trace_id(),
        event_type=AUDIT_CONFIG_CHANGE,
        outcome=OUTCOME_OK,
        actor_hash=session.admin_id,
        http_status=200,
    )
    return envelope({"client_id": client_id, "revoked": True})


async def api_settings(request: Request):
    session, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    if request.method == "GET":
        return envelope(
            {
                "probe_interval_seconds": svc.settings.probe_interval_seconds,
                "upstream_max_concurrency": svc.settings.upstream_max_concurrency,
                "upstream_per_tool_concurrency": svc.settings.upstream_per_tool_concurrency,
                "audit_retention_days": svc.settings.audit_retention_days,
                "public_base_url": svc.settings.public_base_url,
            }
        )
    body = await read_json(request)
    allowed = {
        "probe_interval_seconds",
        "upstream_max_concurrency",
        "upstream_per_tool_concurrency",
        "audit_retention_days",
    }
    async with svc.db.write_tx() as tx:
        for k, v in body.items():
            if k in allowed:
                await tx.execute(
                    "INSERT INTO app_settings(key,value_json,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,"
                    "updated_at=excluded.updated_at",
                    (k, json.dumps(v), __now()),
                )
    return envelope({"updated": sorted(k for k in body if k in allowed)})


async def api_diagnostics(request: Request):
    _, err = await _guard_api(request)
    if err:
        return err
    svc = services()
    checks = []
    state: dict[str, Any] = {}

    async def add(name: str, fn):
        try:
            detail = await fn()
            skipped = isinstance(detail, dict) and detail.get("skipped")
            checks.append(
                {"check": name, "result": "SKIP" if skipped else "PASS", "detail": detail}
            )
        except Exception as exc:
            checks.append(
                {
                    "check": name,
                    "result": "FAIL",
                    "detail": f"{type(exc).__name__}: {str(exc)[:160]}",
                }
            )

    await add("db_writable", lambda: svc.db.is_writable())
    await add("config_complete", lambda: _none_or_raise(svc.settings.missing_critical_config()))
    # Failures are localised stage-by-stage so Gemini add-on problems map to a
    # concrete cause: TLS cert -> metadata -> DCR -> authorize/PKCE callback.
    await add("tls_certificate", lambda: _check_tls(svc))
    await add(
        "oauth_metadata", lambda: _skip_if_no_oauth(svc, "/.well-known/oauth-authorization-server")
    )
    await add(
        "protected_resource",
        lambda: _skip_if_no_oauth(svc, "/.well-known/oauth-protected-resource/mcp"),
    )
    await add("dcr_registration", lambda: _check_dcr(svc, state))
    await add("authorize_pkce_callback", lambda: _check_authorize_pkce(svc, state))
    await add("mcp_401_gate", lambda: _skip_mcp_gate_if_no_oauth(svc))
    return envelope({"checks": checks, "trace_id": new_trace_id()})


# ---------------------------------------------------------------------------
# Setup wizard API
# ---------------------------------------------------------------------------
async def api_setup_probe(request: Request):
    """Unauthenticated tools/list check, available ONLY before first install."""
    svc = services()
    if await svc.admin_auth.has_admin():
        return error_response("SETUP_DONE", "已完成初始化", 400, new_trace_id())
    sid = request.path_params["service"]
    if sid not in SERVICE_IDS:
        return error_response("INPUT_INVALID", "未知服务", 400, new_trace_id())
    monitor = HealthMonitor(svc)
    result = await monitor.probe_service(sid)
    if result["status"] != "UP":
        # MCP transport flattens non-JSON error bodies to -32603, so tools/list
        # cannot distinguish 404 (wrong endpoint) from 401 (bad key). One raw
        # POST reads the real HTTP status and gives the operator a PRD-6.2 hint.
        with contextlib.suppress(Exception):
            result.update(
                await raw_http_probe(svc.settings.upstream_url(sid), svc.secrets.get() or "")
            )
    code = 200 if result["status"] == "UP" else 502
    return envelope(result, ok=result["status"] == "UP", status_code=code)


async def api_setup(request: Request):
    svc = services()
    if await svc.admin_auth.has_admin():
        return error_response("SETUP_DONE", "已完成初始化", 400, new_trace_id())
    body = await read_json(request)
    admin_name = (body.get("admin_name") or "admin").strip()
    admin_password = body.get("admin_password") or ""
    if len(admin_password) < 10:
        return error_response("INPUT_INVALID", "管理员口令至少 10 位", 400, new_trace_id())

    # PRD-F01 publish gate: nothing is exposed while critical config is missing
    # or any upstream rejects the current key (wrong key -> 401 -> DOWN).
    trace = new_trace_id()
    missing = svc.settings.missing_critical_config()
    if missing:
        return envelope(
            ok=False,
            status_code=400,
            data={"published": False, "missing_config": missing},
            error={
                "code": "CONFIG_INCOMPLETE",
                "message": "关键配置缺失，禁止发布：" + ",".join(missing),
            },
        )

    results = await HealthMonitor(svc).probe_all()
    down = {
        r["service_id"]: (r.get("error") or r.get("status") or "DOWN")
        for r in results
        if r.get("status") != "UP"
    }
    if down:
        await svc.auditor.record(
            trace_id=trace, event_type=AUDIT_SETUP, outcome=OUTCOME_ERROR, actor_hash=admin_name
        )
        return envelope(
            ok=False,
            status_code=400,
            data={
                "published": False,
                "upstream_failures": down,
                "kept_unpublished": True,
                "trace_id": trace,
            },
            error={
                "code": "UPSTREAM_UNREACHABLE",
                "message": "存在不可用上游（疑似 Key 错误），已阻止发布",
            },
        )

    await svc.admin_auth.create_admin(admin_name, admin_password)
    await svc.db.execute(
        "INSERT INTO app_settings(key,value_json,updated_at) VALUES('setup_complete','true',?) "
        "ON CONFLICT(key) DO UPDATE SET value_json='true',updated_at=excluded.updated_at",
        (__now(),),
    )
    await publish_ready(svc)
    await svc.auditor.record(
        trace_id=trace,
        event_type=AUDIT_SETUP,
        outcome=OUTCOME_OK,
        actor_hash=admin_name,
    )
    return envelope({"setup_complete": True, "published": True, "trace_id": trace})


# ---------------------------------------------------------------------------
async def _none_or_raise(missing: list[str]):
    if missing:
        raise RuntimeError("missing: " + ",".join(missing))
    return {"missing": []}


async def _check_url(svc, path: str):
    import httpx2

    url = svc.settings.public_base_url + path
    async with httpx2.AsyncClient(verify=False, timeout=5) as client:
        r = await client.get(url)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return {"status": 200}


async def _check_mcp_401(svc):
    import httpx2

    url = svc.settings.public_base_url + "/mcp"
    async with httpx2.AsyncClient(verify=False, timeout=5) as client:
        r = await client.get(url)
    if r.status_code != 401 or "www-authenticate" not in {k.lower() for k in r.headers}:
        raise RuntimeError(f"expected 401 challenge, got {r.status_code}")
    return {"status": 401, "challenge_present": True}


def _oauth_enabled(svc) -> bool:
    return bool(
        svc.settings.google_client_id and svc.settings.public_base_url.startswith("https://")
    )


_NO_OAUTH = {"skipped": "未配置 Google OAuth 或非 HTTPS（开发模式）"}


async def _skip_if_no_oauth(svc, path: str):
    return _NO_OAUTH if not _oauth_enabled(svc) else await _check_url(svc, path)


async def _skip_mcp_gate_if_no_oauth(svc):
    return _NO_OAUTH if not _oauth_enabled(svc) else await _check_mcp_401(svc)


async def _check_tls(svc):
    """Reach the public URL with full certificate verification (no verify=False)."""
    import httpx2

    base = svc.settings.public_base_url
    if not base.startswith("https://"):
        return {"skipped": "PUBLIC_BASE_URL 非 HTTPS（开发模式）"}
    # Default SSL context: chain, hostname and expiry are validated. A bad or
    # self-signed certificate raises SSLError, surfaced as FAIL by the checker.
    async with httpx2.AsyncClient(timeout=5) as client:
        r = await client.get(base + "/health/live")
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return {"verified_certificate": True, "status": 200}


_DIAG_REDIRECT_URI = "http://127.0.0.1:6000/callback"
_DIAG_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


async def _diag_register(svc, client) -> str:
    r = await client.post(
        svc.settings.public_base_url + "/register",
        json={"client_name": "fuyao-diagnostics", "redirect_uris": [_DIAG_REDIRECT_URI]},
    )
    if r.status_code != 201:
        raise RuntimeError(f"DCR HTTP {r.status_code}: {r.text[:120]}")
    reg = r.json()
    if not reg.get("client_id"):
        raise RuntimeError("DCR 响应缺少 client_id")
    if reg.get("token_endpoint_auth_method") != "none":
        raise RuntimeError("DCR 未返回 token_endpoint_auth_method=none")
    return reg["client_id"]


async def _check_dcr(svc, state: dict[str, Any]):
    import httpx2

    if not _oauth_enabled(svc):
        return {"skipped": "未配置 Google OAuth 或非 HTTPS"}
    async with httpx2.AsyncClient(verify=False, timeout=5, follow_redirects=False) as client:
        client_id = await _diag_register(svc, client)
    state["diag_client_id"] = client_id
    return {"registered": True, "auth_method": "none", "client_id": client_id[:10] + "…"}


async def _check_authorize_pkce(svc, state: dict[str, Any]):
    """Valid S256 opens /consent; missing challenge is bounced with invalid_request."""
    import httpx2

    if not _oauth_enabled(svc):
        return {"skipped": "未配置 Google OAuth 或非 HTTPS"}
    base = svc.settings.public_base_url
    async with httpx2.AsyncClient(verify=False, timeout=5, follow_redirects=False) as client:
        client_id = state.get("diag_client_id") or await _diag_register(svc, client)
        common = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": _DIAG_REDIRECT_URI,
            "state": "fuyao-diag",
            "scope": "openid https://www.googleapis.com/auth/userinfo.email",
            "resource": base + "/mcp",
        }
        ok = await client.get(
            base + "/authorize",
            params={**common, "code_challenge": _DIAG_CHALLENGE, "code_challenge_method": "S256"},
        )
        if ok.status_code != 302 or "/consent?txn_id=" not in ok.headers.get("location", ""):
            raise RuntimeError(
                f"S256 授权未进入 /consent: HTTP {ok.status_code} "
                f"{ok.headers.get('location', '')[:100]}"
            )
        bad = await client.get(base + "/authorize", params=common)
        loc = bad.headers.get("location", "")
        if (
            bad.status_code != 302
            or "error=invalid_request" not in loc
            or "code_challenge" not in loc
        ):
            raise RuntimeError("缺少 PKCE 时未带 invalid_request/code_challenge 回跳")
    return {"s256_consent": True, "missing_challenge_rejected": True}


def __now() -> str:
    from ..observability.timeutil import utcnow_iso

    return utcnow_iso()


routes = [
    Route("/login", page_login, methods=["GET"]),
    Route("/login", api_login, methods=["POST"]),
    Route("/logout", page_logout, methods=["GET", "POST"]),
    Route("/setup", page_setup, methods=["GET"]),
    Route("/api/setup-probe/{service}", api_setup_probe, methods=["POST"]),
    Route("/api/setup", api_setup, methods=["POST"]),
    Route("/", page_dashboard, methods=["GET"]),
    Route("/upstreams", page_upstreams, methods=["GET"]),
    Route("/tools", page_tools, methods=["GET"]),
    Route("/diagnostics", page_diagnostics, methods=["GET"]),
    Route("/audit", page_audit, methods=["GET"]),
    Route("/settings", page_settings, methods=["GET"]),
    Route("/connect", page_connect, methods=["GET"]),
    Route("/api/status", api_status, methods=["GET"]),
    Route("/api/upstreams", api_upstreams, methods=["GET"]),
    Route("/api/upstreams/{service}/probe", api_probe, methods=["POST"]),
    Route("/api/upstreams/{service}/enabled", api_set_upstream_enabled, methods=["POST"]),
    Route("/api/catalog/sync", api_catalog_sync, methods=["POST"]),
    Route("/api/catalog", api_catalog, methods=["GET"]),
    Route("/api/policies/tools/{tool_id}", api_policy_tool, methods=["PUT", "POST"]),
    Route("/api/policies/versions", api_policy_versions, methods=["GET"]),
    Route("/api/policies/rollback", api_policy_rollback, methods=["POST"]),
    Route("/api/credentials/rotate", api_credentials_rotate, methods=["POST"]),
    Route("/api/audit", api_audit, methods=["GET"]),
    Route("/api/audit/export", api_audit_export, methods=["GET"]),
    Route("/api/backups", api_backups, methods=["GET"]),
    Route("/api/backups/create", api_backups_create, methods=["POST"]),
    Route("/api/backups/{bid}/download", api_backup_download, methods=["GET"]),
    Route("/api/backups/{bid}", api_backup_delete, methods=["DELETE"]),
    Route("/api/subjects", api_subjects, methods=["GET", "POST"]),
    Route("/api/oauth-clients", api_oauth_clients, methods=["GET", "POST"]),
    Route("/api/oauth-clients/revoke", api_oauth_client_revoke, methods=["POST"]),
    Route("/api/settings", api_settings, methods=["GET", "PUT", "POST"]),
    Route("/api/diagnostics", api_diagnostics, methods=["GET"]),
]
