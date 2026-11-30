# Personal Assistant — Architecture & API Guide

This document explains how the headless Personal Assistant works end-to-end and documents every REST API router exposed by the FastAPI backend.

> **Privacy Notice:** All phone numbers, WhatsApp IDs/LIDs, email addresses, API keys, and server addresses are configured in ignored runtime files (`.env` and `data/`) and are intentionally omitted from documentation.

---

## 1. System Overview

The assistant is a **100% headless, WhatsApp-first** personal assistant built with FastAPI (Python) and a Baileys WhatsApp WebSocket bridge (Node.js).

```mermaid
flowchart LR
    Owner([Owner on WhatsApp]) <-->|Multi-Device WS| Bridge[Baileys Bridge\nwhatsapp_bridge.mjs]
    Bridge <-->|POST /api/whatsapp/webhook\nPOST 127.0.0.1:8081/send| API[FastAPI Backend\nmain.py]
    ExtApp([Other Local App / Script]) -->|POST /api/notify| API
    API <--> Brain[Groq AI Brain\ngroq_service.py]
    Brain <--> Memory[(Notes, Tasks, Goals\nmemory_service.py)]
    Brain <--> Habits[(Habits & Briefings\nhabit_service.py / alert_service.py)]
    Brain <--> Finance[(Ledger & Google Sheets\nexpense_service.py)]
    Brain <--> Email[(Email Atom Feed\nemail_service.py)]
    Brain <--> Academic[(Schedule & Assignments\nacademic_service.py)]
```

### Core Subsystems

1. **FastAPI Backend (`main.py`, `run.py`, `app/config.py`)**
   - Loads configuration from `.env` and initializes `DATA_DIR` (`data/`).
   - Starts the WhatsApp bridge monitor and the background alert loop (`alert_service.start_alert_loop()`) via FastAPI lifespan.
   - Binds to `HOST:PORT` (default `0.0.0.0:8080`; mapped to `127.0.0.1:8001` in `compose.yml`).

2. **WhatsApp Bridge (`app/services/whatsapp_service.py`, `app/services/whatsapp_bridge.mjs`)**
   - Connects to WhatsApp Multi-Device using `@whiskeysockets/baileys`.
   - Enforces a strict sender allowlist (`WHATSAPP_OWNER_ALLOWLIST`) so messages from non-owner accounts are ignored.
   - Persists session keys in `WHATSAPP_AUTH_DIR` (defaults to `data/whatsapp_auth/`; configurable in `compose.yml` for isolated relinking).
   - Exposes a loopback-only control server on `127.0.0.1:8081` (`/health`, `/send`) for the FastAPI backend.
   - Automatically formats outgoing text (`format_whatsapp_message`) to convert Markdown into WhatsApp-friendly formatting and strip unsupported pictorial symbols.

3. **Groq AI Brain (`app/services/groq_service.py`)**
   - Uses Groq LPU inference (`GROQ_MODEL`, with `FALLBACK_MODEL`) for structured intent extraction and conversational replies.
   - Injects live context on each turn: current PKT time (`Asia/Karachi`), today/tomorrow class schedule, pending assignments, financial snapshot, and active tasks/goals.
   - Saves substantive personal statements as timestamped notes when classified as notes.

4. **Financial Ledger & Google Sheets Sync (`app/services/expense_service.py`)**
   - Tracks real wallet inflows, outflows, loans (given/taken), one-off due payments, and recurring bills in `data/`.
   - Syncs idempotently to a configured Google Apps Script webhook (`Finnaces` tab) without deleting historical rows.

5. **Email Feed (`app/services/email_service.py`)**
   - Reads unread emails from Google's XML Atom feed using session cookies stored in `data/gmail_cookies.json`.

6. **Academic, Habits, Notes & Alerts (`academic_service.py`, `habit_service.py`, `memory_service.py`, `alert_service.py`)**
   - Manages class timetables, assignments, daily habits/streaks, personal notes/tasks/goals, and scheduled morning/night briefings.

