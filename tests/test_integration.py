"""Integration tests — full workflow flows against a real in-memory DB."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from src.ado_client import AdoApprovalStatus, AdoClient
from src.approval_monitor import ApprovalMonitor
from src.config import Approver
from src.database import Database
from src.jit_client import StubJitClient
from src.metrics import Metrics
from src.models import ApprovalRequest, ApprovalType, RequestStatus


APPROVERS = [
    Approver(alias="alice", name="Alice Smith", email="alice@microsoft.com"),
    Approver(alias="bob", name="Bob Jones", email="bob@microsoft.com"),
    Approver(alias="carol", name="Carol Lee", email="carol@microsoft.com"),
]


class TestFullApprovalFlow(unittest.TestCase):
    """Test the complete ping-based group chat lifecycle."""

    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()
        self.max_pings = 4

    def tearDown(self):
        self.db.close()

    def test_create_starts_as_team_chat_pending(self):
        """New requests start in team_chat_pending with zero pings."""
        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://dev.azure.com/org/proj/_git/repo/pullrequest/1",
            title="Fix auth bug",
            ado_repo_id="repo-1", ado_pr_id=1,
        ))
        self.assertEqual(req.status, RequestStatus.TEAM_CHAT_PENDING)
        self.assertEqual(req.ping_count, 0)

        # Audit log should have the created entry
        audit = self.db.get_audit_log(req.id)
        actions = [e.action for e in audit]
        self.assertIn("created", actions)

    def test_ping_increments_and_transitions(self):
        """Incrementing pings → transitions to needs_round_robin after max_pings."""
        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.BUILD,
            source_url="https://dev.azure.com/org/proj/_build/results?buildId=100",
            title="Deploy staging",
            ado_build_id=100,
        ))

        # Increment pings up to max
        for i in range(1, self.max_pings + 1):
            count = self.db.increment_ping(req.id)
            self.assertEqual(count, i)

        updated = self.db.get_request(req.id)
        self.assertEqual(updated.ping_count, self.max_pings)
        self.assertIsNotNone(updated.last_pinged_at)

        # Transition to needs_round_robin
        self.db.update_request_status(req.id, RequestStatus.NEEDS_ROUND_ROBIN)
        updated = self.db.get_request(req.id)
        self.assertEqual(updated.status, RequestStatus.NEEDS_ROUND_ROBIN)

    def test_mark_done_approves(self):
        """Marking done transitions to approved."""
        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/1",
            title="PR to approve",
        ))
        self.db.update_request_status(req.id, RequestStatus.APPROVED)
        updated = self.db.get_request(req.id)
        self.assertEqual(updated.status, RequestStatus.APPROVED)

    def test_requeue_resets_pings(self):
        """Requeue resets ping_count and returns to team_chat_pending."""
        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.RELEASE,
            source_url="https://vsrm.dev.azure.com/org/proj/_release?releaseId=200",
            title="Prod release v2.1",
            ado_release_id=200,
        ))

        # Simulate pings and exhaustion
        for _ in range(self.max_pings):
            self.db.increment_ping(req.id)
        self.db.update_request_status(req.id, RequestStatus.NEEDS_ROUND_ROBIN)

        # Requeue
        self.db.conn.execute(
            "UPDATE approval_requests SET ping_count = 0, last_pinged_at = NULL, status = ?, updated_at = ? WHERE id = ?",
            (RequestStatus.TEAM_CHAT_PENDING.value, datetime.now(timezone.utc).isoformat(), req.id),
        )
        self.db.conn.commit()

        updated = self.db.get_request(req.id)
        self.assertEqual(updated.status, RequestStatus.TEAM_CHAT_PENDING)
        self.assertEqual(updated.ping_count, 0)

    def test_pause_resume_flow(self):
        """Pause should hide from active list, resume should restore."""
        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/5",
            title="Paused PR",
        ))

        # Pause
        self.db.update_request_status(req.id, RequestStatus.PAUSED)
        active = self.db.list_active_requests()
        self.assertEqual(len(active), 0)

        # Resume
        self.db.update_request_status(req.id, RequestStatus.TEAM_CHAT_PENDING)
        active = self.db.list_active_requests()
        self.assertEqual(len(active), 1)

    def test_stop_flow(self):
        """Stopped requests are completely inert."""
        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.JIT,
            source_url="https://example.com/jit/1",
            title="JIT access",
        ))
        self.db.update_request_status(req.id, RequestStatus.STOPPED)

        active = self.db.list_active_requests()
        self.assertEqual(len(active), 0)

    def test_multiple_concurrent_requests(self):
        """Multiple requests should track independently."""
        req1 = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/1", title="PR 1",
        ))
        req2 = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.BUILD,
            source_url="https://example.com/build/1", title="Build 1",
        ))

        # Both should be active
        active = self.db.list_active_requests()
        self.assertEqual(len(active), 2)

        # Approve PR 1
        self.db.update_request_status(req1.id, RequestStatus.APPROVED)
        active = self.db.list_active_requests()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].title, "Build 1")


class TestMetricsIntegration(unittest.TestCase):
    """Test metrics collection."""

    def test_counter_increment(self):
        m = Metrics()
        m.inc("requests_created", 3)
        m.inc("escalations_total")
        s = m.snapshot()
        self.assertEqual(s.requests_created, 3)
        self.assertEqual(s.escalations_total, 1)

    def test_approval_time_recording(self):
        m = Metrics()
        m.record_approval_time(120.0)
        m.record_approval_time(180.0)
        s = m.snapshot()
        self.assertAlmostEqual(s.avg_approval_time_seconds, 150.0)

    def test_prometheus_format(self):
        m = Metrics()
        m.inc("requests_created", 5)
        output = m.prometheus_format()
        self.assertIn("approval_bot_requests_created_total 5", output)
        self.assertIn("# TYPE", output)

    def test_uptime(self):
        import time
        m = Metrics()
        time.sleep(0.1)
        s = m.snapshot()
        self.assertGreater(s.uptime_seconds, 0.05)


if __name__ == "__main__":
    unittest.main()
