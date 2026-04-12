"""Presence checker — queries Teams/Graph API for IC availability status.

Caches presence state per-approver for 1 hour. Only Online and Away ICs
are included in the round-robin rotation. OOF and Offline ICs are skipped.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from threading import Lock
from typing import Dict, List, Optional

import httpx

from .config import Approver

logger = logging.getLogger(__name__)

# Presence values from Microsoft Graph
# https://learn.microsoft.com/en-us/graph/api/presence-get
AVAILABLE_STATUSES = {"Available", "Busy", "DoNotDisturb", "BeRightBack", "Away"}
UNAVAILABLE_STATUSES = {"Offline", "OffWork", "OutOfOffice", "PresenceUnknown"}


@dataclass
class PresenceInfo:
    alias: str
    name: str
    email: str
    availability: str = "Unknown"  # Available, Away, Busy, Offline, OutOfOffice, etc.
    activity: str = "Unknown"
    is_available_for_approval: bool = True
    last_checked: float = 0.0  # monotonic timestamp


class PresenceChecker:
    """
    Checks and caches Teams presence for all approvers.

    Uses Microsoft Graph /communications/getPresencesByUserId endpoint
    for batch presence lookups. Caches results for `cache_ttl_seconds`.
    """

    GRAPH_BASE = "https://graph.microsoft.com/v1.0"
    DEFAULT_CACHE_TTL = 3600  # 1 hour

    def __init__(
        self,
        approvers: List[Approver],
        access_token: str = "",
        token_provider: object = None,
        cache_ttl_seconds: int = DEFAULT_CACHE_TTL,
    ):
        self.approvers = approvers
        self._static_token = access_token
        self._token_provider = token_provider
        self.cache_ttl = cache_ttl_seconds
        self._lock = Lock()
        self._cache: Dict[str, PresenceInfo] = {}

        # Initialize cache with all approvers as "Unknown"
        for a in approvers:
            self._cache[a.email] = PresenceInfo(
                alias=a.alias, name=a.name, email=a.email,
            )

    @property
    def access_token(self) -> str:
        if self._token_provider and hasattr(self._token_provider, "get_token"):
            return self._token_provider.get_token()
        return self._static_token

    @property
    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

    def get_all_presence(self) -> List[PresenceInfo]:
        """Return cached presence for all approvers, refreshing if stale."""
        self._refresh_if_needed()
        with self._lock:
            return list(self._cache.values())

    def get_available_approvers(self) -> List[Approver]:
        """Return only approvers who are Online or Away (not OOF/Offline)."""
        self._refresh_if_needed()
        available: List[Approver] = []
        with self._lock:
            for approver in self.approvers:
                info = self._cache.get(approver.email)
                if info and info.is_available_for_approval:
                    available.append(approver)
        return available

    def force_refresh(self) -> List[PresenceInfo]:
        """Force an immediate refresh regardless of cache TTL."""
        self._fetch_presence()
        with self._lock:
            return list(self._cache.values())

    def _refresh_if_needed(self) -> None:
        """Refresh presence if any entry is older than the cache TTL."""
        now = time.monotonic()
        with self._lock:
            needs_refresh = any(
                (now - info.last_checked) >= self.cache_ttl
                for info in self._cache.values()
            )
        if needs_refresh:
            self._fetch_presence()

    def _fetch_presence(self) -> None:
        """Fetch presence from Microsoft Graph for all approvers."""
        if not self.access_token:
            # No token — only mark entries that haven't been checked yet
            now = time.monotonic()
            with self._lock:
                unset = [e for e, info in self._cache.items() if info.last_checked == 0.0]
            if unset:
                logger.warning("No Graph access token — marking unchecked approvers as available")
                self._mark_all_available()
            return

        try:
            # Resolve user IDs first, then batch presence
            user_ids = self._resolve_user_ids()
            if not user_ids:
                logger.warning("Could not resolve any user IDs — marking all available")
                self._mark_all_available()
                return

            # Batch presence request
            payload = {"ids": list(user_ids.values())}
            resp = httpx.post(
                f"{self.GRAPH_BASE}/communications/getPresencesByUserId",
                headers=self._headers,
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()

            # Build reverse lookup: user_id → email
            id_to_email = {uid: email for email, uid in user_ids.items()}

            now = time.monotonic()
            with self._lock:
                for entry in data.get("value", []):
                    user_id = entry.get("id", "")
                    email = id_to_email.get(user_id, "")
                    if email and email in self._cache:
                        availability = entry.get("availability", "Unknown")
                        activity = entry.get("activity", "Unknown")
                        is_available = availability in AVAILABLE_STATUSES
                        self._cache[email] = PresenceInfo(
                            alias=self._cache[email].alias,
                            name=self._cache[email].name,
                            email=email,
                            availability=availability,
                            activity=activity,
                            is_available_for_approval=is_available,
                            last_checked=now,
                        )

            logger.info(
                f"Presence refreshed: "
                f"{sum(1 for p in self._cache.values() if p.is_available_for_approval)}"
                f"/{len(self._cache)} available"
            )

        except Exception as e:
            logger.error(f"Presence fetch failed: {e} — marking all available as fallback")
            self._mark_all_available()

    def _resolve_user_ids(self) -> Dict[str, str]:
        """Resolve email → Graph user ID for each approver."""
        user_ids: Dict[str, str] = {}
        for approver in self.approvers:
            try:
                resp = httpx.get(
                    f"{self.GRAPH_BASE}/users/{approver.email}",
                    headers=self._headers,
                    params={"$select": "id"},
                    timeout=15,
                )
                resp.raise_for_status()
                user_ids[approver.email] = resp.json().get("id", "")
            except Exception as e:
                logger.warning(f"Could not resolve user ID for {approver.email}: {e}")
        return user_ids

    def _mark_all_available(self) -> None:
        """Fallback: mark everyone as available when Graph is unavailable."""
        now = time.monotonic()
        with self._lock:
            for email, info in self._cache.items():
                self._cache[email] = PresenceInfo(
                    alias=info.alias, name=info.name, email=info.email,
                    availability="Available (fallback)",
                    activity="Unknown",
                    is_available_for_approval=True,
                    last_checked=now,
                )
