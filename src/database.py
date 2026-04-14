"""SQLite database layer for approval tracking."""

from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from .models import (
    ApprovalRequest,
    ApprovalType,
    Assignment,
    AssignmentStatus,
    AuditEntry,
    RequestStatus,
)

DB_PATH = Path("approvals.db")

_CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS approval_requests (
    id TEXT PRIMARY KEY,
    approval_type TEXT NOT NULL,
    source_url TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'team_chat_pending',
    current_approver_index INTEGER NOT NULL DEFAULT 0,
    ping_count INTEGER NOT NULL DEFAULT 0,
    chat_message_id TEXT DEFAULT '',
    last_pinged_at TEXT,
    last_reminder_at TEXT,
    ado_project TEXT DEFAULT '',
    ado_repo_id TEXT DEFAULT '',
    ado_pr_id INTEGER DEFAULT 0,
    ado_build_id INTEGER DEFAULT 0,
    ado_release_id INTEGER DEFAULT 0,
    ado_release_env_id INTEGER DEFAULT 0,
    last_comment_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assignments (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    approver_alias TEXT NOT NULL,
    approver_name TEXT NOT NULL,
    approver_email TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    assigned_at TEXT NOT NULL,
    responded_at TEXT,
    response TEXT DEFAULT '',
    FOREIGN KEY (request_id) REFERENCES approval_requests(id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    action TEXT NOT NULL,
    details TEXT DEFAULT '',
    timestamp TEXT NOT NULL,
    FOREIGN KEY (request_id) REFERENCES approval_requests(id)
);

CREATE TABLE IF NOT EXISTS message_templates (
    key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    body TEXT NOT NULL,
    description TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_approval_requests_status ON approval_requests(status);
CREATE INDEX IF NOT EXISTS idx_approval_requests_updated_at ON approval_requests(updated_at);
CREATE INDEX IF NOT EXISTS idx_assignments_request_status ON assignments(request_id, status);
CREATE INDEX IF NOT EXISTS idx_audit_log_request_id ON audit_log(request_id);
"""

_DEFAULT_TEMPLATES = {
    "team_chat_initial": {
        "label": "Initial Team Chat Post",
        "body": (
            "Approval needed:\n\n"
            "Type: {request_type}\n"
            "Title: {request_title}\n"
            "Link: {request_url}\n\n"
            "Please review and approve. React to this message to confirm."
        ),
        "description": "First message posted to the approval chat. Variables: {request_type}, {request_title}, {request_url}",
    },
    "team_chat_ping": {
        "label": "Follow-up Ping",
        "body": (
            "Friendly reminder — still needs approval (ping {ping_count}/{max_pings}):\n\n"
            "Title: {request_title}\n"
            "Link: {request_url}"
        ),
        "description": "Follow-up pings in the approval chat. Variables: {request_title}, {request_url}, {ping_count}, {max_pings}",
    },
    "self_needs_round_robin": {
        "label": "Needs Round Robin (self)",
        "body": (
            "Approval still pending after {max_pings} pings in the team chat:\n\n"
            "Title: {request_title}\n"
            "Link: {request_url}\n\n"
            "Time to round-robin through ICs directly."
        ),
        "description": "Sent to yourself when pings are exhausted. Variables: {request_title}, {request_url}, {max_pings}",
    },
    "self_daily_reminder": {
        "label": "Daily Reminder (self)",
        "body": (
            "Daily reminder — still waiting on approval:\n\n"
            "Title: {request_title}\n"
            "Link: {request_url}\n\n"
            "Mark as done in the dashboard to stop these reminders."
        ),
        "description": "Daily reminder sent to yourself until you mark it done. Variables: {request_title}, {request_url}",
    },
    "approval_complete": {
        "label": "Approval Complete (self)",
        "body": (
            "Approved: {request_title}\n"
            "By: {approved_by}\n"
            "Link: {request_url}"
        ),
        "description": "Sent to yourself when a request is approved. Variables: {request_title}, {approved_by}, {request_url}",
    },
    "pr_new_comments": {
        "label": "New PR Comments (self)",
        "body": (
            "New comments on your PR:\n\n"
            "Title: {request_title}\n"
            "Link: {request_url}\n"
            "{new_count} new comment(s)"
        ),
        "description": "Sent to yourself when new comments appear on a tracked PR. Variables: {request_title}, {request_url}, {new_count}",
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    return datetime.fromisoformat(s)


_URL_RE = re.compile(r'(?<!["\'>=/])(https?://[^\s<>\"\']+)')


def _linkify_urls(text: str) -> str:
    """Convert bare URLs into clickable <a> tags."""
    return _URL_RE.sub(r'<a href="\1">\1</a>', text)


class Database:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = str(db_path or DB_PATH)
        self._conn: Optional[sqlite3.Connection] = None

    def connect(self) -> None:
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_CREATE_TABLES)
        self._conn.commit()
        self._migrate_statuses()
        self._seed_templates()

    def _migrate_statuses(self) -> None:
        """Migrate old status values and add missing columns."""
        # Add new columns if they don't exist
        for col, default in [
            ("ping_count", "0"),
            ("chat_message_id", "''"),
            ("last_pinged_at", "NULL"),
            ("last_reminder_at", "NULL"),
            ("last_comment_count", "0"),
        ]:
            try:
                if col in ("ping_count", "last_comment_count"):
                    col_type = f"INTEGER NOT NULL DEFAULT {default}"
                else:
                    col_type = f"TEXT DEFAULT {default}"
                self.conn.execute(f"ALTER TABLE approval_requests ADD COLUMN {col} {col_type}")
            except Exception:
                pass  # Column already exists

        # Migrate old status values
        migrations = {
            "active": "team_chat_pending",
            "exhausted": "needs_round_robin",
        }
        for old, new in migrations.items():
            self.conn.execute(
                "UPDATE approval_requests SET status = ? WHERE status = ?", (new, old)
            )
        self.conn.commit()

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.connect()
        return self._conn  # type: ignore[return-value]

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ── Approval Requests ──────────────────────────────────────────────

    def create_request(self, req: ApprovalRequest) -> ApprovalRequest:
        now = _now_iso()
        if not req.id:
            req.id = str(uuid.uuid4())
        req.created_at = datetime.now(timezone.utc)
        req.updated_at = req.created_at
        self.conn.execute(
            """INSERT INTO approval_requests
               (id, approval_type, source_url, title, status,
                current_approver_index, ping_count, chat_message_id,
                last_pinged_at, last_reminder_at,
                ado_project, ado_repo_id,
                ado_pr_id, ado_build_id, ado_release_id, ado_release_env_id,
                created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                req.id, req.approval_type.value, req.source_url, req.title,
                req.status.value, req.current_approver_index,
                req.ping_count, req.chat_message_id, None, None,
                req.ado_project, req.ado_repo_id, req.ado_pr_id,
                req.ado_build_id, req.ado_release_id, req.ado_release_env_id,
                now, now,
            ),
        )
        self.conn.commit()
        self._log_audit(req.id, "created", f"Request created: {req.title}")
        return req

    def get_request(self, request_id: str) -> Optional[ApprovalRequest]:
        row = self.conn.execute(
            "SELECT * FROM approval_requests WHERE id = ?", (request_id,)
        ).fetchone()
        return self._row_to_request(row) if row else None

    def list_requests(self, status: Optional[RequestStatus] = None) -> List[ApprovalRequest]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM approval_requests WHERE status = ? ORDER BY created_at DESC",
                (status.value,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM approval_requests ORDER BY created_at DESC"
            ).fetchall()
        return [self._row_to_request(r) for r in rows]

    def list_active_requests(self) -> List[ApprovalRequest]:
        """Return requests that are pending action (team_chat_pending or pinging)."""
        rows = self.conn.execute(
            "SELECT * FROM approval_requests WHERE status IN ('team_chat_pending', 'pinging') ORDER BY created_at DESC"
        ).fetchall()
        return [self._row_to_request(r) for r in rows]

    def list_needs_reminder(self) -> List[ApprovalRequest]:
        """Return requests in needs_round_robin that need a daily reminder."""
        return self.list_requests(RequestStatus.NEEDS_ROUND_ROBIN)

    def update_request_status(self, request_id: str, status: RequestStatus) -> None:
        self.conn.execute(
            "UPDATE approval_requests SET status = ?, updated_at = ? WHERE id = ?",
            (status.value, _now_iso(), request_id),
        )
        self.conn.commit()
        self._log_audit(request_id, f"status_changed", f"Status → {status.value}")

    def increment_ping(self, request_id: str) -> int:
        """Increment ping count and update last_pinged_at. Returns new count."""
        now = _now_iso()
        self.conn.execute(
            "UPDATE approval_requests SET ping_count = ping_count + 1, last_pinged_at = ?, updated_at = ? WHERE id = ?",
            (now, now, request_id),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT ping_count FROM approval_requests WHERE id = ?", (request_id,)).fetchone()
        return row["ping_count"] if row else 0

    def update_last_reminder(self, request_id: str) -> None:
        now = _now_iso()
        self.conn.execute(
            "UPDATE approval_requests SET last_reminder_at = ?, updated_at = ? WHERE id = ?",
            (now, now, request_id),
        )
        self.conn.commit()

    def set_chat_message_id(self, request_id: str, message_id: str) -> None:
        self.conn.execute(
            "UPDATE approval_requests SET chat_message_id = ?, updated_at = ? WHERE id = ?",
            (message_id, _now_iso(), request_id),
        )
        self.conn.commit()

    def update_request_fields(self, request_id: str, fields: dict) -> bool:
        """Update allowed fields (title, source_url) on an approval request.

        Returns True if a row was updated, False if the request doesn't exist.
        """
        allowed = {"title", "source_url"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_request(request_id) is not None
        sets = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [_now_iso(), request_id]
        self.conn.execute(
            f"UPDATE approval_requests SET {sets}, updated_at = ? WHERE id = ?",
            vals,
        )
        self.conn.commit()
        return self.conn.execute(
            "SELECT 1 FROM approval_requests WHERE id = ?", (request_id,)
        ).fetchone() is not None

    def bulk_delete_by_status(self, statuses: list[str], older_than_days: int = 30) -> int:
        """Delete requests with given statuses older than N days. Returns count deleted."""
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat()
        placeholders = ",".join("?" for _ in statuses)
        params = statuses + [cutoff]
        # Delete related records first
        self.conn.execute(
            f"DELETE FROM assignments WHERE request_id IN "
            f"(SELECT id FROM approval_requests WHERE status IN ({placeholders}) AND updated_at < ?)",
            params,
        )
        self.conn.execute(
            f"DELETE FROM audit_log WHERE request_id IN "
            f"(SELECT id FROM approval_requests WHERE status IN ({placeholders}) AND updated_at < ?)",
            params,
        )
        cursor = self.conn.execute(
            f"DELETE FROM approval_requests WHERE status IN ({placeholders}) AND updated_at < ?",
            params,
        )
        self.conn.commit()
        return cursor.rowcount

    def update_comment_count(self, request_id: str, count: int) -> None:
        self.conn.execute(
            "UPDATE approval_requests SET last_comment_count = ?, updated_at = ? WHERE id = ?",
            (count, _now_iso(), request_id),
        )
        self.conn.commit()

    def update_approver_index(self, request_id: str, index: int) -> None:
        self.conn.execute(
            "UPDATE approval_requests SET current_approver_index = ?, updated_at = ? WHERE id = ?",
            (index, _now_iso(), request_id),
        )
        self.conn.commit()

    def _row_to_request(self, row: sqlite3.Row) -> ApprovalRequest:
        return ApprovalRequest(
            id=row["id"],
            approval_type=ApprovalType(row["approval_type"]),
            source_url=row["source_url"],
            title=row["title"],
            status=RequestStatus(row["status"]),
            current_approver_index=row["current_approver_index"],
            ping_count=row["ping_count"],
            chat_message_id=row["chat_message_id"] or "",
            last_pinged_at=_parse_dt(row["last_pinged_at"]),
            last_reminder_at=_parse_dt(row["last_reminder_at"]),
            ado_project=row["ado_project"],
            ado_repo_id=row["ado_repo_id"],
            ado_pr_id=row["ado_pr_id"],
            ado_build_id=row["ado_build_id"],
            ado_release_id=row["ado_release_id"],
            ado_release_env_id=row["ado_release_env_id"],
            last_comment_count=row["last_comment_count"] if "last_comment_count" in row.keys() else 0,
            created_at=_parse_dt(row["created_at"]),
            updated_at=_parse_dt(row["updated_at"]),
        )

    # ── Assignments ────────────────────────────────────────────────────

    def create_assignment(self, assignment: Assignment) -> Assignment:
        now = _now_iso()
        if not assignment.id:
            assignment.id = str(uuid.uuid4())
        assignment.assigned_at = datetime.now(timezone.utc)
        self.conn.execute(
            """INSERT INTO assignments
               (id, request_id, approver_alias, approver_name, approver_email,
                status, assigned_at, responded_at, response)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                assignment.id, assignment.request_id,
                assignment.approver_alias, assignment.approver_name,
                assignment.approver_email, assignment.status.value,
                now, None, "",
            ),
        )
        self.conn.commit()
        self._log_audit(
            assignment.request_id, "assigned",
            f"Assigned to {assignment.approver_name} ({assignment.approver_alias})",
        )
        return assignment

    def get_current_assignment(self, request_id: str) -> Optional[Assignment]:
        row = self.conn.execute(
            """SELECT * FROM assignments
               WHERE request_id = ? AND status = 'pending'
               ORDER BY assigned_at DESC LIMIT 1""",
            (request_id,),
        ).fetchone()
        return self._row_to_assignment(row) if row else None

    def list_assignments(self, request_id: str) -> List[Assignment]:
        rows = self.conn.execute(
            "SELECT * FROM assignments WHERE request_id = ? ORDER BY assigned_at",
            (request_id,),
        ).fetchall()
        return [self._row_to_assignment(r) for r in rows]

    def mark_assignment_escalated(self, assignment_id: str) -> None:
        self.conn.execute(
            "UPDATE assignments SET status = ? WHERE id = ?",
            (AssignmentStatus.ESCALATED.value, assignment_id),
        )
        self.conn.commit()

    def mark_assignment_approved(self, assignment_id: str) -> None:
        self.conn.execute(
            "UPDATE assignments SET status = ?, responded_at = ?, response = 'approved' WHERE id = ?",
            (AssignmentStatus.APPROVED.value, _now_iso(), assignment_id),
        )
        self.conn.commit()

    def _row_to_assignment(self, row: sqlite3.Row) -> Assignment:
        return Assignment(
            id=row["id"],
            request_id=row["request_id"],
            approver_alias=row["approver_alias"],
            approver_name=row["approver_name"],
            approver_email=row["approver_email"],
            status=AssignmentStatus(row["status"]),
            assigned_at=_parse_dt(row["assigned_at"]),
            responded_at=_parse_dt(row["responded_at"]),
            response=row["response"],
        )

    # ── Audit Log ──────────────────────────────────────────────────────

    def _log_audit(self, request_id: str, action: str, details: str = "") -> None:
        self.conn.execute(
            "INSERT INTO audit_log (id, request_id, action, details, timestamp) VALUES (?,?,?,?,?)",
            (str(uuid.uuid4()), request_id, action, details, _now_iso()),
        )
        self.conn.commit()

    def get_audit_log(self, request_id: str) -> List[AuditEntry]:
        rows = self.conn.execute(
            "SELECT * FROM audit_log WHERE request_id = ? ORDER BY timestamp",
            (request_id,),
        ).fetchall()
        return [
            AuditEntry(
                id=r["id"],
                request_id=r["request_id"],
                action=r["action"],
                details=r["details"],
                timestamp=_parse_dt(r["timestamp"]),
            )
            for r in rows
        ]

    # ── Message Templates ─────────────────────────────────────────────

    def _seed_templates(self) -> None:
        """Insert default templates if they don't exist yet."""
        now = _now_iso()
        for key, tmpl in _DEFAULT_TEMPLATES.items():
            existing = self.conn.execute(
                "SELECT key FROM message_templates WHERE key = ?", (key,)
            ).fetchone()
            if not existing:
                self.conn.execute(
                    "INSERT INTO message_templates (key, label, body, description, updated_at) VALUES (?,?,?,?,?)",
                    (key, tmpl["label"], tmpl["body"], tmpl["description"], now),
                )
        self.conn.commit()

    def get_template(self, key: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM message_templates WHERE key = ?", (key,)
        ).fetchone()
        if not row:
            return None
        return {
            "key": row["key"],
            "label": row["label"],
            "body": row["body"],
            "description": row["description"],
            "updated_at": row["updated_at"],
        }

    def list_templates(self) -> List[dict]:
        rows = self.conn.execute(
            "SELECT * FROM message_templates ORDER BY key"
        ).fetchall()
        return [
            {
                "key": r["key"],
                "label": r["label"],
                "body": r["body"],
                "description": r["description"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def update_template(self, key: str, body: str) -> Optional[dict]:
        existing = self.get_template(key)
        if not existing:
            return None
        self.conn.execute(
            "UPDATE message_templates SET body = ?, updated_at = ? WHERE key = ?",
            (body, _now_iso(), key),
        )
        self.conn.commit()
        return self.get_template(key)

    def render_template(self, key: str, **kwargs: str) -> str:
        """Render a template with variable substitution and HTML linkification."""
        tmpl = self.get_template(key)
        if not tmpl:
            fallback = _DEFAULT_TEMPLATES.get(key, {})
            body = fallback.get("body", "")
        else:
            body = tmpl["body"]
        for var, val in kwargs.items():
            body = body.replace(f"{{{var}}}", val)
        body = _linkify_urls(body)
        return body
