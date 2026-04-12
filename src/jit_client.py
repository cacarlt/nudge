"""JIT (Just-In-Time access) approval client — pluggable interface."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


@dataclass
class JitApprovalStatus:
    is_approved: bool = False
    approved_by: str = ""
    details: str = ""


class BaseJitClient(ABC):
    """Abstract base for JIT approval checking."""

    @abstractmethod
    def check_approval(self, request_id: str) -> JitApprovalStatus:
        ...


class AzurePimJitClient(BaseJitClient):
    """
    Azure PIM JIT access request checker.

    Uses the Azure Resource Manager / PIM API to check the status of a
    role assignment schedule request.
    """

    def __init__(self, tenant_id: str = "", access_token: str = ""):
        self.tenant_id = tenant_id
        self.access_token = access_token
        self.base_url = "https://management.azure.com"

    def check_approval(self, request_id: str) -> JitApprovalStatus:
        """Check if a PIM JIT request has been approved."""
        try:
            # PIM role assignment schedule requests endpoint
            url = (
                f"{self.base_url}/providers/Microsoft.Authorization"
                f"/roleAssignmentScheduleRequests/{request_id}"
            )
            headers = {"Authorization": f"Bearer {self.access_token}"}
            params = {"api-version": "2020-10-01"}

            resp = httpx.get(url, headers=headers, params=params, timeout=30)
            resp.raise_for_status()
            data = resp.json()

            status = data.get("properties", {}).get("status", "")
            if status.lower() in ("provisioned", "accepted", "adminapproved"):
                return JitApprovalStatus(
                    is_approved=True,
                    details=f"JIT request {request_id} approved (status: {status})",
                )
            return JitApprovalStatus(
                is_approved=False,
                details=f"JIT request {request_id} status: {status}",
            )
        except Exception as e:
            logger.error(f"Error checking JIT request {request_id}: {e}")
            return JitApprovalStatus(is_approved=False, details=str(e))


class StubJitClient(BaseJitClient):
    """Stub client for testing — always returns not approved."""

    def check_approval(self, request_id: str) -> JitApprovalStatus:
        return JitApprovalStatus(
            is_approved=False,
            details=f"Stub: JIT request {request_id} not approved",
        )
