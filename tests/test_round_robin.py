"""Tests for the round-robin engine."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from src.config import Approver
from src.database import Database
from src.models import ApprovalRequest, ApprovalType, RequestStatus
from src.round_robin import RoundRobinEngine


APPROVERS = [
    Approver(alias="alice", name="Alice Smith", email="alice@microsoft.com"),
    Approver(alias="bob", name="Bob Jones", email="bob@microsoft.com"),
    Approver(alias="carol", name="Carol Lee", email="carol@microsoft.com"),
]


class TestRoundRobinEngine(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()
        self.engine = RoundRobinEngine(self.db, APPROVERS, timeout_minutes=60)

    def tearDown(self):
        self.db.close()

    def _make_request(self, title="Test PR") -> ApprovalRequest:
        req = ApprovalRequest(
            id="",
            approval_type=ApprovalType.PR,
            source_url="https://dev.azure.com/org/project/_git/repo/pullrequest/1",
            title=title,
        )
        return self.db.create_request(req)

    def test_assign_first_approver(self):
        req = self._make_request()
        assignment = self.engine.assign_next_approver(req)
        self.assertIsNotNone(assignment)
        self.assertEqual(assignment.approver_alias, "alice")
        self.assertEqual(assignment.approver_name, "Alice Smith")

    def test_sequential_assignment(self):
        req = self._make_request()

        # First assignment
        a1 = self.engine.assign_next_approver(req)
        self.assertEqual(a1.approver_alias, "alice")

        # Simulate escalation — move index forward
        self.db.update_approver_index(req.id, 1)
        req.current_approver_index = 1

        a2 = self.engine.assign_next_approver(req)
        self.assertEqual(a2.approver_alias, "bob")

        # Third
        self.db.update_approver_index(req.id, 2)
        req.current_approver_index = 2

        a3 = self.engine.assign_next_approver(req)
        self.assertEqual(a3.approver_alias, "carol")

    def test_exhaustion(self):
        req = self._make_request()
        req.current_approver_index = len(APPROVERS)
        self.db.update_approver_index(req.id, len(APPROVERS))

        assignment = self.engine.assign_next_approver(req)
        self.assertIsNone(assignment)

        updated = self.db.get_request(req.id)
        self.assertEqual(updated.status, RequestStatus.NEEDS_ROUND_ROBIN)

    def test_no_escalation_before_timeout(self):
        req = self._make_request()
        self.engine.assign_next_approver(req)

        result = self.engine.check_escalation(req)
        self.assertIsNone(result)

    def test_escalation_after_timeout(self):
        req = self._make_request()
        assignment = self.engine.assign_next_approver(req)

        # Backdate assignment to 2 hours ago
        two_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self.db.conn.execute(
            "UPDATE assignments SET assigned_at = ? WHERE id = ?",
            (two_hours_ago, assignment.id),
        )
        self.db.conn.commit()

        result = self.engine.check_escalation(req)
        self.assertIsNotNone(result)
        old_assignment, new_approver = result
        self.assertEqual(old_assignment.approver_alias, "alice")
        self.assertEqual(new_approver.alias, "bob")

    def test_requeue(self):
        req = self._make_request()
        self.db.update_request_status(req.id, RequestStatus.STOPPED)

        assignment = self.engine.requeue_request(req.id)
        self.assertIsNotNone(assignment)
        self.assertEqual(assignment.approver_alias, "alice")

        updated = self.db.get_request(req.id)
        self.assertEqual(updated.status, RequestStatus.TEAM_CHAT_PENDING)
        self.assertEqual(updated.current_approver_index, 0)

    def test_time_remaining(self):
        req = self._make_request()
        self.engine.assign_next_approver(req)

        remaining = self.engine.get_time_remaining(req)
        self.assertIsNotNone(remaining)
        # Should be close to 60 minutes (within 5 seconds tolerance)
        self.assertGreater(remaining.total_seconds(), 3500)
        self.assertLessEqual(remaining.total_seconds(), 3600)

    def test_empty_approvers(self):
        engine = RoundRobinEngine(self.db, [], timeout_minutes=60)
        req = self._make_request()
        assignment = engine.assign_next_approver(req)
        self.assertIsNone(assignment)


if __name__ == "__main__":
    unittest.main()
