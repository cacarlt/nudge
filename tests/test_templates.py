"""Unit tests for database message templates."""

from __future__ import annotations

import os
import tempfile
import unittest

from src.database import Database


class TestMessageTemplates(unittest.TestCase):
    """Test template CRUD and rendering."""

    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()

    def tearDown(self):
        self.db.close()

    def test_default_templates_seeded(self):
        templates = self.db.list_templates()
        keys = [t["key"] for t in templates]
        self.assertIn("team_chat_initial", keys)
        self.assertIn("team_chat_ping", keys)
        self.assertIn("approval_complete", keys)
        self.assertIn("self_needs_round_robin", keys)
        self.assertIn("self_daily_reminder", keys)

    def test_get_template(self):
        t = self.db.get_template("team_chat_initial")
        self.assertIsNotNone(t)
        self.assertEqual(t["label"], "Initial Team Chat Post")
        self.assertIn("{request_type}", t["body"])

    def test_get_nonexistent_template(self):
        self.assertIsNone(self.db.get_template("nonexistent"))

    def test_update_template(self):
        new_body = "Check {request_url} — {request_title}"
        result = self.db.update_template("team_chat_initial", new_body)
        self.assertIsNotNone(result)
        self.assertEqual(result["body"], new_body)

        # Verify persisted
        fetched = self.db.get_template("team_chat_initial")
        self.assertEqual(fetched["body"], new_body)

    def test_update_nonexistent_returns_none(self):
        result = self.db.update_template("nonexistent", "body")
        self.assertIsNone(result)

    def test_render_template(self):
        rendered = self.db.render_template(
            "team_chat_initial",
            request_type="PR",
            request_title="Fix bug",
            request_url="https://example.com",
        )
        self.assertIn("PR", rendered)
        self.assertIn("Fix bug", rendered)
        self.assertIn("https://example.com", rendered)
        self.assertNotIn("{request_type}", rendered)
        # URL should be wrapped in <a> tags
        self.assertIn('<a href="https://example.com">', rendered)

    def test_render_with_custom_template(self):
        self.db.update_template("team_chat_initial", "Check {request_url} for {request_title}")
        rendered = self.db.render_template(
            "team_chat_initial",
            request_url="https://ado.com/pr/1",
            request_title="My PR",
        )
        self.assertEqual(rendered, 'Check <a href="https://ado.com/pr/1">https://ado.com/pr/1</a> for My PR')

    def test_render_missing_vars_left_as_placeholders(self):
        rendered = self.db.render_template("team_chat_initial", request_type="PR")
        self.assertIn("PR", rendered)
        self.assertIn("{request_title}", rendered)  # Not substituted

    def test_escalation_template_has_no_prev_approver(self):
        t = self.db.get_template("self_needs_round_robin")
        self.assertNotIn("{prev_approver}", t["body"])
        self.assertIn("{request_title}", t["body"])

    def test_templates_survive_reconnect(self):
        """Templates should persist across DB sessions (not re-seeded)."""
        # Use a file-based DB so data survives close/connect cycle
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            db = Database(path)
            db.connect()
            db.update_template("team_chat_initial", "Custom body")
            db.close()
            db.connect()
            t = db.get_template("team_chat_initial")
            self.assertEqual(t["body"], "Custom body")
            db.close()
        finally:
            os.unlink(path)

    def test_render_linkifies_https_url(self):
        self.db.update_template("team_chat_initial", "Link: {request_url}")
        rendered = self.db.render_template(
            "team_chat_initial",
            request_url="https://dev.azure.com/org/project/_git/repo/pullrequest/123",
        )
        self.assertEqual(
            rendered,
            'Link: <a href="https://dev.azure.com/org/project/_git/repo/pullrequest/123">'
            "https://dev.azure.com/org/project/_git/repo/pullrequest/123</a>",
        )

    def test_render_linkifies_http_url(self):
        self.db.update_template("team_chat_initial", "See {request_url}")
        rendered = self.db.render_template(
            "team_chat_initial",
            request_url="http://localhost:51032/health",
        )
        self.assertIn('<a href="http://localhost:51032/health">', rendered)

    def test_render_no_double_linkify(self):
        """If someone puts an <a> tag in the template, don't double-wrap."""
        self.db.update_template(
            "team_chat_initial",
            '<a href="https://example.com">click</a>',
        )
        rendered = self.db.render_template("team_chat_initial")
        # Should not nest <a> tags
        self.assertEqual(rendered.count("<a "), 1)

    def test_render_text_without_urls_unchanged(self):
        self.db.update_template("team_chat_initial", "No links here")
        rendered = self.db.render_template("team_chat_initial")
        self.assertEqual(rendered, "No links here")


if __name__ == "__main__":
    unittest.main()
