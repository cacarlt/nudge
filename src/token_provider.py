"""Token provider — acquires and auto-refreshes tokens via az CLI.

Uses the mounted .azure config to call `az account get-access-token`
which silently uses the refresh token to get new access tokens.
Tokens are cached and refreshed 5 minutes before expiry.
"""

from __future__ import annotations

import logging
import subprocess
import time
from dataclasses import dataclass
from threading import Lock
from typing import Optional

logger = logging.getLogger(__name__)

# Token refresh buffer — renew 5 minutes before expiry
REFRESH_BUFFER_SECONDS = 300
# Access tokens typically live for 1 hour
DEFAULT_TOKEN_LIFETIME = 3600


@dataclass
class CachedToken:
    value: str
    acquired_at: float  # monotonic
    lifetime: float = DEFAULT_TOKEN_LIFETIME


class AzCliTokenProvider:
    """
    Provides auto-refreshing tokens via az CLI.

    Each call to get_token() returns a valid token, refreshing
    via `az account get-access-token` if the cached one is stale.
    The .azure directory must be mounted into the container.
    """

    def __init__(self, resource: str):
        self.resource = resource
        self._lock = Lock()
        self._cached: Optional[CachedToken] = None

    def get_token(self) -> str:
        """Get a valid access token, refreshing if needed."""
        with self._lock:
            if self._cached and self._cached.value and not self._is_expired(self._cached):
                return self._cached.value

        # Acquire fresh token
        token = self._acquire()
        if token:
            with self._lock:
                self._cached = CachedToken(
                    value=token,
                    acquired_at=time.monotonic(),
                )
            return token

        # Return stale token if refresh failed (better than nothing)
        with self._lock:
            if self._cached and self._cached.value:
                logger.warning("Using stale token — refresh failed")
                return self._cached.value
        return ""

    def _is_expired(self, cached: CachedToken) -> bool:
        age = time.monotonic() - cached.acquired_at
        return age >= (cached.lifetime - REFRESH_BUFFER_SECONDS)

    def _acquire(self) -> Optional[str]:
        # Priority 1: Read from token file (written by host-side refresh script)
        token = self._read_token_file()
        if token:
            return token

        # Priority 2: Try az CLI directly (works if logged in locally)
        return self._acquire_from_az_cli()

    def _read_token_file(self) -> Optional[str]:
        """Read token from a file written by the host-side refresh script."""
        import os
        token_map = {
            "https://graph.microsoft.com": "/data/graph_token",
            "499b84ac-1321-427f-aa17-267ca6975798": "/data/ado_token",
        }
        path = token_map.get(self.resource, "")
        if not path:
            return None
        try:
            with open(path, "r") as f:
                token = f.read().strip()
            if token.startswith("eyJ"):
                return token
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.debug(f"Token file read error: {e}")
        return None

    def _acquire_from_az_cli(self) -> Optional[str]:
        try:
            result = subprocess.run(
                [
                    "az", "account", "get-access-token",
                    "--resource", self.resource,
                    "--query", "accessToken",
                    "-o", "tsv",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0 and result.stdout.strip().startswith("eyJ"):
                logger.debug(f"Refreshed token for {self.resource}")
                return result.stdout.strip()
            else:
                logger.debug(f"az CLI failed for {self.resource}: {result.stderr.strip()}")
                return None
        except FileNotFoundError:
            return None
        except Exception as e:
            logger.debug(f"Token acquisition error: {e}")
            return None

    @property
    def is_authenticated(self) -> bool:
        """Check if we can get a valid token."""
        return bool(self.get_token())


def check_az_login_status() -> dict:
    """Check if az CLI is logged in. Returns status dict."""
    try:
        result = subprocess.run(
            ["az", "account", "show", "--query", "[user.name, user.type]", "-o", "tsv"],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode == 0 and result.stdout.strip():
            parts = result.stdout.strip().split("\t")
            return {
                "logged_in": True,
                "user": parts[0] if parts else "",
                "type": parts[1] if len(parts) > 1 else "",
            }
        return {"logged_in": False, "error": result.stderr.strip()}
    except FileNotFoundError:
        return {"logged_in": False, "error": "az CLI not installed"}
    except Exception as e:
        return {"logged_in": False, "error": str(e)}


def start_device_code_login() -> dict:
    """
    Start az login with device code flow.
    Runs az login in a background process. The device code appears
    in the first few seconds of stderr output.
    """
    try:
        # Start the process without waiting for completion
        proc = subprocess.Popen(
            ["az", "login", "--use-device-code", "--output", "none"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Read stderr for up to 15s to get the device code
        import selectors
        import re

        sel = selectors.DefaultSelector()
        sel.register(proc.stderr, selectors.EVENT_READ)
        collected = ""
        deadline = time.monotonic() + 15

        while time.monotonic() < deadline:
            events = sel.select(timeout=1)
            for key, _ in events:
                data = key.fileobj.read1(4096) if hasattr(key.fileobj, "read1") else key.fileobj.read(4096)
                if data:
                    collected += data.decode("utf-8", errors="replace")

            # Check if we have the code yet
            code_match = re.search(r"enter the code\s+(\S+)", collected)
            if code_match:
                sel.close()
                url_match = re.search(r"(https://\S+)", collected)
                # Leave the process running — it'll complete when user authenticates
                _login_processes.append(proc)
                return {
                    "started": True,
                    "code": code_match.group(1),
                    "url": url_match.group(1) if url_match else "https://login.microsoft.com/device",
                }

        sel.close()
        proc.kill()
        return {"started": False, "error": collected or "Timed out waiting for device code"}
    except Exception as e:
        return {"started": False, "error": str(e)}


# Track background login processes so they aren't garbage collected
_login_processes: list = []


# Convenience singletons
_graph_provider: Optional[AzCliTokenProvider] = None
_ado_provider: Optional[AzCliTokenProvider] = None


def get_graph_token_provider() -> AzCliTokenProvider:
    global _graph_provider
    if not _graph_provider:
        _graph_provider = AzCliTokenProvider("https://graph.microsoft.com")
    return _graph_provider


def get_ado_token_provider() -> AzCliTokenProvider:
    global _ado_provider
    if not _ado_provider:
        _ado_provider = AzCliTokenProvider("499b84ac-1321-427f-aa17-267ca6975798")
    return _ado_provider
