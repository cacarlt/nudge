"""Unit tests for the notifier module."""

from __future__ import annotations

import unittest
from unittest.mock import patch, MagicMock


class TestNotifier(unittest.TestCase):
    """Test that notification functions handle missing plyer gracefully."""

    @patch("plyer.notification")
    def test_notify_approved(self, mock_notification):
        from src.notifier import notify_approved
        notify_approved("PR #1", "Alice", "https://example.com")
        mock_notification.notify.assert_called_once()
        args = mock_notification.notify.call_args
        self.assertIn("Approval", args[1]["title"])

    @patch("plyer.notification")
    def test_notify_escalated(self, mock_notification):
        from src.notifier import notify_escalated
        notify_escalated("PR #1", "Alice", "Bob")
        mock_notification.notify.assert_called_once()

    @patch("plyer.notification")
    def test_notify_exhausted(self, mock_notification):
        from src.notifier import notify_exhausted
        notify_exhausted("PR #1")
        mock_notification.notify.assert_called_once()

    @patch("plyer.notification")
    def test_notify_requeued(self, mock_notification):
        from src.notifier import notify_requeued
        notify_requeued("PR #1", "Alice")
        mock_notification.notify.assert_called_once()

    def test_notify_handles_import_error(self):
        """Should not crash if plyer is not available."""
        with patch.dict("sys.modules", {"plyer": None}):
            from src.notifier import _notify
            # Should not raise
            _notify("Test", "Message")


if __name__ == "__main__":
    unittest.main()
