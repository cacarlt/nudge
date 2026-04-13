"""Approval monitor — polls ADO/JIT APIs and detects when approvals happen."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Optional

from .ado_client import AdoClient
from .config import AppConfig
from .database import Database
from .jit_client import BaseJitClient
from .models import ApprovalRequest, ApprovalType, RequestStatus

logger = logging.getLogger(__name__)


@dataclass
class MonitorResult:
    """What happened during a monitor poll cycle."""
    newly_approved: List[ApprovalRequest] = field(default_factory=list)
    new_comments: List[tuple] = field(default_factory=list)  # [(request, new_count)]


class ApprovalMonitor:
    """Checks all active approval requests against their source APIs."""

    def __init__(
        self,
        db: Database,
        ado_client: AdoClient,
        jit_client: BaseJitClient,
    ):
        self.db = db
        self.ado = ado_client
        self.jit = jit_client

    def check_all_active(self) -> List[ApprovalRequest]:
        """
        Poll all active requests and return any that are now approved.

        For each active request, checks the corresponding API (ADO PR, Build,
        Release, or JIT) to see if approval has been granted.
        """
        result = self.poll()
        return result.newly_approved

    def poll(self) -> MonitorResult:
        """
        Full poll cycle — check approvals and PR comments.

        Returns a MonitorResult with newly approved requests and
        requests that have new PR comments.
        """
        active = self.db.list_active_requests()
        result = MonitorResult()

        for request in active:
            is_approved = self._check_single(request)
            if is_approved:
                assignment = self.db.get_current_assignment(request.id)
                if assignment:
                    self.db.mark_assignment_approved(assignment.id)

                self.db.update_request_status(request.id, RequestStatus.APPROVED)
                result.newly_approved.append(request)
                logger.info(f"✅ Approved: {request.title}")
                continue  # no need to check comments if just approved

            # Check for new PR comments
            if request.approval_type == ApprovalType.PR and request.ado_repo_id and request.ado_pr_id:
                new_count = self._check_new_comments(request)
                if new_count > 0:
                    result.new_comments.append((request, new_count))

        return result

    def _check_new_comments(self, request: ApprovalRequest) -> int:
        """Check if a PR has new comments since last check. Returns count of new comments."""
        try:
            current_count = self.ado.get_pr_comment_count(request.ado_repo_id, request.ado_pr_id)
            previous_count = request.last_comment_count

            if current_count > previous_count:
                new_count = current_count - previous_count
                self.db.update_comment_count(request.id, current_count)
                logger.info(f"💬 {new_count} new comment(s) on '{request.title}'")
                return new_count
            return 0
        except Exception as e:
            logger.error(f"Error checking comments for {request.id}: {e}")
            return 0

    def _check_single(self, request: ApprovalRequest) -> bool:
        """Check a single request against its source API.

        PR/Build/Release are auto-detected via the ADO API.
        JIT requests have no linkable URL, so users mark those done manually.
        """
        try:
            if request.approval_type == ApprovalType.PR:
                result = self.ado.check_pr_approval(request.ado_repo_id, request.ado_pr_id)
                return result.is_approved

            elif request.approval_type == ApprovalType.BUILD:
                result = self.ado.check_build_approval(request.ado_build_id)
                return result.is_approved

            elif request.approval_type == ApprovalType.RELEASE:
                result = self.ado.check_release_approval(
                    request.ado_release_id, request.ado_release_env_id
                )
                return result.is_approved

            # JIT — no API to poll; user marks done via dashboard
            return False

        except Exception as e:
            logger.error(f"Error checking {request.approval_type} request {request.id}: {e}")
            return False
