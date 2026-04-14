"""Configuration loader — reads config.yaml and environment variables."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

import yaml
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

CONFIG_PATH = os.getenv("CONFIG_PATH", "config.yaml")


@dataclass
class Approver:
    alias: str
    name: str
    email: str


@dataclass
class AdoConfig:
    organization: str
    project: str
    pat: str


@dataclass
class RoundRobinConfig:
    timeout_minutes: int = 60
    poll_interval_seconds: int = 120
    escalation_check_seconds: int = 60


@dataclass
class DashboardConfig:
    host: str = "127.0.0.1"
    port: int = 51032


@dataclass
class NotificationConfig:
    enabled: bool = True
    on_approved: bool = True
    on_escalation: bool = True
    on_timeout: bool = True


@dataclass
class TeamsConfig:
    enabled: bool = True
    send_to_approver: bool = True
    send_status_to_self: bool = True
    approval_chat_id: str = ""  # Hardcoded Teams chat ID for the approval group chat
    max_pings: int = 4          # Number of follow-up pings before switching to daily reminders


@dataclass
class AppConfig:
    ado: AdoConfig
    round_robin: RoundRobinConfig
    dashboard: DashboardConfig
    notifications: NotificationConfig
    teams: TeamsConfig
    mode: str = "test"  # "test" or "prod"
    test_approvers: List[Approver] = field(default_factory=list)
    prod_approvers: List[Approver] = field(default_factory=list)

    @property
    def approvers(self) -> List[Approver]:
        """Return the active approver list based on current mode."""
        return self.test_approvers if self.mode == "test" else self.prod_approvers


def _parse_approvers_from_env(env_val: str) -> List[Approver]:
    """Parse approvers from env var format: 'alias:Name:email,alias:Name:email'"""
    approvers = []
    for entry in env_val.split(","):
        parts = entry.strip().split(":")
        if len(parts) >= 3:
            approvers.append(Approver(alias=parts[0], name=parts[1], email=parts[2]))
    return approvers


def load_config(path: str | None = None) -> AppConfig:
    """Load configuration from YAML file and environment variables."""
    config_path = Path(path or CONFIG_PATH)

    if not config_path.exists():
        raise FileNotFoundError(
            f"Config file not found: {config_path}\n"
            "Copy config.example.yaml to config.yaml and fill in your details."
        )

    with open(config_path, "r") as f:
        raw = yaml.safe_load(f)

    pat = os.getenv("ADO_PAT", "")
    # PAT is optional — will be auto-created at startup if not provided

    ado_raw = raw.get("ado", {})
    ado = AdoConfig(
        organization=ado_raw.get("organization", ""),
        project=ado_raw.get("project", ""),
        pat=pat,
    )

    rr_raw = raw.get("round_robin", {})
    timeout_minutes = rr_raw.get("timeout_minutes", 60)
    escalation_check_seconds = rr_raw.get("escalation_check_seconds", 60)
    poll_interval_seconds = rr_raw.get("poll_interval_seconds", 120)

    if timeout_minutes < 1:
        logger.warning(f"timeout_minutes={timeout_minutes} is too low, clamping to 1")
        timeout_minutes = max(1, timeout_minutes)
    if escalation_check_seconds > timeout_minutes * 60:
        logger.warning(
            f"escalation_check_seconds ({escalation_check_seconds}s) exceeds "
            f"timeout_minutes ({timeout_minutes}m = {timeout_minutes * 60}s) — "
            f"escalation may never trigger"
        )

    round_robin = RoundRobinConfig(
        timeout_minutes=timeout_minutes,
        poll_interval_seconds=poll_interval_seconds,
        escalation_check_seconds=escalation_check_seconds,
    )

    dash_raw = raw.get("dashboard", {})
    dashboard = DashboardConfig(
        host=dash_raw.get("host", "127.0.0.1"),
        port=dash_raw.get("port", 51032),
    )

    notif_raw = raw.get("notifications", {})
    notifications = NotificationConfig(
        enabled=notif_raw.get("enabled", True),
        on_approved=notif_raw.get("on_approved", True),
        on_escalation=notif_raw.get("on_escalation", True),
        on_timeout=notif_raw.get("on_timeout", True),
    )

    teams_raw = raw.get("teams", {})
    max_pings_raw = teams_raw.get("max_pings", 4)
    max_pings = max(1, min(max_pings_raw, 10))
    if max_pings != max_pings_raw:
        logger.warning(f"max_pings clamped to {max_pings} (was {max_pings_raw}, valid range: 1-10)")
    teams = TeamsConfig(
        enabled=teams_raw.get("enabled", True),
        send_to_approver=teams_raw.get("send_to_approver", True),
        send_status_to_self=teams_raw.get("send_status_to_self", True),
        approval_chat_id=os.getenv("APPROVAL_CHAT_ID", teams_raw.get("approval_chat_id", "")),
        max_pings=max_pings,
    )

    mode = os.getenv("NUDGE_MODE", raw.get("mode", "test"))

    def _parse_approvers(raw_list: list) -> List[Approver]:
        return [
            Approver(
                alias=a.get("alias", ""),
                name=a.get("name", ""),
                email=a.get("email", ""),
            )
            for a in (raw_list or [])
        ]

    # Test approvers from env (comma-separated: "alias:name:email,alias:name:email")
    # or fall back to YAML
    test_approvers_env = os.getenv("TEST_APPROVERS", "")
    if test_approvers_env:
        test_approvers = _parse_approvers_from_env(test_approvers_env)
    else:
        test_approvers = _parse_approvers(raw.get("test_approvers", []))

    # Prod approvers from env or YAML
    prod_approvers_env = os.getenv("PROD_APPROVERS", "")
    if prod_approvers_env:
        prod_approvers = _parse_approvers_from_env(prod_approvers_env)
    else:
        prod_approvers = _parse_approvers(raw.get("prod_approvers", []))

    # Backwards compat: old "approvers" key treated as prod
    if not prod_approvers and raw.get("approvers"):
        prod_approvers = _parse_approvers(raw.get("approvers", []))

    return AppConfig(
        ado=ado,
        round_robin=round_robin,
        dashboard=dashboard,
        notifications=notifications,
        teams=teams,
        mode=mode,
        test_approvers=test_approvers,
        prod_approvers=prod_approvers,
    )
