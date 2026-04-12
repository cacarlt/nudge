"""Tests for the presence checker."""

from __future__ import annotations

import time
import unittest
from unittest.mock import MagicMock, patch

from src.config import Approver
from src.presence import PresenceChecker, PresenceInfo


APPROVERS = [
    Approver(alias="alice", name="Alice Smith", email="alice@microsoft.com"),
    Approver(alias="bob", name="Bob Jones", email="bob@microsoft.com"),
    Approver(alias="carol", name="Carol Lee", email="carol@microsoft.com"),
]


class TestPresenceChecker(unittest.TestCase):
    def test_no_token_marks_all_available(self):
        """Without a Graph token, all approvers should be available."""
        checker = PresenceChecker(APPROVERS, access_token="")
        available = checker.get_available_approvers()
        self.assertEqual(len(available), 3)

    def test_no_token_presence_shows_fallback(self):
        checker = PresenceChecker(APPROVERS, access_token="")
        presence = checker.get_all_presence()
        self.assertEqual(len(presence), 3)
        for p in presence:
            self.assertTrue(p.is_available_for_approval)
            self.assertIn("fallback", p.availability.lower())

    def test_cache_ttl_respected(self):
        """Presence should not re-fetch within the TTL."""
        checker = PresenceChecker(APPROVERS, access_token="", cache_ttl_seconds=3600)
        # First call triggers refresh (sets last_checked)
        checker.get_all_presence()
        # Set all last_checked to now
        for info in checker._cache.values():
            info.last_checked = time.monotonic()

        # Should not need refresh
        checker._fetch_presence = MagicMock()
        checker.get_all_presence()
        checker._fetch_presence.assert_not_called()

    def test_force_refresh_ignores_cache(self):
        checker = PresenceChecker(APPROVERS, access_token="", cache_ttl_seconds=3600)
        checker.get_all_presence()  # populate
        # Force refresh should work regardless
        result = checker.force_refresh()
        self.assertEqual(len(result), 3)

    def test_initial_state(self):
        checker = PresenceChecker(APPROVERS, access_token="fake-token", cache_ttl_seconds=3600)
        # Before any fetch, cache should have entries for all approvers
        self.assertEqual(len(checker._cache), 3)
        self.assertIn("alice@microsoft.com", checker._cache)


class TestPresenceWithRoundRobin(unittest.TestCase):
    """Test that round-robin skips unavailable approvers."""

    def setUp(self):
        from src.database import Database
        from src.round_robin import RoundRobinEngine

        self.db = Database(":memory:")
        self.db.connect()

        # Create a presence checker with no token (all available by default)
        self.presence = PresenceChecker(APPROVERS, access_token="")
        self.engine = RoundRobinEngine(
            self.db, APPROVERS, timeout_minutes=60, presence=self.presence,
        )

    def tearDown(self):
        self.db.close()

    def test_all_available(self):
        available = self.engine.get_available_approvers()
        self.assertEqual(len(available), 3)

    def test_skip_unavailable(self):
        from src.models import ApprovalRequest, ApprovalType

        # Populate all presence cache entries with a timestamp first
        now = time.monotonic()
        for email, info in self.presence._cache.items():
            self.presence._cache[email] = PresenceInfo(
                alias=info.alias, name=info.name, email=info.email,
                availability="Available", is_available_for_approval=True,
                last_checked=now,
            )

        # Now mark Bob as OOF
        self.presence._cache["bob@microsoft.com"] = PresenceInfo(
            alias="bob", name="Bob Jones", email="bob@microsoft.com",
            availability="OutOfOffice", activity="OutOfOffice",
            is_available_for_approval=False,
            last_checked=now,
        )

        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/1", title="Test PR",
        ))

        # Should assign Alice (index 0)
        a = self.engine.assign_next_approver(req)
        self.assertEqual(a.approver_alias, "alice")

        # Simulate escalation — next should skip Bob, go to Carol
        from datetime import datetime, timedelta, timezone
        old_time = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self.db.conn.execute("UPDATE assignments SET assigned_at = ? WHERE id = ?", (old_time, a.id))
        self.db.conn.commit()

        result = self.engine.check_escalation(req)
        self.assertIsNotNone(result)
        _, new_approver = result
        self.assertEqual(new_approver.alias, "carol")  # Skipped Bob

    def test_all_unavailable_exhausts(self):
        from src.models import ApprovalRequest, ApprovalType, RequestStatus
        import time as time_mod

        # Mark everyone as Offline
        for email in self.presence._cache:
            info = self.presence._cache[email]
            self.presence._cache[email] = PresenceInfo(
                alias=info.alias, name=info.name, email=info.email,
                availability="Offline", is_available_for_approval=False,
                last_checked=time_mod.monotonic(),
            )

        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com", title="Test",
        ))
        a = self.engine.assign_next_approver(req)
        self.assertIsNone(a)

        updated = self.db.get_request(req.id)
        self.assertEqual(updated.status, RequestStatus.NEEDS_ROUND_ROBIN)


if __name__ == "__main__":
    unittest.main()
