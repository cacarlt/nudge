# Copilot Instructions — Nudge

## What this repo is

Nudge is a Python/FastAPI approval request tracker that posts to a Teams group chat, pings for follow-ups, and sends daily self-reminders until the approval is resolved. Runs as a Docker container with a host-side relay that uses `agency copilot` for Teams messaging.

## Quick reference

```bash
# Start everything (relay + container)
.\start.ps1

# Stop everything
.\stop.ps1

# Run tests locally
python -m pytest tests/ -v --tb=short

# Run tests in Docker
docker-compose --profile test run --rm tests

# Rebuild and restart container only
docker-compose up -d --build

# Restart relay only
Get-NetTCPConnection -LocalPort 51033 -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
Start-Process -FilePath python -ArgumentList "relay_server.py" -WindowStyle Hidden
```

## Architecture

```
Host machine                          Docker container (port 51032)
┌────────────────────┐                ┌──────────────────────────────┐
│  relay_server.py   │◄──── HTTP ─────│  FastAPI dashboard (app.py)  │
│  (port 51033)      │                │  Scheduler (scheduler.py)    │
│  ↓                 │                │  SQLite DB (/data/)          │
│  agency copilot    │                │  Templates, Metrics, Logs    │
│  --prompt "..."    │                └──────────────────────────────┘
│  ↓                 │
│  Teams MCP server  │
└────────────────────┘
```

### Source modules (`src/`)

| File | Purpose |
|------|---------|
| `main.py` | Entry point — startup checks, wires everything together |
| `config.py` | YAML config loader, test/prod mode, `Approver` dataclass |
| `models.py` | `ApprovalRequest`, `Assignment`, `AuditEntry`, status enums |
| `database.py` | SQLite layer — CRUD, templates, migrations, audit log |
| `scheduler.py` | APScheduler jobs — ping escalation, daily self-reminders |
| `teams_client.py` | Teams messaging via relay or Graph API |
| `dashboard/app.py` | FastAPI routes — UI, REST API, health, metrics, auth, templates |
| `dashboard/templates/index.html` | Jinja2 dashboard — tabs: Approvals, Submit, ICs, Metrics, Templates, Logs |
| `dashboard/static/style.css` | Dark theme CSS |
| `metrics.py` | Prometheus metrics + ring buffer log handler |
| `notifier.py` | Windows desktop toast notifications (disabled in containers) |
| `token_provider.py` | Auto-refreshing token provider via az CLI |
| `relay_server.py` | Host-side FastAPI that spawns `agency copilot` for Teams |
| `presence.py` | Teams presence checker (requires Graph Presence.Read.All) |
| `round_robin.py` | Round-robin IC assignment engine (legacy, kept for reference) |
| `ado_client.py` | ADO REST API client for PR/Build/Release approval checking |
| `jit_client.py` | JIT access request client (pluggable) |
| `pat_manager.py` | ADO PAT lifecycle management |
| `org_chart.py` | Graph API org chart client (disabled, kept for reference) |

### API routes

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/` | Dashboard HTML |
| `GET` | `/health` | Health check |
| `GET` | `/metrics` | Prometheus metrics |
| `GET` | `/api/approvals` | List all approvals |
| `POST` | `/api/approvals` | Create new approval |
| `GET` | `/api/approvals/{id}` | Get approval detail |
| `PATCH` | `/api/approvals/{id}` | Edit title/URL |
| `DELETE` | `/api/approvals/{id}` | Delete approval |
| `POST` | `/api/approvals/{id}/done` | Mark approved |
| `POST` | `/api/approvals/{id}/pause` | Pause pings |
| `POST` | `/api/approvals/{id}/resume` | Resume pings |
| `POST` | `/api/approvals/{id}/stop` | Stop tracking |
| `POST` | `/api/approvals/{id}/requeue` | Reset and restart |
| `GET` | `/api/templates` | List message templates |
| `GET` | `/api/templates/{key}` | Get template |
| `PUT` | `/api/templates/{key}` | Update template body |
| `POST` | `/api/templates/{key}/preview` | Preview with sample data |
| `GET` | `/api/approvers` | List configured approvers |
| `GET` | `/api/mode` | Get current mode |
| `POST` | `/api/mode` | Toggle test/prod |
| `GET` | `/api/metrics` | JSON metrics |
| `GET` | `/api/logs` | Log viewer |
| `GET` | `/api/auth/status` | Auth check |

### Data model

**approval_requests** — core table
- `id`, `approval_type`, `source_url`, `title`, `status`
- `ping_count`, `chat_message_id`, `last_pinged_at`, `last_reminder_at`
- `ado_project`, `ado_repo_id`, `ado_pr_id`, `ado_build_id`, `ado_release_id`
- `created_at`, `updated_at`

**Status flow:**
```
team_chat_pending → pinging (after timeout, up to max_pings)
                  → needs_round_robin (after all pings exhausted)
                  → approved (manual mark done)
                  → paused / stopped (manual)
