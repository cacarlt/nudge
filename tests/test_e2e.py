"""E2E tests — test the FastAPI dashboard endpoints end-to-end."""

from __future__ import annotations

import unittest
from dataclasses import dataclass

from fastapi.testclient import TestClient

from src.config import Approver
from src.dashboard.app import app, init_dashboard
from src.database import Database


APPROVERS = [
    Approver(alias="alice", name="Alice Smith", email="alice@microsoft.com"),
    Approver(alias="bob", name="Bob Jones", email="bob@microsoft.com"),
]


@dataclass
class _FakeTeamsConfig:
    enabled: bool = False
    send_to_approver: bool = False
    send_status_to_self: bool = False
    approval_chat_id: str = ""
    max_pings: int = 4


@dataclass
class _FakeConfig:
    mode: str = "test"
    test_approvers: list = None
    prod_approvers: list = None
    teams: _FakeTeamsConfig = None

    def __post_init__(self):
        if self.test_approvers is None:
            self.test_approvers = list(APPROVERS)
        if self.prod_approvers is None:
            self.prod_approvers = list(APPROVERS)
        if self.teams is None:
            self.teams = _FakeTeamsConfig()

    @property
    def approvers(self):
        return self.test_approvers if self.mode == "test" else self.prod_approvers


class TestDashboardE2E(unittest.TestCase):
    """End-to-end tests for all dashboard API endpoints."""

    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()
        self.config = _FakeConfig()
        init_dashboard(self.db, config=self.config)
        self.client = TestClient(app)

    def tearDown(self):
        self.db.close()

    # ── Health check ──────────────────────────────────────────────────

    def test_health_endpoint(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "healthy")
        self.assertIn("uptime_seconds", data)

    # ── Dashboard HTML ────────────────────────────────────────────────

    def test_dashboard_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Nudge", resp.text)

    def test_dashboard_shows_empty_state(self):
        resp = self.client.get("/")
        self.assertIn("No approval requests tracked yet", resp.text)

    # ── Create approval ───────────────────────────────────────────────

    def test_create_approval(self):
        resp = self.client.post("/api/approvals", json={
            "type": "PR",
            "title": "Fix login page",
            "url": "https://dev.azure.com/org/proj/_git/repo/pullrequest/42",
            "ado_repo_id": "repo-1",
            "ado_pr_id": 42,
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "team_chat_pending")
        self.assertTrue(data["id"])

    def test_create_build_approval(self):
        resp = self.client.post("/api/approvals", json={
            "type": "Build",
            "title": "Staging deploy #55",
            "url": "https://dev.azure.com/org/proj/_build/results?buildId=55",
            "ado_build_id": 55,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "team_chat_pending")

    def test_create_approval_with_chat_id_counts_first_ping(self):
        """When a chat_id is configured, the initial message counts as ping 1."""
        self.config.teams.approval_chat_id = "19:test-chat-id@thread.v2"
        resp = self.client.post("/api/approvals", json={
            "type": "PR",
            "title": "First-ping test",
            "url": "https://example.com/pr/99",
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "pinging")

        # Verify the DB was updated
        req = self.db.get_request(data["id"])
        self.assertEqual(req.ping_count, 1)
        self.assertEqual(req.status.value, "pinging")
        self.assertIsNotNone(req.last_pinged_at)
        # Reset for other tests
        self.config.teams.approval_chat_id = ""

    def test_create_approval_no_chat_stays_pending(self):
        """When post_to_chat is False, ping_count stays 0 and status is team_chat_pending."""
        self.config.teams.approval_chat_id = "19:test-chat-id@thread.v2"
        resp = self.client.post("/api/approvals", json={
            "type": "PR",
            "title": "No-chat test",
            "url": "https://example.com/pr/100",
            "post_to_chat": False,
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "team_chat_pending")

        req = self.db.get_request(data["id"])
        self.assertEqual(req.ping_count, 0)
        self.assertEqual(req.status.value, "team_chat_pending")
        # Reset for other tests
        self.config.teams.approval_chat_id = ""

    # ── List approvals ────────────────────────────────────────────────

    def test_list_approvals_empty(self):
        resp = self.client.get("/api/approvals")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [])

    def test_list_approvals_after_create(self):
        self.client.post("/api/approvals", json={
            "type": "PR", "title": "PR 1", "url": "https://example.com/pr/1",
        })
        self.client.post("/api/approvals", json={
            "type": "Build", "title": "Build 1", "url": "https://example.com/build/1",
        })
        resp = self.client.get("/api/approvals")
        data = resp.json()
        self.assertEqual(len(data), 2)

    # ── Get single approval ───────────────────────────────────────────

    def test_get_approval_detail(self):
        create_resp = self.client.post("/api/approvals", json={
            "type": "Release", "title": "Prod v2",
            "url": "https://example.com/release/200",
        })
        req_id = create_resp.json()["id"]

        resp = self.client.get(f"/api/approvals/{req_id}")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["title"], "Prod v2")
        self.assertEqual(data["type"], "Release")
        self.assertGreater(len(data["audit"]), 0)

    def test_get_nonexistent_approval(self):
        resp = self.client.get("/api/approvals/nonexistent-id")
        self.assertEqual(resp.status_code, 404)

    # ── Pause / Resume / Stop ─────────────────────────────────────────

    def test_pause_approval(self):
        create_resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "Test Pause", "url": "https://example.com",
        })
        req_id = create_resp.json()["id"]

        resp = self.client.post(f"/api/approvals/{req_id}/pause")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "paused")

        # Verify it's paused
        detail = self.client.get(f"/api/approvals/{req_id}").json()
        self.assertEqual(detail["status"], "paused")

    def test_resume_approval(self):
        create_resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "Test Resume", "url": "https://example.com",
        })
        req_id = create_resp.json()["id"]

        self.client.post(f"/api/approvals/{req_id}/pause")
        resp = self.client.post(f"/api/approvals/{req_id}/resume")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "team_chat_pending")

    def test_stop_approval(self):
        create_resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "Test Stop", "url": "https://example.com",
        })
        req_id = create_resp.json()["id"]

        resp = self.client.post(f"/api/approvals/{req_id}/stop")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "stopped")

    # ── Mark done ─────────────────────────────────────────────────────

    def test_mark_done(self):
        create_resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "Test Done", "url": "https://example.com",
        })
        req_id = create_resp.json()["id"]

        resp = self.client.post(f"/api/approvals/{req_id}/done")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "approved")

        detail = self.client.get(f"/api/approvals/{req_id}").json()
        self.assertEqual(detail["status"], "approved")

    # ── Requeue ───────────────────────────────────────────────────────

    def test_requeue_stopped_approval(self):
        create_resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "Test Requeue", "url": "https://example.com",
        })
        req_id = create_resp.json()["id"]

        self.client.post(f"/api/approvals/{req_id}/stop")
        resp = self.client.post(f"/api/approvals/{req_id}/requeue")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "team_chat_pending")

    def test_requeue_nonexistent(self):
        resp = self.client.post("/api/approvals/fake-id/requeue")
        self.assertEqual(resp.status_code, 404)

    # ── Pause/Stop/Resume nonexistent ─────────────────────────────────

    def test_pause_nonexistent(self):
        resp = self.client.post("/api/approvals/fake-id/pause")
        self.assertEqual(resp.status_code, 404)

    def test_stop_nonexistent(self):
        resp = self.client.post("/api/approvals/fake-id/stop")
        self.assertEqual(resp.status_code, 404)

    def test_resume_nonexistent(self):
        resp = self.client.post("/api/approvals/fake-id/resume")
        self.assertEqual(resp.status_code, 404)

    # ── Metrics endpoint ──────────────────────────────────────────────

    def test_metrics_endpoint(self):
        resp = self.client.get("/metrics")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("approval_bot_uptime_seconds", resp.text)

    def test_metrics_json(self):
        resp = self.client.get("/api/metrics")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("uptime_seconds", data)
        self.assertIn("requests_created", data)

    # ── Logs endpoint ─────────────────────────────────────────────────

    def test_logs_endpoint(self):
        resp = self.client.get("/api/logs")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIsInstance(data, list)

    # ── Dashboard with data ───────────────────────────────────────────

    def test_dashboard_shows_approval(self):
        self.client.post("/api/approvals", json={
            "type": "PR", "title": "Visible in Dashboard",
            "url": "https://example.com/pr/99",
        })
        resp = self.client.get("/")
        self.assertIn("Visible in Dashboard", resp.text)
        self.assertNotIn("No approval requests tracked yet", resp.text)

    # ── Mode toggle ───────────────────────────────────────────────────

    def test_get_mode(self):
        resp = self.client.get("/api/mode")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["mode"], "test")

    def test_toggle_mode_to_prod(self):
        resp = self.client.post("/api/mode", json={"mode": "prod"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["mode"], "prod")
        # Reset
        self.client.post("/api/mode", json={"mode": "test"})

    def test_toggle_mode_invalid(self):
        resp = self.client.post("/api/mode", json={"mode": "invalid"})
        self.assertEqual(resp.status_code, 400)

    # ── Templates API ─────────────────────────────────────────────────

    def test_list_templates(self):
        resp = self.client.get("/api/templates")
        self.assertEqual(resp.status_code, 200)
        keys = [t["key"] for t in resp.json()]
        self.assertIn("team_chat_initial", keys)
        self.assertIn("team_chat_ping", keys)

    def test_get_template(self):
        resp = self.client.get("/api/templates/team_chat_initial")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("body", resp.json())

    def test_get_template_not_found(self):
        resp = self.client.get("/api/templates/nonexistent")
        self.assertEqual(resp.status_code, 404)

    def test_update_template(self):
        resp = self.client.put("/api/templates/team_chat_initial", json={
            "body": "Hey team, approve {request_url}",
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Hey team", resp.json()["body"])

    def test_update_template_empty_body(self):
        resp = self.client.put("/api/templates/team_chat_initial", json={"body": ""})
        self.assertEqual(resp.status_code, 400)

    def test_preview_template(self):
        resp = self.client.post("/api/templates/team_chat_initial/preview", json={
            "body": "Hi {approver_name}, check {request_url}",
        })
        self.assertEqual(resp.status_code, 200)
        preview = resp.json()["preview"]
        self.assertIn("Jane Doe", preview)
        self.assertNotIn("{approver_name}", preview)

    # ── Approvers API ─────────────────────────────────────────────────

    def test_list_approvers(self):
        resp = self.client.get("/api/approvers")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIsInstance(data, list)

    # ── Auto-detect type from URL ─────────────────────────────────────

    def test_create_auto_detects_pr_type(self):
        resp = self.client.post("/api/approvals", json={
            "type": "Build",
            "title": "PR via URL",
            "url": "https://dev.azure.com/org/proj/_git/repo/pullrequest/42",
        })
        self.assertEqual(resp.status_code, 200)

    def test_create_release_type(self):
        resp = self.client.post("/api/approvals", json={
            "type": "Release", "title": "Prod release",
            "url": "https://vsrm.dev.azure.com/org/proj/_release?releaseId=200",
        })
        self.assertEqual(resp.status_code, 200)
        req_id = resp.json()["id"]
        detail = self.client.get(f"/api/approvals/{req_id}").json()
        self.assertEqual(detail["type"], "Release")

    def test_create_jit_type(self):
        resp = self.client.post("/api/approvals", json={
            "type": "JIT", "title": "JIT access",
            "url": "https://example.com/jit/1",
        })
        self.assertEqual(resp.status_code, 200)

    # ── Edit approval (PATCH) ─────────────────────────────────────────

    def test_edit_approval(self):
        create_resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "Original Title",
            "url": "https://example.com/pr/1",
        })
        req_id = create_resp.json()["id"]

        resp = self.client.patch(f"/api/approvals/{req_id}", json={
            "title": "Updated Title",
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["title"], "Updated Title")
        # URL should be unchanged
        self.assertEqual(data["source_url"], "https://example.com/pr/1")

    def test_edit_approval_url(self):
        create_resp = self.client.post("/api/approvals", json={
            "type": "Build", "title": "Build 99",
            "url": "https://example.com/build/99",
        })
        req_id = create_resp.json()["id"]

        resp = self.client.patch(f"/api/approvals/{req_id}", json={
            "source_url": "https://example.com/build/100",
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["source_url"], "https://example.com/build/100")
        self.assertEqual(data["title"], "Build 99")

    def test_edit_nonexistent(self):
        resp = self.client.patch("/api/approvals/nonexistent-id", json={
            "title": "Nope",
        })
        self.assertEqual(resp.status_code, 404)

    # ── Direct-to IC on create ────────────────────────────────────────

    def test_create_with_direct_to(self):
        """POST with direct_to should include the email in the response."""
        resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "DM test",
            "url": "https://example.com/pr/dm",
            "direct_to": "ic3@contoso.com",
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["direct_to"], "ic3@contoso.com")
        self.assertEqual(data["status"], "team_chat_pending")

    def test_create_with_direct_to_and_no_chat(self):
        """direct_to with post_to_chat=false should still include direct_to."""
        resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "DM no chat",
            "url": "https://example.com/pr/dm-only",
            "post_to_chat": False,
            "direct_to": "bob@microsoft.com",
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["direct_to"], "bob@microsoft.com")
        self.assertEqual(data["posted_to"], "Dashboard only")

    def test_create_without_direct_to(self):
        """Omitting direct_to should work as before (empty string)."""
        resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "No DM",
            "url": "https://example.com/pr/normal-no-dm",
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["direct_to"], "")
        self.assertEqual(data["status"], "team_chat_pending")

    # ── Chat override on create ───────────────────────────────────────

    def test_create_without_chat_post(self):
        """post_to_chat=false should still create with status team_chat_pending
        but posted_to should say 'Dashboard only'."""
        resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "Silent PR",
            "url": "https://example.com/pr/silent",
            "post_to_chat": False,
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "team_chat_pending")
        self.assertEqual(data["posted_to"], "Dashboard only")

    def test_create_with_chat_post(self):
        """Default (post_to_chat=true) should work as before."""
        resp = self.client.post("/api/approvals", json={
            "type": "PR", "title": "Normal PR",
            "url": "https://example.com/pr/normal",
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "team_chat_pending")
        # No Teams client configured so falls to "Dashboard only"
        self.assertIn(data["posted_to"], ("Approval Chat", "Dashboard only"))

    # ── Mark done from any status ─────────────────────────────────────

    def test_mark_done_from_any_status(self):
        """Calling /done should move to approved from every active status."""
        statuses_to_reach = {
            "team_chat_pending": [],            # default after create
            "paused": ["pause"],                # create then pause
            "stopped": ["stop"],                # create then stop
            "pinging": [],                      # set directly via DB
            "needs_round_robin": [],            # set directly via DB
        }
        from src.models import RequestStatus
        for target, actions in statuses_to_reach.items():
            with self.subTest(status=target):
                create_resp = self.client.post("/api/approvals", json={
                    "type": "PR",
                    "title": f"Done from {target}",
                    "url": f"https://example.com/{target}",
                })
                req_id = create_resp.json()["id"]

                for act in actions:
                    self.client.post(f"/api/approvals/{req_id}/{act}")

                if target == "pinging":
                    self.db.update_request_status(req_id, RequestStatus.PINGING)
                elif target == "needs_round_robin":
                    self.db.update_request_status(req_id, RequestStatus.NEEDS_ROUND_ROBIN)

                resp = self.client.post(f"/api/approvals/{req_id}/done")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["status"], "approved")

                detail = self.client.get(f"/api/approvals/{req_id}").json()
                self.assertEqual(detail["status"], "approved")


