"""Scheduler — periodic jobs for the approval bot's group-chat-only flow.

Flow:
1. New request → post to approval chat → status: team_chat_pending
2. Every escalation_check_seconds → if timeout passed, send follow-up ping
3. After max_pings (default 4) → status: needs_round_robin, notify self
4. Daily reminder to self until marked done
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from apscheduler.schedulers.background import BackgroundScheduler

if TYPE_CHECKING:
    from .ado_client import AdoClient
    from .approval_monitor import ApprovalMonitor
    from .config import AppConfig
    from .database import Database
    from .jit_client import BaseJitClient
    from .teams_client import TeamsClient

from .metrics import metrics as _metrics

logger = logging.getLogger(__name__)


class ApprovalScheduler:
    def __init__(
        self,
        config: "AppConfig",
        db: "Database",
        teams: "TeamsClient | None" = None,
        monitor: "ApprovalMonitor | None" = None,
    ):
        self.config = config
        self.db = db
        self.teams = teams
        self.monitor = monitor
        self.scheduler = BackgroundScheduler()

    def start(self) -> None:
        rr = self.config.round_robin

        # Check for ping escalations
        self.scheduler.add_job(
            self._check_pings,
            "interval",
            seconds=rr.escalation_check_seconds,
            id="check_pings",
            name="Check ping escalation",
        )

        # Daily reminder check (every hour, sends max once per day)
        self.scheduler.add_job(
            self._check_daily_reminders,
            "interval",
            hours=1,
            id="daily_reminders",
            name="Daily reminder check",
        )

        # Approval monitor — polls ADO for approvals and new PR comments
        if self.monitor:
            self.scheduler.add_job(
                self._check_approvals,
                "interval",
                seconds=rr.poll_interval_seconds,
                id="check_approvals",
                name="Check ADO approvals & PR comments",
            )

        self.scheduler.start()
        logger.info(
            f"Scheduler started — ping check every {rr.escalation_check_seconds}s, "
            f"daily reminders every 1h"
        )

    def stop(self) -> None:
        self.scheduler.shutdown(wait=False)

    def _check_pings(self) -> None:
        """Check active requests and send follow-up pings if timeout elapsed."""
        try:
            from .models import RequestStatus

            active = self.db.list_active_requests()
            max_pings = self.config.teams.max_pings
            timeout = timedelta(minutes=self.config.round_robin.timeout_minutes)

            for req in active:
                if req.status == RequestStatus.PAUSED:
                    continue

                # Determine time since last activity
                last_activity = req.last_pinged_at or req.created_at
                if not last_activity:
                    continue
                elapsed = datetime.now(timezone.utc) - last_activity

                if elapsed < timeout:
                    continue

                # Time to ping or escalate
                if req.ping_count >= max_pings:
                    # All pings exhausted → notify self, switch to daily reminders
                    self.db.update_request_status(req.id, RequestStatus.NEEDS_ROUND_ROBIN)
                    self._notify_self_needs_round_robin(req)
                    logger.info(f"[{req.id[:8]}] All {max_pings} pings exhausted for '{req.title}' — needs round-robin")
                else:
                    # Send follow-up ping in team chat
                    new_count = self.db.increment_ping(req.id)
                    self._send_ping(req, new_count, max_pings)
                    _metrics.inc("pings_sent")
                    logger.info(f"[{req.id[:8]}] Ping {new_count}/{max_pings} for '{req.title}'")

        except Exception as e:
            logger.error(f"Error in check_pings: {e}")

    def _check_daily_reminders(self) -> None:
        """Send daily self-reminders for requests stuck in needs_round_robin."""
        try:
            requests = self.db.list_needs_reminder()
            now = datetime.now(timezone.utc)

            for req in requests:
                # Only remind once per calendar day (UTC)
                if req.last_reminder_at:
                    if req.last_reminder_at.date() == now.date():
                        continue

                self._send_daily_reminder(req)
                self.db.update_last_reminder(req.id)
                _metrics.inc("daily_reminders_sent")
                logger.info(f"[{req.id[:8]}] Daily reminder sent for '{req.title}'")

        except Exception as e:
            logger.error(f"Error in daily_reminders: {e}")

    def _send_ping(self, req, ping_count: int, max_pings: int) -> None:
        if not self.teams:
            return
        message = self.db.render_template(
            "team_chat_ping",
            request_title=req.title,
            request_url=req.source_url,
            ping_count=str(ping_count),
            max_pings=str(max_pings),
        )
        chat_id = self.config.teams.approval_chat_id
        if chat_id:
            self.teams.send_dm(chat_id, message)

    def _notify_self_needs_round_robin(self, req) -> None:
        if not self.teams:
            return
        message = self.db.render_template(
            "self_needs_round_robin",
            request_title=req.title,
            request_url=req.source_url,
            max_pings=str(self.config.teams.max_pings),
        )
        self.teams.send_self_note(message)

    def _send_daily_reminder(self, req) -> None:
        if not self.teams:
            return
        message = self.db.render_template(
            "self_daily_reminder",
            request_title=req.title,
            request_url=req.source_url,
        )
        self.teams.send_self_note(message)

    def _check_approvals(self) -> None:
        """Poll ADO for auto-approvals and new PR comments, then notify."""
        if not self.monitor:
            return
        try:
            result = self.monitor.poll()

            for req in result.newly_approved:
                self._notify_auto_approved(req)

            for req, new_count in result.new_comments:
                self._notify_new_comments(req, new_count)

        except Exception as e:
            logger.error(f"Error in check_approvals: {e}")

    def _notify_auto_approved(self, req) -> None:
        if not self.teams:
            return
        # Fetch the approval details from the ADO result
        approved_by = "ADO"
        if req.approval_type.value == "PR" and req.ado_repo_id and req.ado_pr_id:
            result = self.monitor.ado.check_pr_approval(req.ado_repo_id, req.ado_pr_id)
            if result.approved_by:
                approved_by = result.approved_by
        message = self.db.render_template(
            "approval_complete",
            request_title=req.title,
            approved_by=approved_by,
            request_url=req.source_url,
        )
        self.teams.send_self_note(message)
        logger.info(f"Notification sent: '{req.title}' approved by {approved_by}")

    def _notify_new_comments(self, req, new_count: int) -> None:
        if not self.teams:
            return
        message = self.db.render_template(
            "pr_new_comments",
            request_title=req.title,
            request_url=req.source_url,
            new_count=str(new_count),
        )
        self.teams.send_self_note(message)
        logger.info(f"Notification sent: {new_count} new comment(s) on '{req.title}'")
