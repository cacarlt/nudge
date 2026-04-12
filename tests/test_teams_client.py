"""Unit tests for Teams client message rendering."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from src.teams_client import TeamsClient, TeamsSendResult


class TestTeamsMessageRendering(unittest.TestCase):
    """Test message formatting with and without DB templates."""

    def setUp(self):
        self.client = TeamsClient(access_token="fake-token")

    @patch.object(TeamsClient, "send_dm", return_value=TeamsSendResult(success=True))
    def test_approval_request_with_db_template(self, mock_dm):
        mock_db = MagicMock()
        mock_db.render_template.return_value = "Custom: Hey Alice, check PR #42"

        self.client.send_approval_request(
            approver_email="alice@m.com",
            approver_name="Alice",
            request_title="PR #42",
            request_url="https://example.com",
            request_type="PR",
            db=mock_db,
        )

        mock_db.render_template.assert_called_once_with(
            "approval_request",
            approver_name="Alice",
            request_type="PR",
            request_title="PR #42",
            request_url="https://example.com",
        )
        mock_dm.assert_called_once_with("alice@m.com", "Custom: Hey Alice, check PR #42")

    @patch.object(TeamsClient, "send_dm", return_value=TeamsSendResult(success=True))
    def test_approval_request_without_db(self, mock_dm):
        self.client.send_approval_request(
            approver_email="alice@m.com",
            approver_name="Alice",
            request_title="Fix bug",
            request_url="https://example.com",
            request_type="PR",
            db=None,
        )

        args = mock_dm.call_args
        message = args[0][1]
        self.assertIn("Alice", message)
        self.assertIn("Fix bug", message)
        self.assertIn("https://example.com", message)
        self.assertNotIn("prev_approver", message)
        self.assertNotIn("escalat", message.lower())

    @patch.object(TeamsClient, "send_dm", return_value=TeamsSendResult(success=True))
    def test_escalation_never_mentions_previous(self, mock_dm):
        """Escalation messages must NEVER mention previous approvers."""
        self.client.send_escalation_notice(
            new_approver_email="bob@m.com",
            new_approver_name="Bob",
            request_title="Deploy v2",
            request_url="https://example.com",
            team_chat_url="https://teams.microsoft.com/chat/123",
            db=None,
        )

        message = mock_dm.call_args[0][1]
        self.assertIn("Bob", message)
        self.assertIn("Team Approvals", message)
        self.assertNotIn("Alice", message)
        self.assertNotIn("previous approver", message.lower())

    @patch.object(TeamsClient, "send_dm", return_value=TeamsSendResult(success=True))
    def test_escalation_with_db_template(self, mock_dm):
        mock_db = MagicMock()
        mock_db.render_template.return_value = "Custom escalation for Bob"

        self.client.send_escalation_notice(
            new_approver_email="bob@m.com",
            new_approver_name="Bob",
            request_title="Deploy",
            request_url="https://example.com",
            db=mock_db,
        )

        mock_db.render_template.assert_called_once()
        call_kwargs = mock_db.render_template.call_args
        # Should NOT have prev_approver in the template args
        self.assertNotIn("prev_approver", str(call_kwargs))

    @patch.object(TeamsClient, "send_self_note", return_value=TeamsSendResult(success=True))
    def test_approval_complete_self(self, mock_note):
        self.client.send_approval_complete_self(
            request_title="PR #10",
            approved_by="Carol",
            request_url="https://example.com",
            db=None,
        )
        message = mock_note.call_args[0][0]
        self.assertIn("PR #10", message)
        self.assertIn("Carol", message)


class TestTeamsSendResult(unittest.TestCase):
    def test_success_result(self):
        r = TeamsSendResult(success=True, message_id="123", chat_id="456")
        self.assertTrue(r.success)
        self.assertEqual(r.error, "")

    def test_failure_result(self):
        r = TeamsSendResult(success=False, error="timeout")
        self.assertFalse(r.success)
        self.assertEqual(r.error, "timeout")


if __name__ == "__main__":
    unittest.main()
