"""Main entry point — starts the approval bot with dashboard and scheduler."""

from __future__ import annotations

import logging
import os
import sys

import httpx
import uvicorn

from .config import load_config
from .dashboard.app import app, init_dashboard
from .database import Database
from .metrics import setup_structured_logging
from .scheduler import ApprovalScheduler
from .teams_client import TeamsClient
from .ado_client import AdoClient
from .approval_monitor import ApprovalMonitor
from .jit_client import StubJitClient

setup_structured_logging(level=logging.INFO)
logger = logging.getLogger(__name__)


def _startup_checks(config, db: Database, teams: TeamsClient | None) -> bool:
    """Run pre-flight checks before serving. Returns True if all pass."""
    checks_passed = True

    # 1. Config loaded
    logger.info("[startup] Config loaded OK")

    # 2. DB writable
    try:
        db.conn.execute("SELECT 1").fetchone()
        logger.info("[startup] Database OK")
    except Exception as e:
        logger.error(f"[startup] Database FAILED: {e}")
        checks_passed = False

    # 3. Approval chat ID configured
    if config.teams.approval_chat_id:
        logger.info(f"[startup] Approval chat: {config.teams.approval_chat_id}")
    else:
        logger.warning("[startup] No approval_chat_id — messages won't post to team chat")

    # 4. Relay server reachable
    if teams and teams.use_relay:
        try:
            resp = httpx.get(f"{teams.RELAY_BASE}/relay/health", timeout=5)
            data = resp.json()
            if data.get("status") == "ok":
                logger.info(f"[startup] Relay server OK (agency copilot available)")
            else:
                logger.warning(f"[startup] Relay running but 'agency' CLI not found on PATH")
        except Exception as e:
            logger.warning(f"[startup] Relay server not reachable at {teams.RELAY_BASE} — Teams messaging will fail")
            logger.warning(f"[startup] Start relay: python relay_server.py")

    # 5. Approvers configured
    count = len(config.approvers)
    if count > 0:
        logger.info(f"[startup] {count} approvers configured ({config.mode} mode)")
    else:
        logger.warning("[startup] No approvers configured for current mode")

    # 6. Templates seeded
    templates = db.list_templates()
    logger.info(f"[startup] {len(templates)} message templates loaded")

    return checks_passed


def main() -> None:
    logger.info("=" * 50)
    logger.info("Nudge starting up...")
    logger.info("=" * 50)

    # Load config
    try:
        config = load_config()
    except (FileNotFoundError, ValueError) as e:
        logger.error(str(e))
        sys.exit(1)

    # Initialize DB
    db_path = os.getenv("DB_PATH", "approvals.db")
    db = Database(db_path)
    db.connect()

    # Teams client via relay (copilot -p on host)
    teams: TeamsClient | None = None
    if config.teams.enabled:
        teams = TeamsClient(use_relay=True)

    # Run startup checks
    logger.info("--- Pre-flight checks ---")
    _startup_checks(config, db, teams)
    logger.info("--- Checks complete ---")

    # Initialize dashboard
    init_dashboard(db, config=config, teams=teams)

    # Set up approval monitor (ADO polling for approvals + PR comments)
    monitor = None
    if config.ado.pat and config.ado.organization:
        ado_client = AdoClient(
            organization=config.ado.organization,
            project=config.ado.project,
            pat=config.ado.pat,
        )
        jit_client = StubJitClient()
        monitor = ApprovalMonitor(db=db, ado_client=ado_client, jit_client=jit_client)
        logger.info("[startup] Approval monitor enabled (ADO polling)")
    else:
        logger.info("[startup] Approval monitor disabled (no ADO PAT or org configured)")

    # Start scheduler
    scheduler = ApprovalScheduler(config=config, db=db, teams=teams, monitor=monitor)
    scheduler.start()
    logger.info(
        f"Scheduler: ping check every {config.round_robin.escalation_check_seconds}s, "
        f"max {config.teams.max_pings} pings, daily reminders"
    )

    # Run the web server
    logger.info(f"Dashboard: http://{config.dashboard.host}:{config.dashboard.port}")
    uvicorn.run(
        app,
        host=config.dashboard.host,
        port=config.dashboard.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
