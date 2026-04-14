"""Teams messaging client — sends DMs to approvers and status updates to self.

Uses Microsoft Graph API for programmatic Teams messaging.
NEVER sends email. All communication is via Teams chat only.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

_RETRY_MAX_ATTEMPTS = 3
_RETRY_BASE_DELAY = 0.5  # seconds


def _is_transient_error(exc: Exception) -> bool:
    """Return True if the error is transient and worth retrying."""
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500:
        return True
    return False


@dataclass
class TeamsSendResult:
    success: bool
    message_id: str = ""
    chat_id: str = ""
    error: str = ""


class TeamsClient:
    """
    Microsoft Graph-based Teams messaging client.

    Requires an Azure AD app registration with:
    - Chat.ReadWrite (delegated or application)
    - ChatMessage.Send (delegated or application)
    - User.Read

    Set GRAPH_ACCESS_TOKEN env var, or supply a token provider.
    """

    GRAPH_BASE = "https://graph.microsoft.com/v1.0"
    RELAY_BASE = "http://host.docker.internal:51033"

    def __init__(self, access_token: str = "", token_provider: object = None, use_relay: bool = False):
        self._static_token = access_token
        self._token_provider = token_provider
        self.use_relay = use_relay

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

    # ── Send DM to a specific user ────────────────────────────────────

    def send_dm(self, user_email: str, message: str, html: bool = True) -> TeamsSendResult:
        """
        Send a 1:1 Teams message to a user by their email (UPN).
        Uses relay server if Graph permissions are unavailable.
        NEVER sends email — Teams DM only.
        Retries on transient errors (timeout, 5xx, connection).
        """
        if html:
            message = message.replace("\n", "<br>")
        if self.use_relay:
            return self._relay_send_message(user_email, message)

        last_error: Exception | None = None
        for attempt in range(_RETRY_MAX_ATTEMPTS):
            try:
                chat_id = self._get_or_create_chat(user_email)
                if not chat_id:
                    return TeamsSendResult(success=False, error=f"Could not create chat with {user_email}")

                content_type = "html" if html else "text"
                payload = {
                    "body": {
                        "contentType": content_type,
                        "content": message,
                    }
                }
                resp = httpx.post(
                    f"{self.GRAPH_BASE}/chats/{chat_id}/messages",
                    headers=self._headers,
                    json=payload,
                    timeout=30,
                )
                resp.raise_for_status()
                data = resp.json()

                return TeamsSendResult(
                    success=True,
                    message_id=data.get("id", ""),
                    chat_id=chat_id,
                )
            except Exception as e:
                last_error = e
                if attempt < _RETRY_MAX_ATTEMPTS - 1 and _is_transient_error(e):
                    delay = _RETRY_BASE_DELAY * (2 ** attempt)
                    logger.warning(f"Transient error sending DM to {user_email}, retrying in {delay:.1f}s: {e}")
                    time.sleep(delay)
                    continue
                break

        logger.error(f"Error sending Teams DM to {user_email}: {last_error}")
        return TeamsSendResult(success=False, error=str(last_error))

    def send_self_note(self, message: str) -> TeamsSendResult:
        """Send a message to your own 'Notes' chat in Teams.
        Retries on transient errors (timeout, 5xx, connection)."""
        if self.use_relay:
            return self._relay_send_self(message)

        html_message = message.replace("\n", "<br>")
        last_error: Exception | None = None
        for attempt in range(_RETRY_MAX_ATTEMPTS):
            try:
                resp = httpx.post(
                    f"{self.GRAPH_BASE}/chats/48:notes/messages",
                    headers=self._headers,
                    json={"body": {"contentType": "html", "content": html_message}},
                    timeout=30,
                )
                resp.raise_for_status()
                data = resp.json()
                return TeamsSendResult(
                    success=True,
                    message_id=data.get("id", ""),
                    chat_id="48:notes",
                )
            except Exception as e:
                last_error = e
                if attempt < _RETRY_MAX_ATTEMPTS - 1 and _is_transient_error(e):
                    delay = _RETRY_BASE_DELAY * (2 ** attempt)
                    logger.warning(f"Transient error sending self note, retrying in {delay:.1f}s: {e}")
                    time.sleep(delay)
                    continue
                break

        logger.error(f"Error sending self note: {last_error}")
        return TeamsSendResult(success=False, error=str(last_error))

    # ── Approval request message ──────────────────────────────────────

    def send_approval_request(
        self,
        approver_email: str,
        approver_name: str,
        request_title: str,
        request_url: str,
        request_type: str,
        db: object = None,
    ) -> TeamsSendResult:
        """Send a formatted approval request DM to an approver."""
        if db and hasattr(db, "render_template"):
            message = db.render_template(
                "approval_request",
                approver_name=approver_name,
                request_type=request_type,
                request_title=request_title,
                request_url=request_url,
            )
        else:
            message = (
                f"Hi {approver_name},\n\n"
                f"You've been assigned an approval:\n\n"
                f"Type: {request_type}\n"
                f"Title: {request_title}\n"
                f"Link: {request_url}\n\n"
                f"Please review and approve at your earliest convenience."
            )
        return self.send_dm(approver_email, message)

    def send_escalation_notice(
        self,
        new_approver_email: str,
        new_approver_name: str,
        request_title: str,
        request_url: str,
        team_chat_url: str = "",
        db: object = None,
    ) -> TeamsSendResult:
        """Notify next approver — references team chat, never mentions previous approvers."""
        if db and hasattr(db, "render_template"):
            message = db.render_template(
                "escalation_notice",
                approver_name=new_approver_name,
                request_title=request_title,
                request_url=request_url,
                team_chat_url=team_chat_url or "See Team Approvals chat",
            )
        else:
            message = (
                f"Hi {new_approver_name},\n\n"
                f"An approval from the Team Approvals chat still needs attention:\n\n"
                f"Title: {request_title}\n"
                f"Link: {request_url}\n"
                f"Team chat: {team_chat_url or 'See Team Approvals chat'}\n\n"
                f"Please review and approve at your earliest convenience."
            )
        return self.send_dm(new_approver_email, message)

    def send_approval_complete_self(
        self,
        request_title: str,
        approved_by: str,
        request_url: str,
        db: object = None,
    ) -> TeamsSendResult:
        """Notify yourself that a request was approved."""
        if db and hasattr(db, "render_template"):
            message = db.render_template(
                "approval_complete",
                request_title=request_title,
                approved_by=approved_by,
                request_url=request_url,
            )
        else:
            message = (
                f"Approved: {request_title}\n"
                f"By: {approved_by}\n"
                f"Link: {request_url}"
            )
        return self.send_self_note(message)

    # ── Relay methods (via Copilot CLI session) ───────────────────────

    def _relay_send_message(self, user_email: str, message: str) -> TeamsSendResult:
        """Send a message via the relay server."""
        try:
            resp = httpx.post(
                f"{self.RELAY_BASE}/relay/send-message",
                json={"user_email": user_email, "content": message},
                timeout=35,
            )
            data = resp.json()
            return TeamsSendResult(
                success=data.get("success", False),
                message_id=data.get("message_id", ""),
                chat_id=data.get("chat_id", ""),
                error=data.get("error", ""),
            )
        except Exception as e:
            logger.error(f"Relay send_message failed: {e}")
            return TeamsSendResult(success=False, error=str(e))

    def _relay_send_self(self, message: str) -> TeamsSendResult:
        """Send a self-note via the relay server."""
        try:
            resp = httpx.post(
                f"{self.RELAY_BASE}/relay/send-self",
                json={"content": message},
                timeout=35,
            )
            data = resp.json()
            return TeamsSendResult(
                success=data.get("success", False),
                message_id=data.get("message_id", ""),
                error=data.get("error", ""),
            )
        except Exception as e:
            logger.error(f"Relay send_self failed: {e}")
            return TeamsSendResult(success=False, error=str(e))

    # ── Private helpers ───────────────────────────────────────────────

    def _get_or_create_chat(self, user_email: str) -> Optional[str]:
        """Get or create a 1:1 chat with the given user."""
        try:
            payload = {
                "chatType": "oneOnOne",
                "members": [
                    {
                        "@odata.type": "#microsoft.graph.aadUserConversationMember",
                        "roles": ["owner"],
                        "user@odata.bind": f"https://graph.microsoft.com/v1.0/users('{user_email}')",
                    },
                    {
                        "@odata.type": "#microsoft.graph.aadUserConversationMember",
                        "roles": ["owner"],
                        "user@odata.bind": "https://graph.microsoft.com/v1.0/me",
                    },
                ],
            }
            resp = httpx.post(
                f"{self.GRAPH_BASE}/chats",
                headers=self._headers,
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            return resp.json().get("id", "")
        except Exception as e:
            logger.error(f"Error creating chat with {user_email}: {e}")
            return None
