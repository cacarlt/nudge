"""Integration tests — full workflow flows against a real in-memory DB."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import httpx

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

    def test_new_ping_and_reminder_counters(self):
        """New pings_sent and daily_reminders_sent counters work."""
        m = Metrics()
        m.inc("pings_sent", 5)
        m.inc("daily_reminders_sent", 2)
        s = m.snapshot()
        self.assertEqual(s.pings_sent, 5)
        self.assertEqual(s.daily_reminders_sent, 2)

    def test_prometheus_includes_new_counters(self):
        m = Metrics()
        m.inc("pings_sent", 3)
        m.inc("daily_reminders_sent", 1)
        output = m.prometheus_format()
        self.assertIn("approval_bot_pings_sent_total 3", output)
        self.assertIn("approval_bot_daily_reminders_sent_total 1", output)


class TestDailyReminderCalendarDay(unittest.TestCase):
    """Test that daily reminders use calendar-day logic."""

    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()

    def tearDown(self):
        self.db.close()

    def test_reminder_skips_if_same_calendar_day(self):
        """If last_reminder_at is today, reminder should be skipped."""
        from unittest.mock import MagicMock, patch
        from src.scheduler import ApprovalScheduler

        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/1", title="Reminder test",
        ))
        self.db.update_request_status(req.id, RequestStatus.NEEDS_ROUND_ROBIN)

        # Set last_reminder_at to 1 hour ago (same day)
        one_hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.db.conn.execute(
            "UPDATE approval_requests SET last_reminder_at = ? WHERE id = ?",
            (one_hour_ago, req.id),
        )
        self.db.conn.commit()

        config = MagicMock()
        teams = MagicMock()
        scheduler = ApprovalScheduler(config, self.db, teams)
        scheduler._check_daily_reminders()

        # Should NOT have sent a reminder (same calendar day)
        teams.send_self_note.assert_not_called()

    def test_reminder_sends_on_new_calendar_day(self):
        """If last_reminder_at is yesterday, reminder should be sent."""
        from unittest.mock import MagicMock
        from src.scheduler import ApprovalScheduler

        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/2", title="Reminder test 2",
        ))
        self.db.update_request_status(req.id, RequestStatus.NEEDS_ROUND_ROBIN)

        # Set last_reminder_at to yesterday
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1, hours=2)).isoformat()
        self.db.conn.execute(
            "UPDATE approval_requests SET last_reminder_at = ? WHERE id = ?",
            (yesterday, req.id),
        )
        self.db.conn.commit()

        config = MagicMock()
        teams = MagicMock()
        scheduler = ApprovalScheduler(config, self.db, teams)
        scheduler._check_daily_reminders()

        # Should have sent a reminder (different calendar day)
        teams.send_self_note.assert_called_once()


class TestBulkDeleteIntegration(unittest.TestCase):
    """Test bulk delete database method."""

    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()

    def tearDown(self):
        self.db.close()

    def test_bulk_delete_only_terminal_statuses(self):
        """bulk_delete_by_status only deletes matching statuses."""
        req_active = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/1", title="Active",
        ))
        req_approved = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/2", title="Approved",
        ))
        self.db.update_request_status(req_approved.id, RequestStatus.APPROVED)

        # Backdate both
        old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        self.db.conn.execute("UPDATE approval_requests SET updated_at = ?", (old,))
        self.db.conn.commit()

        deleted = self.db.bulk_delete_by_status(
            [RequestStatus.APPROVED.value, RequestStatus.STOPPED.value],
            older_than_days=7,
        )
        self.assertEqual(deleted, 1)
        self.assertIsNotNone(self.db.get_request(req_active.id))
        self.assertIsNone(self.db.get_request(req_approved.id))


class TestConfigValidation(unittest.TestCase):
    """Test config loading with validation."""

    def test_max_pings_clamped_to_range(self):
        """max_pings should be clamped to [1, 10]."""
        import tempfile
        config_content = """
mode: test
ado:
  organization: test-org
  project: test-proj
teams:
  max_pings: 50
  approval_chat_id: "19:test@thread.v2"
round_robin:
  timeout_minutes: 60
test_approvers:
  - alias: me
    name: Me
    email: me@example.com
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(config_content)
            f.flush()
            from src.config import load_config
            config = load_config(f.name)
            self.assertEqual(config.teams.max_pings, 10)  # Clamped from 50

    def test_max_pings_zero_clamped_to_one(self):
        """max_pings of 0 should be clamped to 1."""
        import tempfile
        config_content = """
mode: test
ado:
  organization: test-org
  project: test-proj
teams:
  max_pings: 0
round_robin:
  timeout_minutes: 60
test_approvers:
  - alias: me
    name: Me
    email: me@example.com
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(config_content)
            f.flush()
            from src.config import load_config
            config = load_config(f.name)
            self.assertEqual(config.teams.max_pings, 1)  # Clamped from 0


class TestTeamsRetry(unittest.TestCase):
    """Test Teams client retry logic."""

    def test_is_transient_error_timeout(self):
        from src.teams_client import _is_transient_error
        self.assertTrue(_is_transient_error(httpx.TimeoutException("timeout")))

    def test_is_transient_error_connect(self):
        from src.teams_client import _is_transient_error
        self.assertTrue(_is_transient_error(httpx.ConnectError("refused")))

    def test_is_transient_error_5xx(self):
        from src.teams_client import _is_transient_error
        response = httpx.Response(502, request=httpx.Request("GET", "http://test"))
        exc = httpx.HTTPStatusError("bad gateway", request=response.request, response=response)
        self.assertTrue(_is_transient_error(exc))

    def test_is_not_transient_error_4xx(self):
        from src.teams_client import _is_transient_error
        response = httpx.Response(400, request=httpx.Request("GET", "http://test"))
        exc = httpx.HTTPStatusError("bad request", request=response.request, response=response)
        self.assertFalse(_is_transient_error(exc))

    def test_is_not_transient_error_generic(self):
        from src.teams_client import _is_transient_error
        self.assertFalse(_is_transient_error(ValueError("nope")))


class TestAdoErrorClassification(unittest.TestCase):
    """Test ADO client error classification."""

    def test_get_raises_on_404(self):
        from unittest.mock import patch, MagicMock
        from src.ado_client import AdoClient

        client = AdoClient("org", "proj", "pat")
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "not found", request=httpx.Request("GET", "http://test"), response=mock_resp
        )

        with patch("httpx.get", return_value=mock_resp):
            with self.assertRaises(httpx.HTTPStatusError):
                client._get("http://test/api/resource")

    def test_get_raises_on_timeout(self):
        from unittest.mock import patch
        from src.ado_client import AdoClient

        client = AdoClient("org", "proj", "pat")
        with patch("httpx.get", side_effect=httpx.TimeoutException("timeout")):
            with self.assertRaises(httpx.TimeoutException):
                client._get("http://test/api/resource")


if __name__ == "__main__":
    unittest.main()
