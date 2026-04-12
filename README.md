# Nudge

An approval request tracker that posts to a Teams group chat, pings for follow-ups, and sends daily self-reminders until resolved. No more getting ignored on approvals.

## Supported Approval Sources

| Source | Detection Method |
|--------|-----------------|
| **ADO Pull Requests** | Thumbs-up reaction / vote approval |
| **ADO Builds** | Build approval gate completion |
| **ADO Releases** | Release approval gate completion |
| **JIT (Just-In-Time)** | JIT access request approval status |

## Features

- **Round-robin rotation** across a strict approver list (ICs under your manager)
- **Auto-escalation** — if no response within 1 hour, moves to next IC
- **Live dashboard** — see all open approvals, current assignee, time remaining
- **Manual overrides** — pause, resume, stop tracking, or re-queue any request
- **Windows desktop notifications** — toast notification when an approval lands
- **Audit log** — full history of who was asked and when

## Quick Start (Docker Compose)

> **Note:** Docker Compose is the primary deployment method. The `k8s/` directory is kept for future reference only.

### 1. Configure

Config lives at `C:\Users\yourname\docker\appdata\approval-bot\config.yaml`. Edit it with:
- Your ADO organization, project, and PAT
- The list of approver aliases (ICs under your manager)
- Round-robin timeout (default 60 minutes)

### 2. Set environment variables

```bash
cp .env.example .env
# Edit .env with your ADO_PAT and GRAPH_ACCESS_TOKEN
```

### 3. Start the bot

```bash
docker-compose up -d
```

The dashboard will be available at `http://localhost:51032`.

### 4. Stop the bot

```bash
docker-compose down
```

Data persists in `C:\Users\yourname\docker\appdata\approval-bot\` — the SQLite DB at `approvals.db` survives restarts and `docker-compose down`.

### 5. Run tests

```bash
docker-compose --profile test run --rm tests
```

### Local development (without Docker)

```bash
pip install -r requirements.txt
python -m src.main
```

## Dashboard

The web dashboard shows:

| Column | Description |
|--------|-------------|
| **Request** | Link to the ADO PR/Build/Release/JIT item |
| **Type** | PR, Build, Release, or JIT |
| **Current Approver** | Who currently has the request |
| **Assigned At** | When the current approver received it |
| **Time Remaining** | Countdown until auto-escalation |
| **Status** | Active, Paused, Approved, Stopped |
| **Actions** | Pause / Resume / Stop / Re-queue buttons |

## Configuration

See `config.example.yaml` for all options. Key settings:

```yaml
round_robin:
  timeout_minutes: 60          # Time before escalating to next IC
  poll_interval_seconds: 120   # How often to check for approval status
  escalation_check_seconds: 60 # How often to check escalation timers

approvers:
  - alias: "jdoe"
    name: "Jane Doe"
    email: "jdoe@microsoft.com"
  # ... more ICs
```

## Architecture

```
┌─────────────┐     ┌──────────────┐     ┌─────────────────┐
│  ADO Client  │────▶│   Approval   │────▶│  Round-Robin     │
│  (PR/Build/  │     │   Monitor    │     │  Engine          │
│   Release)   │     └──────────────┘     └─────────────────┘
├─────────────┤            │                       │
│  JIT Client  │           ▼                       ▼
└─────────────┘     ┌──────────────┐     ┌─────────────────┐
                    │   SQLite DB  │     │  Notifier       │
                    │   (State)    │     │  (Win Toast)    │
                    └──────────────┘     └─────────────────┘
                           │
                           ▼
                    ┌──────────────┐
                    │  Dashboard   │
                    │  (FastAPI)   │
                    └──────────────┘
```

## License

Internal use only.

