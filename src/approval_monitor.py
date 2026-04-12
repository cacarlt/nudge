"""Approval monitor — polls ADO/JIT APIs and detects when approvals happen."""

from __future__ import annotations

import logging
from typing import List, Optional

from .ado_client import AdoClient
from .config import AppConfig
from .database import Database
from .jit_client import BaseJitClient
from .models import ApprovalRequest, ApprovalType, RequestStatus

logger = logging.getLogger(__name__)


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
        active = self.db.list_active_requests()
        newly_approved: List[ApprovalRequest] = []

        for request in active:
            is_approved = self._check_single(request)
            if is_approved:
                # Mark the assignment as approved
                assignment = self.db.get_current_assignment(request.id)
                if assignment:
                    self.db.mark_assignment_approved(assignment.id)

                # Mark the request as approved
                self.db.update_request_status(request.id, RequestStatus.APPROVED)
                newly_approved.append(request)
                logger.info(f"✅ Approved: {request.title}")

        return newly_approved

    def _check_single(self, request: ApprovalRequest) -> bool:
        """Check a single request against its source API."""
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

            elif request.approval_type == ApprovalType.JIT:
                result = self.jit.check_approval(request.id)
                return result.is_approved

            else:
                logger.warning(f"Unknown approval type: {request.approval_type}")
                return False

        except Exception as e:
            logger.error(f"Error checking {request.approval_type} request {request.id}: {e}")
            return False
