# AGENTS.md — Nudge

## Overview

Nudge is an approval request tracker that posts to a Teams group chat, auto-pings for follow-ups, and sends daily self-reminders. Python/FastAPI in Docker with a host-side relay using `agency copilot` for Teams messaging.

## Build & Run

```bash
.\start.ps1          # Cold boot — relay + container
.\stop.ps1           # Shutdown
docker-compose up -d --build  # Container only
python relay_server.py        # Relay only
```

## Test

```bash
python -m pytest tests/ -v --tb=short   # All 124+ tests
```

Every PR must have passing tests. Every new feature needs tests (see `.github/copilot-instructions.md` for the test matrix).

## Key files

- `src/main.py` — entry point
- `src/dashboard/app.py` — all API routes
- `src/database.py` — SQLite + migrations + templates
- `src/scheduler.py` — ping escalation + daily reminders
- `relay_server.py` — host-side Teams relay via `agency copilot`
- `config.example.yaml` — reference config
- `start.ps1` / `stop.ps1` — startup/shutdown scripts

## Conventions

- No individual DMs — team chat only
- No email — Teams only
- Test mode → self-notes, prod mode → real chat
- `agency copilot --prompt` for Teams access
- Auto-migrations on DB connect
- Templates editable via dashboard UI