```

**assignments** — tracks IC assignments (legacy round-robin)
**audit_log** — all state changes
**message_templates** — editable Teams message templates

### Migrations

Database migrations run automatically on connect (`database.py`):
- `_migrate_statuses()` — maps old status values to new ones
- `_seed_templates()` — inserts default templates if missing
- `ALTER TABLE` for new columns added after initial schema

### Config (`config.yaml`)

```yaml
mode: "test"              # test = messages to self, prod = real ICs
teams:
  approval_chat_id: "19:..." # Hardcoded Teams chat thread ID
  max_pings: 4            # Follow-up pings before daily reminders
round_robin:
  timeout_minutes: 60     # Minutes between pings
test_approvers: [...]     # Just yourself
prod_approvers: [...]     # ICs under your manager
```

### Persistent storage

`C:\Users\yourname\docker\appdata\approval-bot\` — mounted into container at `/data/`:
- `approvals.db` — SQLite database
- `config.yaml` — app config

## Test expectations

**Every change needs tests.** The test suite has 124+ tests across 11 files.

### What kind of test for what kind of change

| Change type | Required test | File |
|-------------|---------------|------|
| New API endpoint | E2E test with TestClient | `tests/test_e2e.py` |
| Database schema change | Unit test for CRUD | `tests/test_models.py` |
| Config field added | Config loader test | `tests/test_config.py` |
| Template added/changed | Template CRUD test | `tests/test_templates.py` |
| Status flow change | Integration test | `tests/test_integration.py` |
| Teams message logic | Teams client unit test | `tests/test_teams_client.py` |
| Notification logic | Notifier unit test | `tests/test_notifier.py` |
| Round-robin logic | Engine unit test | `tests/test_round_robin.py` |
| Presence logic | Presence unit test | `tests/test_presence.py` |
| PAT lifecycle | PAT manager unit test | `tests/test_pat_manager.py` |
| Approval monitor | Monitor unit test | `tests/test_approval_monitor.py` |

### Test categories

- **Unit tests** (`test_models.py`, `test_config.py`, `test_templates.py`, `test_round_robin.py`, `test_presence.py`, `test_pat_manager.py`, `test_notifier.py`, `test_teams_client.py`, `test_approval_monitor.py`) — test individual components in isolation with mocks
- **Integration tests** (`test_integration.py`) — test full workflows against a real in-memory DB
- **E2E tests** (`test_e2e.py`) — test all dashboard API endpoints via FastAPI TestClient

### Running tests

```bash
# All tests
python -m pytest tests/ -v --tb=short

# Just unit tests
python -m pytest tests/test_models.py tests/test_config.py tests/test_templates.py -v

# Just E2E
python -m pytest tests/test_e2e.py -v

# Just integration
python -m pytest tests/test_integration.py -v

# In Docker
docker-compose --profile test run --rm tests
```

### Test conventions

- Use `Database(":memory:")` for unit/integration tests (not file-based)
- Use `_FakeConfig` / `_FakeTeamsConfig` in E2E tests (see `test_e2e.py`)
- Mock external calls (Teams, Graph, ADO) — never make real API calls in tests
- Every new status value must be tested in the status flow integration tests
- Template tests must verify `{variable}` substitution works

## Conventions

- **No individual DMs** — all approval requests go to the team chat only
- **No email ever** — Teams messaging only
- **ICs never see escalation history** — they don't know someone else was asked first
- **Test mode** sends all messages to self-notes — never contacts real people
- **Relay pattern** — `agency copilot --prompt` for Teams access, no app registration needed
- **Config-driven** — approver lists, chat IDs, timing are all in `config.yaml`
- **Auto-migration** — DB schema changes handled automatically on connect
- **Templates editable** — message templates can be changed in the dashboard without code changes

