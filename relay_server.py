"""
Local Teams relay server — bridges the approval bot container to Copilot CLI's
Teams tools. Runs on the HOST machine (not in Docker), receives HTTP requests
from the bot container, and spawns `copilot -p` with the Teams MCP config
to handle them.

Start on host: python relay_server.py
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time

from fastapi import FastAPI
import uvicorn

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = FastAPI(title="Nudge Relay")


def _run_copilot_prompt(prompt: str) -> dict:
    """Run agency copilot with a prompt — spawns its own MCP servers, no VS Code needed."""
    try:
        result = subprocess.run(
            ["agency", "copilot", "--prompt", prompt],
            capture_output=True,
            text=True,
            timeout=90,
            cwd=os.path.expanduser("~"),
        )
        output = (result.stdout or "") + (result.stderr or "")
        success = result.returncode == 0
        return {"success": success, "output": output[-1000:] if output else ""}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Agency copilot timed out (90s)"}
    except FileNotFoundError:
        return {"success": False, "error": "'agency' CLI not found on PATH"}
    except Exception as e:
        return {"success": False, "error": str(e)}


def _write_message_file(content: str) -> str:
    """Write message to a temp file with HTML line breaks for Teams rendering."""
    import tempfile
    # Convert plain text newlines to HTML <br> tags — Teams renders HTML
    html_content = content.replace("\n", "<br>")
    fd, path = tempfile.mkstemp(suffix=".html", prefix="approval-msg-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(html_content)
    return path


def _cleanup_file(path: str) -> None:
    try:
        os.unlink(path)
    except Exception:
        pass


@app.post("/relay/send-message")
async def send_message(request: dict):
    """Send a Teams DM to a user via copilot -p."""
    user = request.get("user_email", "")
    content = request.get("content", "")
    msg_file = _write_message_file(content)
    prompt = (
        f"Read the file {msg_file} and send its EXACT contents as an HTML Teams message. "
        f"Use teams-CreateChat to create a oneOnOne chat with {user}, "
        f"then use teams-PostMessage with contentType 'html' to send the file contents to that chat. "
        f"Do NOT modify the content — send it exactly as-is from the file."
    )
    logger.info(f"Relay: sending DM to {user}")
    result = _run_copilot_prompt(prompt)
    _cleanup_file(msg_file)
    return result


@app.post("/relay/send-self")
async def send_self(request: dict):
    """Send a self-note via copilot -p."""
    content = request.get("content", "")
    msg_file = _write_message_file(content)
    prompt = (
        f"Read the file {msg_file} and send its EXACT contents using the "
        f"teams-SendMessageToSelf tool with contentType 'html'. "
        f"Do NOT modify the content — send it exactly as-is from the file."
    )
    logger.info("Relay: sending self-note")
    result = _run_copilot_prompt(prompt)
    _cleanup_file(msg_file)
    return result


@app.get("/relay/health")
async def relay_health():
    # Check if agency copilot is available
    try:
        result = subprocess.run(["agency", "--version"], capture_output=True, text=True, timeout=5)
        agency_ok = result.returncode == 0
    except Exception:
        agency_ok = False
    return {
        "status": "ok" if agency_ok else "agency_not_found",
        "agency_available": agency_ok,
    }


# Keep old endpoints for compatibility
@app.get("/relay/pending")
async def get_pending():
    return []


if __name__ == "__main__":
    config = _find_mcp_config()
    if config:
        logger.info(f"Teams MCP config: {config}")
    else:
        logger.warning("No Teams MCP config found yet — start VS Code with Copilot")
    uvicorn.run(app, host="0.0.0.0", port=51033, log_level="info")
