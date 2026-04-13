"""Tests for the approval monitor."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from src.ado_client import AdoApprovalStatus, AdoClient
from src.approval_monitor import ApprovalMonitor
from src.database import Database
from src.jit_client import JitApprovalStatus, StubJitClient
from src.models import (
    ApprovalRequest,
    ApprovalType,
    Assignment,
    RequestStatus,
)


class TestApprovalMonitor(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()

        self.ado = MagicMock(spec=AdoClient)
        self.jit = StubJitClient()
        self.monitor = ApprovalMonitor(self.db, self.ado, self.jit)

    def tearDown(self):
        self.db.close()

    def _make_request(self, approval_type=ApprovalType.PR) -> ApprovalRequest:
        req = ApprovalRequest(
            id="",
            approval_type=approval_type,
            source_url="https://example.com",
            title="Test",
            ado_repo_id="repo-1",
            ado_pr_id=42,
            ado_build_id=100,
            ado_release_id=200,
        )
        req = self.db.create_request(req)
        self.db.create_assignment(Assignment(
            id="", request_id=req.id,
            approver_alias="alice", approver_name="Alice", approver_email="a@m.com",
        ))
        return req

    def test_detects_pr_approval(self):
        req = self._make_request(ApprovalType.PR)
        self.ado.check_pr_approval.return_value = AdoApprovalStatus(
            is_approved=True, approved_by="alice"
        )

        approved = self.monitor.check_all_active()
        self.assertEqual(len(approved), 1)
        self.assertEqual(approved[0].id, req.id)

        updated = self.db.get_request(req.id)
        self.assertEqual(updated.status, RequestStatus.APPROVED)

    def test_pr_not_yet_approved(self):
        self._make_request(ApprovalType.PR)
        self.ado.check_pr_approval.return_value = AdoApprovalStatus(is_approved=False)

        approved = self.monitor.check_all_active()
        self.assertEqual(len(approved), 0)

    def test_detects_build_approval(self):
        req = self._make_request(ApprovalType.BUILD)
        self.ado.check_build_approval.return_value = AdoApprovalStatus(is_approved=True)

        approved = self.monitor.check_all_active()
        self.assertEqual(len(approved), 1)

    def test_detects_release_approval(self):
        req = self._make_request(ApprovalType.RELEASE)
        self.ado.check_release_approval.return_value = AdoApprovalStatus(is_approved=True)

        approved = self.monitor.check_all_active()
        self.assertEqual(len(approved), 1)

    def test_jit_not_auto_detected(self):
        """JIT has no linkable URL — user marks done manually, never auto-detected."""
        self._make_request(ApprovalType.JIT)
        approved = self.monitor.check_all_active()
        self.assertEqual(len(approved), 0)

    def test_skips_non_active_requests(self):
        req = self._make_request(ApprovalType.PR)
        self.db.update_request_status(req.id, RequestStatus.PAUSED)
        self.ado.check_pr_approval.return_value = AdoApprovalStatus(is_approved=True)

        approved = self.monitor.check_all_active()
        self.assertEqual(len(approved), 0)

    def test_poll_detects_new_pr_comments(self):
        """poll() detects new PR comments and updates comment count."""
        req = self._make_request(ApprovalType.PR)
        self.ado.check_pr_approval.return_value = AdoApprovalStatus(is_approved=False)
        self.ado.get_pr_comment_count.return_value = 3

        result = self.monitor.poll()
        self.assertEqual(len(result.newly_approved), 0)
        self.assertEqual(len(result.new_comments), 1)
        self.assertEqual(result.new_comments[0][0].id, req.id)
        self.assertEqual(result.new_comments[0][1], 3)

        # Comment count should be saved
        updated = self.db.get_request(req.id)
        self.assertEqual(updated.last_comment_count, 3)

    def test_poll_no_new_comments(self):
        """poll() returns empty when comment count hasn't changed."""
        req = self._make_request(ApprovalType.PR)
        self.ado.check_pr_approval.return_value = AdoApprovalStatus(is_approved=False)
        self.ado.get_pr_comment_count.return_value = 0

        result = self.monitor.poll()
        self.assertEqual(len(result.new_comments), 0)

    def test_poll_skips_comments_on_non_pr(self):
        """poll() only checks comments on PR type requests."""
        self._make_request(ApprovalType.BUILD)
        self.ado.check_build_approval.return_value = AdoApprovalStatus(is_approved=False)

        result = self.monitor.poll()
        self.assertEqual(len(result.new_comments), 0)
        self.ado.get_pr_comment_count.assert_not_called()

    def test_poll_skips_comments_when_just_approved(self):
        """poll() doesn't check comments if the PR was just approved."""
        req = self._make_request(ApprovalType.PR)
        self.ado.check_pr_approval.return_value = AdoApprovalStatus(is_approved=True, approved_by="alice")

        result = self.monitor.poll()
        self.assertEqual(len(result.newly_approved), 1)
        self.assertEqual(len(result.new_comments), 0)
        self.ado.get_pr_comment_count.assert_not_called()


if __name__ == "__main__":
    unittest.main()
