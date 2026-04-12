"""Unit tests for config loading and mode switching."""

from __future__ import annotations

import os
import tempfile
import unittest

import yaml

from src.config import Approver, AppConfig, load_config


class TestConfigLoading(unittest.TestCase):
    """Test YAML config parsing and defaults."""

    def _write_config(self, data: dict) -> str:
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False)
        yaml.dump(data, f)
        f.close()
        return f.name

    def setUp(self):
        os.environ["ADO_PAT"] = "test-pat"

    def tearDown(self):
        os.environ.pop("ADO_PAT", None)

    def test_minimal_config(self):
        path = self._write_config({"ado": {"organization": "org", "project": "proj"}})
        config = load_config(path)
        self.assertEqual(config.ado.organization, "org")
        self.assertEqual(config.ado.pat, "test-pat")
        self.assertEqual(config.round_robin.timeout_minutes, 60)
        self.assertEqual(config.dashboard.port, 51032)
        os.unlink(path)

    def test_mode_defaults_to_test(self):
        path = self._write_config({"ado": {"organization": "o", "project": "p"}})
        config = load_config(path)
        self.assertEqual(config.mode, "test")
        os.unlink(path)

    def test_test_and_prod_approvers(self):
        path = self._write_config({
            "ado": {"organization": "o", "project": "p"},
            "mode": "test",
            "test_approvers": [{"alias": "me", "name": "Me", "email": "me@m.com"}],
            "prod_approvers": [
                {"alias": "a", "name": "A", "email": "a@m.com"},
                {"alias": "b", "name": "B", "email": "b@m.com"},
            ],
        })
        config = load_config(path)
        self.assertEqual(len(config.test_approvers), 1)
        self.assertEqual(len(config.prod_approvers), 2)
        # In test mode, approvers property returns test list
        self.assertEqual(len(config.approvers), 1)
        self.assertEqual(config.approvers[0].alias, "me")
        os.unlink(path)

    def test_mode_switch_changes_approvers(self):
        path = self._write_config({
            "ado": {"organization": "o", "project": "p"},
            "mode": "test",
            "test_approvers": [{"alias": "me", "name": "Me", "email": "me@m.com"}],
            "prod_approvers": [{"alias": "ic1", "name": "IC1", "email": "ic1@m.com"}],
        })
        config = load_config(path)
        self.assertEqual(config.approvers[0].alias, "me")
        config.mode = "prod"
        self.assertEqual(config.approvers[0].alias, "ic1")
        os.unlink(path)

    def test_backwards_compat_approvers_key(self):
        """Old 'approvers' key should be treated as prod_approvers."""
        path = self._write_config({
            "ado": {"organization": "o", "project": "p"},
            "approvers": [{"alias": "old", "name": "Old", "email": "old@m.com"}],
        })
        config = load_config(path)
        self.assertEqual(len(config.prod_approvers), 1)
        self.assertEqual(config.prod_approvers[0].alias, "old")
        os.unlink(path)

    def test_teams_config(self):
        path = self._write_config({
            "ado": {"organization": "o", "project": "p"},
            "teams": {
                "enabled": True,
                "send_to_approver": False,
                "approval_chat_id": "19:abc123@thread.v2",
                "max_pings": 6,
            },
        })
        config = load_config(path)
        self.assertTrue(config.teams.enabled)
        self.assertFalse(config.teams.send_to_approver)
        self.assertEqual(config.teams.approval_chat_id, "19:abc123@thread.v2")
        self.assertEqual(config.teams.max_pings, 6)
        os.unlink(path)

    def test_round_robin_config(self):
        path = self._write_config({
            "ado": {"organization": "o", "project": "p"},
            "round_robin": {"timeout_minutes": 30, "poll_interval_seconds": 60},
        })
        config = load_config(path)
        self.assertEqual(config.round_robin.timeout_minutes, 30)
        self.assertEqual(config.round_robin.poll_interval_seconds, 60)
        os.unlink(path)

    def test_missing_config_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            load_config("/nonexistent/path.yaml")

    def test_ado_pat_optional(self):
        """ADO_PAT being empty should not crash."""
        os.environ["ADO_PAT"] = ""
        path = self._write_config({"ado": {"organization": "o", "project": "p"}})
        config = load_config(path)
        self.assertEqual(config.ado.pat, "")
        os.unlink(path)


if __name__ == "__main__":
    unittest.main()
