"""Azure DevOps API client for checking approval status across PRs, Builds, and Releases."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


@dataclass
class AdoApprovalStatus:
    """Result of checking whether an ADO item has been approved."""
    is_approved: bool = False
    approved_by: str = ""
    details: str = ""


class AdoClient:
    """Client for Azure DevOps REST API — checks approval status, never sends email."""

    def __init__(self, organization: str, project: str, pat: str):
        self.organization = organization
        self.project = project
        self.base_url = f"https://dev.azure.com/{organization}/{project}/_apis"
        self.vsrm_url = f"https://vsrm.dev.azure.com/{organization}/{project}/_apis"
        self._auth = ("", pat)

    def _get(self, url: str, params: dict | None = None) -> dict:
        params = params or {}
        params.setdefault("api-version", "7.1")
        try:
            resp = httpx.get(url, auth=self._auth, params=params, timeout=30)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            if status == 404:
                logger.warning(f"ADO resource not found (404): {url}")
            elif status >= 500:
                logger.error(f"ADO server error ({status}): {url}")
            else:
                logger.error(f"ADO API error ({status}): {url}")
            raise
        except httpx.TimeoutException:
            logger.error(f"ADO API timeout: {url}")
            raise
        except httpx.ConnectError:
            logger.error(f"ADO connection error: {url}")
            raise

    # ── Pull Requests ──────────────────────────────────────────────────

    def check_pr_approval(self, repo_id: str, pr_id: int) -> AdoApprovalStatus:
        """Check if a PR has been approved (vote >= 10 means approved)."""
        try:
            url = f"{self.base_url}/git/repositories/{repo_id}/pullrequests/{pr_id}"
            pr = self._get(url)
            reviewers = pr.get("reviewers", [])
            for reviewer in reviewers:
                vote = reviewer.get("vote", 0)
                if vote >= 10:  # 10 = approved
                    return AdoApprovalStatus(
                        is_approved=True,
                        approved_by=reviewer.get("uniqueName", ""),
                        details=f"PR #{pr_id} approved by {reviewer.get('displayName', 'unknown')}",
                    )
            return AdoApprovalStatus(
                is_approved=False,
                details=f"PR #{pr_id} has no approving votes yet",
            )
        except Exception as e:
            logger.error(f"Error checking PR #{pr_id} approval: {e}")
            return AdoApprovalStatus(is_approved=False, details=str(e))

    # ── Builds ─────────────────────────────────────────────────────────

    def get_pr_comment_count(self, repo_id: str, pr_id: int) -> int:
        """Return the total number of comment threads on a PR."""
        try:
            url = f"{self.base_url}/git/repositories/{repo_id}/pullrequests/{pr_id}/threads"
            data = self._get(url)
            # Count only human-authored threads (skip system/status threads)
            count = 0
            for thread in data.get("value", []):
                props = thread.get("properties", {})
                # System-generated threads have CodeReviewThreadType
                if props and props.get("CodeReviewThreadType"):
                    continue
                count += 1
            return count
        except Exception as e:
            logger.error(f"Error fetching PR #{pr_id} comment count: {e}")
            return 0

    def check_build_approval(self, build_id: int) -> AdoApprovalStatus:
        """Check if a build approval gate has been completed."""
        try:
            url = f"{self.base_url}/build/builds/{build_id}"
            build = self._get(url)

            # Check build timeline for approval steps
            timeline_url = f"{self.base_url}/build/builds/{build_id}/timeline"
            timeline = self._get(timeline_url)

            for record in timeline.get("records", []):
                rec_type = record.get("type", "")
                if rec_type == "Checkpoint.Approval":
                    state = record.get("state", "")
                    if state == "completed":
                        result = record.get("result", "")
                        if result == "succeeded":
                            return AdoApprovalStatus(
                                is_approved=True,
                                details=f"Build #{build_id} approval gate completed",
                            )
            return AdoApprovalStatus(
                is_approved=False,
                details=f"Build #{build_id} approval not yet completed",
            )
        except Exception as e:
            logger.error(f"Error checking build #{build_id} approval: {e}")
            return AdoApprovalStatus(is_approved=False, details=str(e))

    # ── Releases ───────────────────────────────────────────────────────

    def check_release_approval(
        self, release_id: int, environment_id: int = 0
    ) -> AdoApprovalStatus:
        """Check if a release approval has been granted."""
        try:
            url = f"{self.vsrm_url}/release/approvals"
            params = {"releaseIdsFilter": str(release_id), "api-version": "7.1"}
            result = self._get(url, params)

            for approval in result.get("value", []):
                status = approval.get("status", "")
                if status == "approved":
                    approver = approval.get("approvedBy", {})
                    return AdoApprovalStatus(
                        is_approved=True,
                        approved_by=approver.get("uniqueName", ""),
                        details=f"Release #{release_id} approved by {approver.get('displayName', '')}",
                    )
            return AdoApprovalStatus(
                is_approved=False,
                details=f"Release #{release_id} not yet approved",
            )
        except Exception as e:
            logger.error(f"Error checking release #{release_id} approval: {e}")
            return AdoApprovalStatus(is_approved=False, details=str(e))