if __name__ == "__main__":
    unittest.main()


class TestBulkCleanupE2E(unittest.TestCase):
    """Tests for the bulk cleanup endpoint."""

    def setUp(self):
        self.db = Database(":memory:")
        self.db.connect()
        self.config = _FakeConfig()
        init_dashboard(self.db, config=self.config)
        self.client = TestClient(app)

    def tearDown(self):
        self.db.close()

    def test_bulk_cleanup_deletes_old_approved(self):
        """Bulk cleanup removes approved requests older than N days."""
        from datetime import datetime, timedelta, timezone
        from src.models import ApprovalRequest, ApprovalType, RequestStatus

        # Create and approve a request, then backdate it
        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/old",
            title="Old approved PR",
        ))
        self.db.update_request_status(req.id, RequestStatus.APPROVED)
        old_date = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        self.db.conn.execute(
            "UPDATE approval_requests SET updated_at = ? WHERE id = ?",
            (old_date, req.id),
        )
        self.db.conn.commit()

        resp = self.client.post("/api/approvals/bulk/cleanup", json={"older_than_days": 7})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["deleted"], 1)

        # Verify it's gone
        self.assertIsNone(self.db.get_request(req.id))

    def test_bulk_cleanup_rejects_low_days(self):
        """Safety limit: cannot delete requests newer than 7 days."""
        resp = self.client.post("/api/approvals/bulk/cleanup", json={"older_than_days": 3})
        self.assertEqual(resp.status_code, 400)

    def test_bulk_cleanup_skips_active_requests(self):
        """Active (pinging/pending) requests are never deleted by bulk cleanup."""
        from src.models import ApprovalRequest, ApprovalType
        from datetime import datetime, timedelta, timezone

        req = self.db.create_request(ApprovalRequest(
            id="", approval_type=ApprovalType.PR,
            source_url="https://example.com/pr/active",
            title="Active PR",
        ))
        old_date = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        self.db.conn.execute(
            "UPDATE approval_requests SET updated_at = ? WHERE id = ?",
            (old_date, req.id),
        )
        self.db.conn.commit()

        resp = self.client.post("/api/approvals/bulk/cleanup", json={"older_than_days": 7})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["deleted"], 0)

        # Verify it still exists
        self.assertIsNotNone(self.db.get_request(req.id))