7. **OpenClaw Gateway (`app/services/openclaw_service.py`)**
   - Manages OpenClaw configuration and gateway process status.

---

## 2. Environment Configuration (`.env`)

All sensitive values belong in the ignored `.env` file:

| Variable | Purpose |
|---|---|
| `GROQ_API_KEY` | Groq API key for LLM inference |
| `GROQ_MODEL` / `FALLBACK_MODEL` | Primary and fallback model identifiers |
| `ASSISTANT_NAME` / `ASSISTANT_OWNER` | Assistant display name and owner name |
| `TIMEZONE` | Default `Asia/Karachi` |
| `WHATSAPP_PHONE_NUMBER` | Owner WhatsApp number (digits only, no `+`) |
| `WHATSAPP_OWNER_ID` | Primary owner WhatsApp ID |
| `WHATSAPP_OWNER_ALLOWLIST` | Comma-separated allowlisted owner numbers/LIDs |
| `WHATSAPP_WEBHOOK_VERIFY_TOKEN` | Verification token for `GET /api/whatsapp/webhook` |
| `NOTIFY_SECRET` | Optional shared secret for `POST /api/notify` (`X-Notify-Secret` header) |
| `WHATSAPP_BRIDGE_AUTOSTART` | Set `"true"` to start the bridge automatically on boot |

---

## 3. Complete REST API Reference

Base URL:
- Local development: `http://127.0.0.1:8080`
- Docker host loopback: `http://127.0.0.1:8001`

### System & Health (`main.py`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Returns service status, mode, model, and available endpoint prefixes. |
| `GET` | `/health` | Returns `status`, `mode`, `assistant`, `groq_model`, and `groq_ready`. |

---

### External Notifications (`/api/notify` — `app/routers/notify.py`)
Forwards alerts or messages from other local services/scripts directly to the owner's WhatsApp after applying WhatsApp formatting.

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/notify` | Formats and immediately sends a notification to the configured owner WhatsApp number. |

**Headers:**
- `Content-Type: application/json`
- `X-Notify-Secret: <NOTIFY_SECRET>` *(required only if `NOTIFY_SECRET` is set in `.env`)*

**Request Body:**
```json
{
  "source": "service-name",
  "subject": "Alert Subject",
  "body": "**Status:** Something important happened.",
  "message": "Optional alternative to body"
}
```
- At least one of `message`, `body`, or `subject` must be non-empty.
- Formatted messages longer than `4000` characters are truncated cleanly with `...`.

**Response (`200 OK`):**
```json
{
  "success": true,
  "recipient": "<OWNER_WHATSAPP_NUMBER>",
  "message_id": "...",
  "formatted_message": "*[service-name] Alert Subject*\n\n*Status:* Something important happened."
}
```

---

### Chat (`/api/chat` — `app/routers/chat.py`)
| Method | Path | Description |
|---|---|---|
| `POST` | `/api/chat` | Sends a message to `groq_service.chat()` and returns `{ response, model, source, session_id }`. |
| `GET` | `/api/chat/history` | Query params: `session_id` (default `"web-default"`), `limit` (default `50`). |

---

### WhatsApp (`/api/whatsapp` — `app/routers/whatsapp.py`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/whatsapp/status` | Live bridge status (`disconnected`, `waiting_qr_scan`, `connected`), `has_qr`, `configured_phone`, `total_messages`. |
| `GET` | `/api/whatsapp/qr.png` | Returns the current pairing QR PNG (`Cache-Control: no-store`) when `status == "waiting_qr_scan"`; `404` otherwise. |
| `POST` | `/api/whatsapp/pair` | Starts the Baileys bridge and initiates QR pairing. Optional JSON `{ "phone_number": "..." }`. |
| `POST` | `/api/whatsapp/disconnect` | Stops the bridge and marks the session disconnected. |
| `GET` | `/api/whatsapp/webhook` | Meta Cloud API webhook verification (`hub.mode`, `hub.verify_token`, `hub.challenge`). |
| `POST` | `/api/whatsapp/webhook` | Processes incoming WhatsApp messages (simplified `{ sender, message, message_id }` or Meta Cloud API payload). |
| `POST` | `/api/whatsapp/send` | Sends `{ "recipient": "...", "message": "..." }` only to an allowlisted owner number. |
| `GET` | `/api/whatsapp/messages` | Returns recent in-memory messages (`limit`, `1..500`, default `50`). |

