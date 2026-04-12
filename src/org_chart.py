"""Org chart client — fetches direct reports from Microsoft Graph.

Uses the /users/{manager}/directReports endpoint to dynamically discover
ICs under a specified manager. Caches results and refreshes weekly.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from threading import Lock
from typing import List, Optional

import httpx

from .config import Approver

logger = logging.getLogger(__name__)


@dataclass
class OrgRefreshResult:
    approvers: List[Approver]
    manager_name: str = ""
    last_refreshed: float = 0.0
    error: str = ""


class OrgChartClient:
    """
    Fetches direct reports for a manager from Microsoft Graph.

    GET /users/{manager_email}/directReports
    Returns user objects with displayName, mail, mailNickname (alias).

    Results are cached for `refresh_interval_seconds` (default: 7 days).
    """

    GRAPH_BASE = "https://graph.microsoft.com/v1.0"
    DEFAULT_REFRESH_INTERVAL = 7 * 24 * 3600  # 1 week

    def __init__(
        self,
        manager_email: str,
        access_token: str = "",
        refresh_interval_seconds: int = DEFAULT_REFRESH_INTERVAL,
    ):
        self.manager_email = manager_email
        self.access_token = access_token
        self.refresh_interval = refresh_interval_seconds
        self._lock = Lock()
        self._cached_approvers: List[Approver] = []
        self._manager_name: str = ""
        self._last_refreshed: float = 0.0
        self._last_error: str = ""

    @property
    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

    def get_approvers(self) -> List[Approver]:
        """Return cached direct reports, refreshing if stale."""
        self._refresh_if_needed()
        with self._lock:
            return list(self._cached_approvers)

    def get_status(self) -> OrgRefreshResult:
        """Return current state including any errors."""
        with self._lock:
            return OrgRefreshResult(
                approvers=list(self._cached_approvers),
                manager_name=self._manager_name,
                last_refreshed=self._last_refreshed,
                error=self._last_error,
            )

    def force_refresh(self) -> OrgRefreshResult:
        """Force an immediate refresh from Graph API."""
        self._fetch_direct_reports()
        return self.get_status()

    def _refresh_if_needed(self) -> None:
        now = time.monotonic()
        with self._lock:
            if self._cached_approvers and (now - self._last_refreshed) < self.refresh_interval:
                return
        self._fetch_direct_reports()

    def _fetch_direct_reports(self) -> None:
        """Fetch direct reports from Microsoft Graph."""
        if not self.access_token:
            logger.warning("No Graph access token — cannot fetch org chart")
            with self._lock:
                self._last_error = "No GRAPH_ACCESS_TOKEN configured"
            return

        try:
            # Get manager display name
            manager_resp = httpx.get(
                f"{self.GRAPH_BASE}/users/{self.manager_email}",
                headers=self._headers,
                params={"$select": "displayName"},
                timeout=30,
            )
            manager_resp.raise_for_status()
            manager_name = manager_resp.json().get("displayName", self.manager_email)

            # Get direct reports
            resp = httpx.get(
                f"{self.GRAPH_BASE}/users/{self.manager_email}/directReports",
                headers=self._headers,
                params={"$select": "displayName,mail,mailNickname,jobTitle"},
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()

            approvers: List[Approver] = []
            for person in data.get("value", []):
                email = person.get("mail", "")
                name = person.get("displayName", "")
                alias = person.get("mailNickname", "")
                if email and name:
                    approvers.append(Approver(alias=alias, name=name, email=email))

            approvers.sort(key=lambda a: a.name)

            with self._lock:
                self._cached_approvers = approvers
                self._manager_name = manager_name
                self._last_refreshed = time.monotonic()
                self._last_error = ""

            logger.info(
                f"Org chart refreshed: {len(approvers)} ICs under "
                f"{manager_name} ({self.manager_email})"
            )

        except Exception as e:
            logger.error(f"Org chart fetch failed for {self.manager_email}: {e}")
            with self._lock:
                self._last_error = str(e)
            # Keep stale data if we have it — better than nothing
