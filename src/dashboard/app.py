"""FastAPI dashboard — web UI and API for managing approval requests."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

if TYPE_CHECKING:
    from ..database import Database

from ..metrics import Metrics, _log_ring_handler, metrics

# Paths
_HERE = Path(__file__).parent
_TEMPLATES = _HERE / "templates"
_STATIC = _HERE / "static"

from jinja2 import Environment, FileSystemLoader

app = FastAPI(title="Nudge")
app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")

# Build Jinja2 env with cache disabled to avoid unhashable-dict bug in LRUCache
_jinja_env = Environment(loader=FileSystemLoader(str(_TEMPLATES)), auto_reload=True)
templates = Jinja2Templates(env=_jinja_env)

# These are set by main.py at startup
_db: Optional["Database"] = None
_config: Optional[object] = None
_teams: Optional[object] = None


def init_dashboard(
    db: "Database",
    config: Optional[object] = None,
    teams: Optional[object] = None,
) -> None:
    global _db, _config, _teams
    _db = db
    _config = config
    _teams = teams


def _format_timedelta(td: Optional[timedelta]) -> str:
    if td is None:
        return "—"
    total_seconds = int(td.total_seconds())
    if total_seconds <= 0:
        return "Escalating…"
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes}m {seconds}s"


# ── Dashboard UI ──────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    if not _db:
        raise HTTPException(500, "Dashboard not initialized")

    from datetime import datetime, timedelta, timezone
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)

    all_requests = _db.list_requests()
    rows = []
    hidden_count = 0
    for req in all_requests:
        # Auto-hide approved/stopped items older than 24h
        is_terminal = req.status.value in ("approved", "stopped")
        is_old = req.updated_at and req.updated_at < cutoff if req.updated_at else False
        if is_terminal and is_old:
            hidden_count += 1
            continue
        rows.append({
            "id": req.id,
            "title": req.title,
            "type": req.approval_type.value,
            "source_url": req.source_url,
            "status": req.status.value,
            "ping_count": req.ping_count,
            "max_pings": _config.teams.max_pings if _config else 4,
            "created_at": (
                req.created_at.strftime("%Y-%m-%d %H:%M UTC")
                if req.created_at else "—"
            ),
        })

    return templates.TemplateResponse(request, "index.html", context={
        "approvals": rows,
        "total": len(rows),
        "hidden_count": hidden_count,
        "active": sum(1 for r in rows if r["status"] in ("team_chat_pending", "pinging", "needs_round_robin")),
        "approved": sum(1 for r in rows if r["status"] == "approved"),
        "mode": _config.mode if _config else "test",
        "approval_chat_id": _config.teams.approval_chat_id if _config else "",
        "test_approvers": [{"alias": a.alias, "name": a.name, "email": a.email} for a in (_config.test_approvers if _config else [])],
        "prod_approvers": [{"alias": a.alias, "name": a.name, "email": a.email} for a in (_config.prod_approvers if _config else [])],
    })


# ── REST API ──────────────────────────────────────────────────────────

@app.get("/api/approvals")
async def list_approvals():
    if not _db:
        raise HTTPException(500, "Not initialized")
    requests = _db.list_requests()
    return [
        {
            "id": r.id,
            "title": r.title,
            "type": r.approval_type.value,
            "status": r.status.value,
            "source_url": r.source_url,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in requests
    ]


@app.get("/api/approvals/{request_id}")
async def get_approval(request_id: str):
    if not _db:
        raise HTTPException(500, "Not initialized")

    req = _db.get_request(request_id)
    if not req:
        raise HTTPException(404, "Request not found")

    assignments = _db.list_assignments(request_id)
    audit = _db.get_audit_log(request_id)

    return {
        "id": req.id,
        "title": req.title,
        "type": req.approval_type.value,
        "status": req.status.value,
        "source_url": req.source_url,
        "ping_count": req.ping_count,
        "assignments": [
            {
                "approver": a.approver_name,
                "alias": a.approver_alias,
                "status": a.status.value,
                "assigned_at": a.assigned_at.isoformat() if a.assigned_at else None,
                "responded_at": a.responded_at.isoformat() if a.responded_at else None,
            }
            for a in assignments
        ],
        "audit": [
            {
                "action": e.action,
                "details": e.details,
                "timestamp": e.timestamp.isoformat() if e.timestamp else None,
            }
            for e in audit
        ],
    }


@app.post("/api/approvals/{request_id}/pause")
async def pause_approval(request_id: str):
    if not _db:
        raise HTTPException(500, "Not initialized")
    from ..models import RequestStatus
    req = _db.get_request(request_id)
    if not req:
        raise HTTPException(404, "Request not found")
    _db.update_request_status(request_id, RequestStatus.PAUSED)
    return {"status": "paused", "id": request_id}


@app.post("/api/approvals/{request_id}/resume")
async def resume_approval(request_id: str):
    if not _db:
        raise HTTPException(500, "Not initialized")
    from ..models import RequestStatus
    req = _db.get_request(request_id)
    if not req:
        raise HTTPException(404, "Request not found")
    _db.update_request_status(request_id, RequestStatus.TEAM_CHAT_PENDING)
    return {"status": "team_chat_pending", "id": request_id}


@app.post("/api/approvals/{request_id}/stop")
async def stop_approval(request_id: str):
    if not _db:
        raise HTTPException(500, "Not initialized")
    from ..models import RequestStatus
    req = _db.get_request(request_id)
    if not req:
        raise HTTPException(404, "Request not found")
    _db.update_request_status(request_id, RequestStatus.STOPPED)
    return {"status": "stopped", "id": request_id}


@app.post("/api/approvals/{request_id}/done")
async def mark_done(request_id: str):
    """Mark as approved/done — stops all pings and reminders."""
    if not _db:
        raise HTTPException(500, "Not initialized")
    from ..models import RequestStatus
    req = _db.get_request(request_id)
    if not req:
        raise HTTPException(404, "Request not found")
    _db.update_request_status(request_id, RequestStatus.APPROVED)
    return {"status": "approved", "id": request_id}


@app.post("/api/approvals/{request_id}/requeue")
async def requeue_approval(request_id: str):
    """Reset ping count and put back into team chat flow."""
    if not _db:
        raise HTTPException(500, "Not initialized")
    from ..models import RequestStatus
    req = _db.get_request(request_id)
    if not req:
        raise HTTPException(404, "Request not found")
    _db.conn.execute(
        "UPDATE approval_requests SET ping_count = 0, last_pinged_at = NULL, status = ?, updated_at = ? WHERE id = ?",
        (RequestStatus.TEAM_CHAT_PENDING.value, __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(), request_id),
    )
    _db.conn.commit()
    return {"status": "team_chat_pending", "id": request_id}


@app.delete("/api/approvals/{request_id}")
async def delete_approval(request_id: str):
    """Permanently remove an approval request."""
    if not _db:
        raise HTTPException(500, "Not initialized")
    req = _db.get_request(request_id)
    if not req:
        raise HTTPException(404, "Request not found")
    _db.conn.execute("DELETE FROM assignments WHERE request_id = ?", (request_id,))
    _db.conn.execute("DELETE FROM audit_log WHERE request_id = ?", (request_id,))
    _db.conn.execute("DELETE FROM approval_requests WHERE id = ?", (request_id,))
    _db.conn.commit()
    return {"deleted": True, "id": request_id}


@app.post("/api/approvals/bulk/cleanup")
async def bulk_cleanup(request: Request):
    """Delete old approved/stopped requests to prevent database bloat."""
    if not _db:
        raise HTTPException(500, "Not initialized")

    body = await request.json()
    days = body.get("older_than_days", 30)

    if not isinstance(days, int) or days < 7:
        raise HTTPException(400, "older_than_days must be an integer >= 7")

    from ..models import RequestStatus
    deleted = _db.bulk_delete_by_status(
        [RequestStatus.APPROVED.value, RequestStatus.STOPPED.value],
        older_than_days=days,
    )
    return {"deleted": deleted, "older_than_days": days}


@app.patch("/api/approvals/{request_id}")
async def update_approval(request_id: str, request: Request):
    """Update editable fields (title, source_url) on an existing approval."""
    if not _db:
        raise HTTPException(500, "Not initialized")

    req = _db.get_request(request_id)
    if not req:
        raise HTTPException(404, "Request not found")

    body = await request.json()
    fields: dict = {}
    if "title" in body:
        fields["title"] = body["title"]
    if "source_url" in body:
        fields["source_url"] = body["source_url"]

    _db.update_request_fields(request_id, fields)
    updated = _db.get_request(request_id)
    return {
        "id": updated.id,
        "title": updated.title,
        "source_url": updated.source_url,
        "status": updated.status.value,
    }


@app.post("/api/approvals")
async def create_approval(request: Request, background_tasks: BackgroundTasks):
    """Add a new approval request to track."""
    if not _db:
        raise HTTPException(500, "Not initialized")

    from datetime import datetime as _dt
    from datetime import timezone as _tz

    from ..models import ApprovalRequest, ApprovalType, RequestStatus

    body = await request.json()
    raw_type = body.get("type", "PR")
    # Match case-insensitively against enum values
    type_map = {t.value.upper(): t for t in ApprovalType}
    approval_type = type_map.get(raw_type.upper(), ApprovalType.PR)
    req = ApprovalRequest(
        id="",
        approval_type=approval_type,
        source_url=body.get("url", ""),
        title=body.get("title", "Untitled"),
        ado_project=body.get("ado_project", ""),
        ado_repo_id=body.get("ado_repo_id", ""),
        ado_pr_id=body.get("ado_pr_id", 0),
        ado_build_id=body.get("ado_build_id", 0),
        ado_release_id=body.get("ado_release_id", 0),
        ado_release_env_id=body.get("ado_release_env_id", 0),
    )
    req = _db.create_request(req)

    # Post to the approval group chat (unless caller opts out)
    post_to_chat = body.get("post_to_chat", True)
    direct_to = body.get("direct_to", "")
    chat_id = _config.teams.approval_chat_id if _config else ""
    is_test_mode = _config.mode == "test" if _config else False

    # The initial chat message counts as the first ping
    if post_to_chat and chat_id:
        now_iso = _dt.now(_tz.utc).isoformat()
        _db.conn.execute(
            "UPDATE approval_requests SET ping_count = 1, last_pinged_at = ?, status = ?, updated_at = ? WHERE id = ?",
            (now_iso, RequestStatus.PINGING.value, now_iso, req.id),
        )
        _db.conn.commit()
        effective_status = RequestStatus.PINGING.value
    else:
        effective_status = RequestStatus.TEAM_CHAT_PENDING.value

    def _send_teams_messages():
        """Send Teams messages in the background so the API responds immediately."""
        if post_to_chat and chat_id and _teams:
            message = _db.render_template(
                "team_chat_initial",
                request_type=req.approval_type.value,
                request_title=req.title,
                request_url=req.source_url,
            )
            if is_test_mode:
                _teams.send_self_note(f"[TEST] Team chat post:\n{message}")
            else:
                result = _teams.send_dm(chat_id, message)
                if hasattr(result, "message_id") and result.message_id:
                    _db.set_chat_message_id(req.id, result.message_id)

        if direct_to and _teams:
            dm_message = _db.render_template(
                "team_chat_initial",
                request_type=req.approval_type.value,
                request_title=req.title,
                request_url=req.source_url,
            )
            if is_test_mode:
                _teams.send_self_note(f"[TEST] DM to {direct_to}:\n{dm_message}")
                _db._log_audit(req.id, "direct_dm_sent", f"[TEST] DM sent to self (simulating {direct_to})")
            else:
                _teams.send_dm(direct_to, dm_message)
                _db._log_audit(req.id, "direct_dm_sent", f"DM sent to {direct_to}")

    background_tasks.add_task(_send_teams_messages)

    return {
        "id": req.id,
        "status": effective_status,
        "posted_to": ("Approval Chat" if (post_to_chat and chat_id) else "Dashboard only"),
        "direct_to": direct_to,
    }


# ── Health Check ──────────────────────────────────────────────────────

@app.get("/health")
async def health_check():
    snap = metrics.snapshot()
    return {
        "status": "healthy",
        "uptime_seconds": round(snap.uptime_seconds, 1),
        "active_requests": len(_db.list_active_requests()) if _db else 0,
    }


# ── Auth / Login ──────────────────────────────────────────────────────

@app.get("/api/auth/status")
async def auth_status():
    """Check if authentication is available (PAT or az CLI)."""
    ado_pat = bool(os.environ.get("ADO_PAT", "").strip())

    # If ADO PAT is set, that's sufficient for core functionality
    if ado_pat:
        return {
            "az_logged_in": True,
            "user": "PAT",
            "graph_token_available": True,
            "ado_pat": True,
            "error": "",
        }

    from ..token_provider import check_az_login_status, get_graph_token_provider
    az = check_az_login_status()
    graph = get_graph_token_provider()
    return {
        "az_logged_in": az.get("logged_in", False),
        "user": az.get("user", ""),
        "graph_token_available": graph.is_authenticated,
        "ado_pat": False,
        "error": az.get("error", ""),
    }


@app.post("/api/auth/login")
async def start_login():
    """Start az login device code flow."""
    from ..token_provider import start_device_code_login
    return start_device_code_login()


@app.post("/api/auth/check")
async def check_login_complete():
    """Check if the device code login completed. Call after user authenticates."""
    from ..token_provider import check_az_login_status, get_graph_token_provider
    az = check_az_login_status()
    if az.get("logged_in"):
        # Clear any cached tokens so they re-acquire with the new login
        provider = get_graph_token_provider()
        provider._cached = None
        token = provider.get_token()
        return {
            "logged_in": True,
            "user": az.get("user", ""),
            "graph_token_available": bool(token),
        }
    return {"logged_in": False, "error": az.get("error", "Still waiting...")}


# ── Prometheus Metrics ────────────────────────────────────────────────

@app.get("/metrics", response_class=PlainTextResponse)
async def prometheus_metrics():
    """Prometheus-compatible metrics endpoint."""
    return metrics.prometheus_format()


@app.get("/api/metrics")
async def metrics_json():
    """JSON metrics for the dashboard."""
    snap = metrics.snapshot()
    return {
        "requests_created": snap.requests_created,
        "requests_approved": snap.requests_approved,
        "requests_exhausted": snap.requests_exhausted,
        "requests_stopped": snap.requests_stopped,
        "escalations_total": snap.escalations_total,
        "assignments_total": snap.assignments_total,
        "teams_messages_sent": snap.teams_messages_sent,
        "teams_messages_failed": snap.teams_messages_failed,
        "ado_polls_total": snap.ado_polls_total,
        "ado_poll_errors": snap.ado_poll_errors,
        "pings_sent": snap.pings_sent,
        "daily_reminders_sent": snap.daily_reminders_sent,
        "avg_approval_time_seconds": round(snap.avg_approval_time_seconds, 1),
        "uptime_seconds": round(snap.uptime_seconds, 1),
    }


# ── Log Viewer ────────────────────────────────────────────────────────

@app.get("/api/logs")
async def get_logs(limit: int = 100, level: str | None = None):
    """Return recent log entries for the dashboard log viewer."""
    return _log_ring_handler.get_entries(limit=limit, level=level)


# ── Message Templates ─────────────────────────────────────────────────

@app.get("/api/templates")
async def list_templates():
    if not _db:
        raise HTTPException(500, "Not initialized")
    return _db.list_templates()


@app.get("/api/templates/{key}")
async def get_template(key: str):
    if not _db:
        raise HTTPException(500, "Not initialized")
    tmpl = _db.get_template(key)
    if not tmpl:
        raise HTTPException(404, "Template not found")
    return tmpl


@app.put("/api/templates/{key}")
async def update_template(key: str, request: Request):
    if not _db:
        raise HTTPException(500, "Not initialized")
    body = await request.json()
    new_body = body.get("body", "")
    if not new_body.strip():
        raise HTTPException(400, "Template body cannot be empty")
    result = _db.update_template(key, new_body)
    if not result:
        raise HTTPException(404, "Template not found")
    return result


@app.post("/api/templates/{key}/preview")
async def preview_template(key: str, request: Request):
    """Preview a template with sample data."""
    if not _db:
        raise HTTPException(500, "Not initialized")
    body = await request.json()
    template_body = body.get("body", "")
    sample_vars = {
        "approver_name": "Jane Doe",
        "request_type": "PR",
        "request_title": "Fix authentication flow",
        "request_url": "https://dev.azure.com/org/project/_git/repo/pullrequest/42",
        "team_chat_url": "See Team Approvals chat",
        "approved_by": "Jane Doe",
    }
    rendered = template_body
    for var, val in sample_vars.items():
        rendered = rendered.replace(f"{{{var}}}", val)
    return {"preview": rendered}


# ── Approvers ─────────────────────────────────────────────────────────

@app.get("/api/approvers")
async def list_approvers():
    if not _config:
        return []
    return [
        {"alias": a.alias, "name": a.name, "email": a.email}
        for a in _config.approvers
    ]


# ── Mode Toggle ───────────────────────────────────────────────────────

@app.get("/api/mode")
async def get_mode():
    return {"mode": _config.mode if _config else "test"}


@app.post("/api/mode")
async def set_mode(request: Request):
    if not _config:
        raise HTTPException(500, "Not initialized")
    body = await request.json()
    new_mode = body.get("mode", "").lower()
    if new_mode not in ("test", "prod"):
        raise HTTPException(400, "Mode must be 'test' or 'prod'")
    _config.mode = new_mode
    return {"mode": new_mode, "approvers": len(_config.approvers)}


