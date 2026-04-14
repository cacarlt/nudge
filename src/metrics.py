"""Metrics collection and structured logging for the approval bot."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Dict, List, Optional


# ── Structured JSON logging ───────────────────────────────────────────

class JsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON for easy parsing."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0]:
            log_entry["exception"] = self.formatException(record.exc_info)
        if hasattr(record, "extra_data"):
            log_entry["data"] = record.extra_data
        return json.dumps(log_entry)


def setup_structured_logging(level: int = logging.INFO) -> None:
    """Configure root logger with JSON formatter."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.setLevel(level)
    # Remove default handlers
    root.handlers.clear()
    root.addHandler(handler)

    # Also keep a ring buffer for the dashboard log viewer
    root.addHandler(_log_ring_handler)


# ── Ring buffer log handler (for dashboard log viewer) ────────────────

class RingBufferHandler(logging.Handler):
    """Stores the last N log entries in memory for the dashboard."""

    def __init__(self, capacity: int = 500):
        super().__init__()
        self.capacity = capacity
        self._buffer: List[Dict[str, Any]] = []
        self._lock = Lock()

    def emit(self, record: logging.LogRecord) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0]:
            entry["exception"] = self.format(record)
        with self._lock:
            self._buffer.append(entry)
            if len(self._buffer) > self.capacity:
                self._buffer = self._buffer[-self.capacity:]

    def get_entries(self, limit: int = 100, level: str | None = None) -> List[Dict[str, Any]]:
        with self._lock:
            entries = list(self._buffer)
        if level:
            entries = [e for e in entries if e["level"] == level.upper()]
        return entries[-limit:]

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()


_log_ring_handler = RingBufferHandler(capacity=500)


# ── Metrics counters ──────────────────────────────────────────────────

@dataclass
class MetricsSnapshot:
    """Point-in-time metrics snapshot."""
    requests_created: int = 0
    requests_approved: int = 0
    requests_exhausted: int = 0
    requests_stopped: int = 0
    escalations_total: int = 0
    assignments_total: int = 0
    teams_messages_sent: int = 0
    teams_messages_failed: int = 0
    ado_polls_total: int = 0
    ado_poll_errors: int = 0
    pings_sent: int = 0
    daily_reminders_sent: int = 0
    avg_approval_time_seconds: float = 0.0
    uptime_seconds: float = 0.0


class Metrics:
    """Thread-safe in-process metrics collector."""

    def __init__(self):
        self._lock = Lock()
        self._start_time = time.monotonic()
        self._counters: Dict[str, int] = {
            "requests_created": 0,
            "requests_approved": 0,
            "requests_exhausted": 0,
            "requests_stopped": 0,
            "escalations_total": 0,
            "assignments_total": 0,
            "teams_messages_sent": 0,
            "teams_messages_failed": 0,
            "ado_polls_total": 0,
            "ado_poll_errors": 0,
            "pings_sent": 0,
            "daily_reminders_sent": 0,
        }
        self._approval_times: List[float] = []

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            if name in self._counters:
                self._counters[name] += amount

    def record_approval_time(self, seconds: float) -> None:
        with self._lock:
            self._approval_times.append(seconds)
            # Keep last 1000
            if len(self._approval_times) > 1000:
                self._approval_times = self._approval_times[-1000:]

    def snapshot(self) -> MetricsSnapshot:
        with self._lock:
            avg_time = (
                sum(self._approval_times) / len(self._approval_times)
                if self._approval_times else 0.0
            )
            return MetricsSnapshot(
                requests_created=self._counters["requests_created"],
                requests_approved=self._counters["requests_approved"],
                requests_exhausted=self._counters["requests_exhausted"],
                requests_stopped=self._counters["requests_stopped"],
                escalations_total=self._counters["escalations_total"],
                assignments_total=self._counters["assignments_total"],
                teams_messages_sent=self._counters["teams_messages_sent"],
                teams_messages_failed=self._counters["teams_messages_failed"],
                ado_polls_total=self._counters["ado_polls_total"],
                ado_poll_errors=self._counters["ado_poll_errors"],
                pings_sent=self._counters["pings_sent"],
                daily_reminders_sent=self._counters["daily_reminders_sent"],
                avg_approval_time_seconds=avg_time,
                uptime_seconds=time.monotonic() - self._start_time,
            )

    def prometheus_format(self) -> str:
        """Export metrics in Prometheus text exposition format."""
        s = self.snapshot()
        lines = [
            "# HELP approval_bot_requests_created_total Total approval requests created",
            "# TYPE approval_bot_requests_created_total counter",
            f"approval_bot_requests_created_total {s.requests_created}",
            "",
            "# HELP approval_bot_requests_approved_total Total requests approved",
            "# TYPE approval_bot_requests_approved_total counter",
            f"approval_bot_requests_approved_total {s.requests_approved}",
            "",
            "# HELP approval_bot_requests_exhausted_total Requests where all approvers were tried",
            "# TYPE approval_bot_requests_exhausted_total counter",
            f"approval_bot_requests_exhausted_total {s.requests_exhausted}",
            "",
            "# HELP approval_bot_escalations_total Total escalations performed",
            "# TYPE approval_bot_escalations_total counter",
            f"approval_bot_escalations_total {s.escalations_total}",
            "",
            "# HELP approval_bot_assignments_total Total assignments made",
            "# TYPE approval_bot_assignments_total counter",
            f"approval_bot_assignments_total {s.assignments_total}",
            "",
            "# HELP approval_bot_teams_messages_sent_total Teams messages sent",
            "# TYPE approval_bot_teams_messages_sent_total counter",
            f"approval_bot_teams_messages_sent_total {s.teams_messages_sent}",
            "",
            "# HELP approval_bot_teams_messages_failed_total Teams messages failed",
            "# TYPE approval_bot_teams_messages_failed_total counter",
            f"approval_bot_teams_messages_failed_total {s.teams_messages_failed}",
            "",
            "# HELP approval_bot_ado_polls_total ADO API polls performed",
            "# TYPE approval_bot_ado_polls_total counter",
            f"approval_bot_ado_polls_total {s.ado_polls_total}",
            "",
            "# HELP approval_bot_ado_poll_errors_total ADO API poll errors",
            "# TYPE approval_bot_ado_poll_errors_total counter",
            f"approval_bot_ado_poll_errors_total {s.ado_poll_errors}",
            "",
            "# HELP approval_bot_pings_sent_total Follow-up pings sent to approval chat",
            "# TYPE approval_bot_pings_sent_total counter",
            f"approval_bot_pings_sent_total {s.pings_sent}",
            "",
            "# HELP approval_bot_daily_reminders_sent_total Daily self-reminders sent",
            "# TYPE approval_bot_daily_reminders_sent_total counter",
            f"approval_bot_daily_reminders_sent_total {s.daily_reminders_sent}",
            "",
            "# HELP approval_bot_avg_approval_time_seconds Average time to approval",
            "# TYPE approval_bot_avg_approval_time_seconds gauge",
            f"approval_bot_avg_approval_time_seconds {s.avg_approval_time_seconds:.2f}",
            "",
            "# HELP approval_bot_uptime_seconds Bot uptime",
            "# TYPE approval_bot_uptime_seconds gauge",
            f"approval_bot_uptime_seconds {s.uptime_seconds:.2f}",
            "",
        ]
        return "\n".join(lines)


# Global singleton
metrics = Metrics()
