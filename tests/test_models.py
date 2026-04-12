"""Tests for the database layer."""

from __future__ import annotations

import unittest

from src.database import Database
from src.models import (
    ApprovalRequest,
    ApprovalType,
    Assignment,
    AssignmentStatus,
    RequestStatus,
)


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()

    def tearDown(self):
        self.db.close()

    def _make_request(self, title="Test Request") -> ApprovalRequest:
        return self.db.create_request(ApprovalRequest(
            id="",
            approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/1",
            title=title,
        ))

    def test_create_and_get_request(self):
        req = self._make_request("My PR")
        self.assertTrue(req.id)
        self.assertEqual(req.title, "My PR")
        self.assertEqual(req.status, RequestStatus.TEAM_CHAT_PENDING)

        fetched = self.db.get_request(req.id)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.title, "My PR")

    def test_list_requests(self):
        self._make_request("PR 1")
        self._make_request("PR 2")

        all_requests = self.db.list_requests()
        self.assertEqual(len(all_requests), 2)

    def test_list_active_requests(self):
        r1 = self._make_request("Active")
        r2 = self._make_request("Stopped")
        self.db.update_request_status(r2.id, RequestStatus.STOPPED)

        active = self.db.list_active_requests()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].title, "Active")

    def test_update_status(self):
        req = self._make_request()
        self.db.update_request_status(req.id, RequestStatus.PAUSED)
        fetched = self.db.get_request(req.id)
        self.assertEqual(fetched.status, RequestStatus.PAUSED)

    def test_create_assignment(self):
        req = self._make_request()
        assignment = self.db.create_assignment(Assignment(
            id="",
            request_id=req.id,
            approver_alias="alice",
            approver_name="Alice Smith",
            approver_email="alice@microsoft.com",
        ))
        self.assertTrue(assignment.id)
        self.assertIsNotNone(assignment.assigned_at)

    def test_get_current_assignment(self):
        req = self._make_request()
        self.db.create_assignment(Assignment(
            id="",
            request_id=req.id,
            approver_alias="alice",
            approver_name="Alice Smith",
            approver_email="alice@microsoft.com",
        ))

        current = self.db.get_current_assignment(req.id)
        self.assertIsNotNone(current)
        self.assertEqual(current.approver_alias, "alice")
        self.assertEqual(current.status, AssignmentStatus.PENDING)

    def test_mark_assignment_approved(self):
        req = self._make_request()
        assignment = self.db.create_assignment(Assignment(
            id="",
            request_id=req.id,
            approver_alias="alice",
            approver_name="Alice Smith",
            approver_email="alice@microsoft.com",
        ))

        self.db.mark_assignment_approved(assignment.id)
        current = self.db.get_current_assignment(req.id)
        # No pending assignment after approval
        self.assertIsNone(current)

    def test_mark_assignment_escalated(self):
        req = self._make_request()
        assignment = self.db.create_assignment(Assignment(
            id="",
            request_id=req.id,
            approver_alias="alice",
            approver_name="Alice Smith",
            approver_email="alice@microsoft.com",
        ))

        self.db.mark_assignment_escalated(assignment.id)
        assignments = self.db.list_assignments(req.id)
        self.assertEqual(assignments[0].status, AssignmentStatus.ESCALATED)

    def test_audit_log(self):
        req = self._make_request()
        log = self.db.get_audit_log(req.id)
        self.assertGreater(len(log), 0)
        self.assertEqual(log[0].action, "created")

    def test_list_assignments(self):
        req = self._make_request()
        self.db.create_assignment(Assignment(
            id="", request_id=req.id,
            approver_alias="alice", approver_name="Alice", approver_email="a@m.com",
        ))
        self.db.create_assignment(Assignment(
            id="", request_id=req.id,
            approver_alias="bob", approver_name="Bob", approver_email="b@m.com",
        ))

        assignments = self.db.list_assignments(req.id)
        self.assertEqual(len(assignments), 2)


if __name__ == "__main__":
    unittest.main()
