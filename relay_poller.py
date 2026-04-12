"""
Relay poller — runs in the Copilot CLI session to process Teams requests
from the approval bot container. Polls the relay server, handles requests
using the CLI's Teams tools, and posts results back.

Usage: This script is meant to be sourced/run by the Copilot CLI session.
It outputs JSON commands that the CLI session executes.
"""

import json
import time
import httpx

RELAY_BASE = "http://localhost:51033"
POLL_INTERVAL = 2  # seconds


def poll_once() -> list:
    """Poll for pending requests. Returns list of pending items."""
    try:
        resp = httpx.get(f"{RELAY_BASE}/relay/pending", timeout=5)
        return resp.json()
    except Exception:
        return []


def post_result(request_id: str, result: dict):
    """Post result back to relay."""
    try:
        httpx.post(
            f"{RELAY_BASE}/relay/result/{request_id}",
            json=result,
            timeout=5,
        )
    except Exception as e:
        print(f"Failed to post result: {e}")


if __name__ == "__main__":
    print("Relay poller started — polling every 2s")
    print("Press Ctrl+C to stop")
    while True:
        items = poll_once()
        for item in items:
            req_id = item["id"]
            action = item["action"]
            print(json.dumps({"pending": action, "id": req_id, "content": item.get("content", "")[:50]}))
        time.sleep(POLL_INTERVAL)
