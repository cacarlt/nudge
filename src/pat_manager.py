"""ADO PAT lifecycle management — auto-create on startup, delete on teardown.

Uses the Azure DevOps PAT Lifecycle Management API to create a scoped,
short-lived PAT at startup and revoke it on shutdown. No manual PAT
management needed.

Requires: az CLI logged in, or GRAPH_ACCESS_TOKEN with ADO scope.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

# Azure DevOps resource ID for token acquisition
ADO_RESOURCE_ID = "499b84ac-1321-427f-aa17-267ca6975798"


@dataclass
class ManagedPat:
    display_name: str
    token: str
    authorization_id: str
    valid_to: str


class PatManager:
    """Creates and revokes ADO PATs via the lifecycle API."""

    def __init__(self, organization: str):
        self.organization = organization
        self.base_url = f"https://vssps.dev.azure.com/{organization}/_apis/tokens/pats"
        self._managed_pat: Optional[ManagedPat] = None

    def create_pat(
        self,
        display_name: str = "approval-bot-auto",
        scopes: str = "vso.code vso.build vso.release",
        valid_days: int = 7,
    ) -> Optional[ManagedPat]:
        """Create a short-lived PAT via the ADO REST API."""
        bearer = self._get_ado_bearer_token()
        if not bearer:
            return None

        valid_to = (datetime.now(timezone.utc) + timedelta(days=valid_days)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

        try:
            resp = httpx.post(
                f"{self.base_url}?api-version=7.1-preview.1",
                headers={
                    "Authorization": f"Bearer {bearer}",
                    "Content-Type": "application/json",
                },
                json={
                    "displayName": display_name,
                    "scope": scopes,
                    "validTo": valid_to,
                    "allOrgs": False,
                },
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
            pat_data = data.get("patToken", {})

            self._managed_pat = ManagedPat(
                display_name=pat_data.get("displayName", display_name),
                token=pat_data.get("token", ""),
                authorization_id=pat_data.get("authorizationId", ""),
                valid_to=valid_to,
            )

            logger.info(
                f"Created ADO PAT '{display_name}' "
                f"(expires {valid_to}, id: {self._managed_pat.authorization_id})"
            )
            return self._managed_pat

        except Exception as e:
            logger.error(f"Failed to create ADO PAT: {e}")
            return None

    def revoke_pat(self) -> bool:
        """Revoke the managed PAT created by this instance."""
        if not self._managed_pat:
            return True

        bearer = self._get_ado_bearer_token()
        if not bearer:
            logger.warning("Cannot revoke PAT — no bearer token available")
            return False

        try:
            resp = httpx.delete(
                f"{self.base_url}?authorizationId={self._managed_pat.authorization_id}&api-version=7.1-preview.1",
                headers={"Authorization": f"Bearer {bearer}"},
                timeout=30,
            )
            resp.raise_for_status()
            logger.info(
                f"Revoked ADO PAT '{self._managed_pat.display_name}' "
                f"(id: {self._managed_pat.authorization_id})"
            )
            self._managed_pat = None
            return True

        except Exception as e:
            logger.error(f"Failed to revoke ADO PAT: {e}")
            return False

    @property
    def current_pat(self) -> Optional[ManagedPat]:
        return self._managed_pat

    def _get_ado_bearer_token(self) -> Optional[str]:
        """Get a bearer token for the ADO REST API via az CLI."""
        try:
            import subprocess

            result = subprocess.run(
                [
                    "az", "account", "get-access-token",
                    "--resource", ADO_RESOURCE_ID,
                    "--query", "accessToken",
                    "-o", "tsv",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()

            # Fallback: use GRAPH_ACCESS_TOKEN if it has ADO scope
            token = os.getenv("ADO_BEARER_TOKEN", "")
            if token:
                return token

            logger.warning("Could not get ADO bearer token from az CLI")
            return None

        except Exception as e:
            logger.warning(f"az CLI token acquisition failed: {e}")
            return None