---

### Expenses & Wallet (`/api/expense` — `app/routers/expense.py`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/expense/transactions` | Lists logged transactions (`limit` query param). |
| `GET` | `/api/expense/summary` | Returns current wallet balance, inflows, and spending summary. |
| `POST` | `/api/expense/add` | Logs a transaction and triggers Google Sheet sync. |
| `DELETE` | `/api/expense/{tx_id}` | Voids/removes a transaction by ID. |
| `GET` | `/api/expense/config` | Returns expense/webhook configuration status. |
| `POST` | `/api/expense/config` | Updates expense configuration (such as Google Sheet webhook URL). |

---

### Email (`/api/email` — `app/routers/email.py`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/email/inbox` | Fetches recent emails from the cookie-authenticated Atom feed. |
| `POST` | `/api/email/read/{email_id}` | Marks/reads a specific email by ID. |
| `GET` | `/api/email/config` | Returns email feed configuration status. |
| `POST` | `/api/email/config` | Updates email configuration. |
| `GET` | `/api/email/summary` | Generates a concise AI summary of recent emails. |
| `GET` | `/api/email/cookies/status` | Checks whether required Gmail session cookies are present. |
| `POST` | `/api/email/cookies/update` | Updates Gmail session cookies in `data/gmail_cookies.json`. |

---

### Academic & Briefings (`/api/academic` — `app/routers/academic.py`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/academic/assignments` | Lists assignments and statuses. |
| `POST` | `/api/academic/assignments` | Creates a new assignment. |
| `PUT` | `/api/academic/assignments/{assignment_id}/toggle` | Toggles completion status of an assignment. |
| `DELETE` | `/api/academic/assignments/{assignment_id}` | Deletes an assignment. |
| `POST` | `/api/academic/sync-gcr` | Syncs classroom/assignment data. |
| `GET` | `/api/academic/alerts/status` | Returns alert loop status. |
| `POST` | `/api/academic/alerts/check` | Triggers an immediate alert check. |
| `GET` | `/api/academic/reminders/preview` | Previews morning/night briefing content. |
| `POST` | `/api/academic/reminders/morning` | Triggers the morning briefing. |
| `POST` | `/api/academic/reminders/night` | Triggers the night briefing. |

---

### Tools (`/api/tools` — `app/routers/tools.py`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/tools/notes` | Lists saved personal notes. |
| `POST` | `/api/tools/notes` | Adds a personal note. |
| `DELETE` | `/api/tools/notes/{note_id}` | Deletes a note by ID. |
| `GET` | `/api/tools/tasks` | Lists tasks. |
| `POST` | `/api/tools/tasks` | Creates a task. |
| `PUT` | `/api/tools/tasks/{task_id}/complete` | Marks a task completed. |
| `DELETE` | `/api/tools/tasks/{task_id}` | Deletes a task by ID. |
| `GET` | `/api/tools/goals` | Lists long-term goals. |
| `POST` | `/api/tools/goals` | Adds a goal. |
| `GET` | `/api/tools/schedule` | Returns today's class schedule. |

---

### OpenClaw (`/api/openclaw` — `app/routers/openclaw.py`)
| Method | Path | Description |
|---|---|---|
| `GET` | `/api/openclaw/status` | Returns OpenClaw gateway status. |
| `GET` | `/api/openclaw/config` | Returns OpenClaw configuration. |
| `POST` | `/api/openclaw/gateway/start` | Starts the OpenClaw gateway. |
| `POST` | `/api/openclaw/gateway/stop` | Stops the OpenClaw gateway. |
