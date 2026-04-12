"""Unit tests for PAT manager."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from src.pat_manager import PatManager, ManagedPat


class TestPatManager(unittest.TestCase):
    def test_create_pat_no_bearer(self):
        """Should return None if no bearer token available."""
        pm = PatManager(organization="testorg")
        with patch.object(pm, "_get_ado_bearer_token", return_value=None):
            result = pm.create_pat()
            self.assertIsNone(result)
            self.assertIsNone(pm.current_pat)

    def test_create_pat_success(self):
        """Should create a PAT when bearer token is available."""
        pm = PatManager(organization="testorg")

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "patToken": {
                "displayName": "test-pat",
                "token": "secret-token-value",
                "authorizationId": "auth-id-123",
            }
        }
        mock_response.raise_for_status = MagicMock()

        with patch.object(pm, "_get_ado_bearer_token", return_value="fake-bearer"):
            with patch("httpx.post", return_value=mock_response):
                result = pm.create_pat(display_name="test-pat")

        self.assertIsNotNone(result)
        self.assertEqual(result.display_name, "test-pat")
        self.assertEqual(result.token, "secret-token-value")
        self.assertEqual(result.authorization_id, "auth-id-123")
        self.assertEqual(pm.current_pat, result)

    def test_revoke_pat_no_managed(self):
        """Should return True if nothing to revoke."""
        pm = PatManager(organization="testorg")
        self.assertTrue(pm.revoke_pat())

    def test_revoke_pat_success(self):
        """Should revoke and clear the managed PAT."""
        pm = PatManager(organization="testorg")
        pm._managed_pat = ManagedPat(
            display_name="test", token="t", authorization_id="auth-1", valid_to="2026-01-01"
        )

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()

        with patch.object(pm, "_get_ado_bearer_token", return_value="fake-bearer"):
            with patch("httpx.delete", return_value=mock_response):
                result = pm.revoke_pat()

        self.assertTrue(result)
        self.assertIsNone(pm.current_pat)

    def test_revoke_pat_no_bearer(self):
        """Should return False if can't get bearer to revoke."""
        pm = PatManager(organization="testorg")
        pm._managed_pat = ManagedPat(
            display_name="test", token="t", authorization_id="auth-1", valid_to="2026-01-01"
        )
        with patch.object(pm, "_get_ado_bearer_token", return_value=None):
            result = pm.revoke_pat()
        self.assertFalse(result)
        self.assertIsNotNone(pm.current_pat)  # Not cleared

    def test_base_url(self):
        pm = PatManager(organization="myorg")
        self.assertIn("myorg", pm.base_url)


if __name__ == "__main__":
    unittest.main()
