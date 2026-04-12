"""Windows desktop notifications — toast notifications for approval events.

Uses plyer for cross-platform notification support (optimized for Windows 10/11).
NEVER sends email. Desktop toast only.
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def _notify(title: str, message: str, timeout: int = 10) -> None:
    """Send a Windows toast notification."""
    try:
        from plyer import notification

        notification.notify(
            title=title,
            message=message,
            app_name="Nudge",
            timeout=timeout,
        )
    except ImportError:
        logger.warning("plyer not installed — skipping desktop notification")
    except Exception as e:
        logger.error(f"Notification error: {e}")


def notify_approved(request_title: str, approved_by: str, url: str) -> None:
    """Toast notification: request was approved."""
    _notify(
        title="✅ Approval Received!",
        message=f"{request_title}\nApproved by: {approved_by}",
        timeout=15,
    )


def notify_escalated(
    request_title: str, from_approver: str, to_approver: str
) -> None:
    """Toast notification: request escalated to next approver."""
    _notify(
        title="🔄 Approval Escalated",
        message=(
            f"{request_title}\n"
            f"No response from {from_approver}\n"
            f"Sent to: {to_approver}"
        ),
    )


def notify_exhausted(request_title: str) -> None:
    """Toast notification: all approvers tried, none responded."""
    _notify(
        title="⚠️ All Approvers Exhausted",
        message=f"{request_title}\nAll ICs have been tried with no response.",
        timeout=20,
    )


def notify_requeued(request_title: str, approver: str) -> None:
    """Toast notification: request put back into rotation."""
    _notify(
        title="🔁 Request Re-queued",
        message=f"{request_title}\nRestarting rotation — sent to {approver}",
    )
