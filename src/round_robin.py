"""Round-robin engine — rotates approval requests through the approver list."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, List, Optional, Tuple

from .config import Approver
from .database import Database
from .models import (
    ApprovalRequest,
    Assignment,
    AssignmentStatus,
    RequestStatus,
)

if TYPE_CHECKING:
    from .presence import PresenceChecker

logger = logging.getLogger(__name__)


class RoundRobinEngine:
    """
    Core round-robin logic:
    - Assigns the next approver from the list to a request
    - Skips OOF/Offline approvers (via presence checker)
    - Escalates to the next IC if timeout exceeded
    - Tracks position in the approver rotation
    """

    def __init__(
        self,
        db: Database,
        approvers: List[Approver],
        timeout_minutes: int = 60,
        presence: Optional["PresenceChecker"] = None,
    ):
        self.db = db
        self.approvers = approvers
        self.timeout_minutes = timeout_minutes
        self.presence = presence

    def get_available_approvers(self) -> List[Approver]:
        """Return approvers filtered by presence (Online/Away only)."""
        if self.presence:
            return self.presence.get_available_approvers()
        return list(self.approvers)

    def assign_next_approver(self, request: ApprovalRequest) -> Optional[Assignment]:
        """Assign the next available approver in the rotation to this request."""
        if not self.approvers:
            logger.warning("No approvers configured!")
            return None

        available = self.get_available_approvers()
        available_emails = {a.email for a in available}

        # Walk from current index forward, skipping unavailable ICs
        idx = request.current_approver_index
        while idx < len(self.approvers):
            approver = self.approvers[idx]
            if not self.presence or approver.email in available_emails:
                # This approver is available — assign
                assignment = Assignment(
                    id="",
                    request_id=request.id,
                    approver_alias=approver.alias,
                    approver_name=approver.name,
                    approver_email=approver.email,
                )
                assignment = self.db.create_assignment(assignment)
                self.db.update_approver_index(request.id, idx)

                logger.info(
                    f"Assigned request '{request.title}' to {approver.name} "
                    f"({approver.alias}) — position {idx}/{len(self.approvers)}"
                )
                return assignment
            else:
                logger.info(
                    f"Skipping {approver.name} ({approver.alias}) — "
                    f"not available (OOF/Offline)"
                )
                idx += 1

        # All approvers exhausted (all skipped or end of list)
        logger.info(f"All approvers exhausted for request {request.id}")
        self.db.update_request_status(request.id, RequestStatus.NEEDS_ROUND_ROBIN)
        self.db.update_approver_index(request.id, idx)
        return None

    def check_escalation(self, request: ApprovalRequest) -> Optional[Tuple[Assignment, Approver]]:
        """
        Check if the current assignment has timed out and needs escalation.

        Returns (old_assignment, new_approver) if escalation occurred, else None.
        """
        if request.status != RequestStatus.TEAM_CHAT_PENDING:
            return None

        current = self.db.get_current_assignment(request.id)
        if not current:
            return None

        if current.assigned_at is None:
            return None

        elapsed = datetime.now(timezone.utc) - current.assigned_at
        timeout = timedelta(minutes=self.timeout_minutes)

        if elapsed < timeout:
            return None

        # Time's up — escalate
        logger.info(
            f"Timeout for {current.approver_name} on '{request.title}' "
            f"({elapsed.total_seconds() / 60:.0f}min > {self.timeout_minutes}min)"
        )

        self.db.mark_assignment_escalated(current.id)
        prev_approver = self.approvers[request.current_approver_index]

        next_idx = request.current_approver_index + 1
        if next_idx >= len(self.approvers):
            logger.info(f"All approvers exhausted for request {request.id}")
            self.db.update_request_status(request.id, RequestStatus.NEEDS_ROUND_ROBIN)
            self.db.update_approver_index(request.id, next_idx)
            return None

        self.db.update_approver_index(request.id, next_idx)
        request.current_approver_index = next_idx

        new_assignment = self.assign_next_approver(request)
        if not new_assignment:
            return None

        # Find the actual approver from the assignment (may have skipped some)
        new_approver = next(
            (a for a in self.approvers if a.alias == new_assignment.approver_alias),
            self.approvers[next_idx],
        )
        return (current, new_approver)

    def requeue_request(self, request_id: str) -> Optional[Assignment]:
        """Put a stopped/exhausted request back into rotation from the beginning."""
        request = self.db.get_request(request_id)
        if not request:
            return None

        self.db.update_approver_index(request_id, 0)
        self.db.update_request_status(request_id, RequestStatus.TEAM_CHAT_PENDING)
        request.current_approver_index = 0
        request.status = RequestStatus.TEAM_CHAT_PENDING

        return self.assign_next_approver(request)

    def get_time_remaining(self, request: ApprovalRequest) -> Optional[timedelta]:
        """Get time remaining before current assignment escalates."""
        if request.status != RequestStatus.TEAM_CHAT_PENDING:
            return None

        current = self.db.get_current_assignment(request.id)
        if not current or not current.assigned_at:
            return None

        deadline = current.assigned_at + timedelta(minutes=self.timeout_minutes)
        remaining = deadline - datetime.now(timezone.utc)
        return max(remaining, timedelta(0))
