"""Data models for approval requests and assignments."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


class ApprovalType(str, enum.Enum):
    PR = "PR"
    BUILD = "Build"
    RELEASE = "Release"
    JIT = "JIT"


class RequestStatus(str, enum.Enum):
    TEAM_CHAT_PENDING = "team_chat_pending"  # Posted to team chat, awaiting response
    PINGING = "pinging"     # Follow-up pings in team chat (up to max_pings)
    NEEDS_ROUND_ROBIN = "needs_round_robin"  # All pings exhausted, needs manual round-robin
    PAUSED = "paused"
    APPROVED = "approved"
    STOPPED = "stopped"


class AssignmentStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    ESCALATED = "escalated"  # timed out, moved to next IC
    SKIPPED = "skipped"


@dataclass
class ApprovalRequest:
    id: str
    approval_type: ApprovalType
    source_url: str
    title: str
    status: RequestStatus = RequestStatus.TEAM_CHAT_PENDING
    current_approver_index: int = 0
    ping_count: int = 0
    chat_message_id: str = ""
    last_pinged_at: Optional[datetime] = None
    last_reminder_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    # ADO-specific identifiers
    ado_project: str = ""
    ado_repo_id: str = ""
    ado_pr_id: int = 0
    ado_build_id: int = 0
    ado_release_id: int = 0
    ado_release_env_id: int = 0
    last_comment_count: int = 0


@dataclass
class Assignment:
    id: str
    request_id: str
    approver_alias: str
    approver_name: str
    approver_email: str
    status: AssignmentStatus = AssignmentStatus.PENDING
    assigned_at: Optional[datetime] = None
    responded_at: Optional[datetime] = None
    response: str = ""


@dataclass
class AuditEntry:
    id: str
    request_id: str
    action: str  # e.g. "assigned", "escalated", "approved", "paused", "resumed", "stopped"
    details: str = ""
    timestamp: Optional[datetime] = None
