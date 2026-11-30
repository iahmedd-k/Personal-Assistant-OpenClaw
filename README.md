# ⚡ OpenClaw Headless Personal Assistant — System Architecture & Configuration Guide

> **Target Audience:** Future AI Agents, Developers, and Maintainers.  
> **Owner / Principal:** The personal account owner.  
> **Core Operating Mode:** **100% Headless & WhatsApp-First.** There is intentionally **NO web frontend UI**. All interactions occur directly via WhatsApp.

---

## 1. 🏗️ High-Level System Architecture

```mermaid
flowchart TD
    User([Owner via WhatsApp]) <-->|WhatsApp Multi-Device WS| Bridge[WhatsApp Baileys Bridge\napp/services/whatsapp_bridge.mjs]
    Bridge <-->|HTTP POST Webhook\nlocalhost:8080/api/whatsapp/webhook| Server[FastAPI Headless Backend\nmain.py :8080]
    
    Server <--> Brain[Groq Cloud LPU Brain\nopenai/gpt-oss-120b\ngroq_service.py]
    
    Brain <--> ExpenseSvc[Financial CFO Engine\nexpense_service.py]
    ExpenseSvc <-->|POST JSON| GSheet[Google Sheet Webhook\nTab: Finnaces]
    ExpenseSvc <--> LocalLedger[(data/expenses.json\ndata/recurring_bills.json)]
    
    Brain <--> EmailSvc[AU Email Atom Feed\nemail_service.py]
    EmailSvc <-->|Cookie Auth| GMail[Configured Email Service]
    
    Brain <--> AcadSvc[Academic & Timetable\nacademic_service.py]
    AcadSvc <--> SchedStore[(data/class_schedule.json\ndata/assignments.json)]
```

---

## 2. 🔐 Key Entities & Identity Whitelist

| Entity | Value | Purpose |
|---|---|---|
| **Owner** | Personal account owner | The only authorized user of this assistant. |
| **Phone / LID** | Local `.env` configuration | WhatsApp owner allowlist; never commit these identifiers. |
| **Email** | Local configuration | Account details are kept out of this guide. |
| **Class Section** | `BSCS-VII-A (Shift-II)` | Department of Computer Science, Air University Islamabad. |
| **Primary AI Model** | `openai/gpt-oss-120b` | Groq high-speed LPU inference engine. |

> [!IMPORTANT]
> **Strict Privacy Whitelist:** `whatsapp_bridge.mjs` only processes sender IDs listed in `WHATSAPP_OWNER_ALLOWLIST`. Other senders are ignored.

---

## 3. 🧩 Core Subsystems & How They Work

### A. WhatsApp Baileys Bridge (`app/services/whatsapp_bridge.mjs`)
- **Technology:** Node.js using `@whiskeysockets/baileys` (Multi-Device WebSockets).
- **Runtime:** Uses portable Node.js located at:
  `%LOCALAPPDATA%\OpenClaw\deps\portable-node\node.exe`.
- **Session Credentials:** Persisted in [data/whatsapp_auth/](./data/whatsapp_auth/).
  > [!CAUTION]
  > Never delete `data/whatsapp_auth/`. Deleting this folder unlinks WhatsApp and forces a re-scan of the QR code.
- **Message Flow:**
  1. Receives message from WhatsApp WebSocket.
  2. Verifies sender against the owner allowlist in local runtime configuration.
  3. Sends HTTP POST to `http://localhost:8080/api/whatsapp/webhook` with `{ "sender": sender, "message": text }`.
  4. Waits for FastAPI reply `{ "result": { "response": "..." } }`.
  5. Relays the AI response back to the owner's WhatsApp chat.

---

### B. Groq AI Brain & Context Engine (`app/services/groq_service.py`)
- **Inference Provider:** Groq Cloud LPU.
- **Model:** `openai/gpt-oss-120b` (with auto-fallback to `openai/gpt-oss-20b`).
- **Intent handling:** Every message is first sent to the model for structured intent extraction. The application validates extracted fields and executes supported actions against local services; missing or ambiguous details trigger a clarification instead of a guessed write.
- **Dynamic Context Injection:**
  Every user message sent through `groq_service.chat()` automatically injects:
  - Current Pakistan Standard Time (PKT, UTC+5).
  - Active Air University timetable for today and tomorrow.
  - Pending assignments and due dates.
  - Active financial summary (Current Account Balance, Total Cash Added, Total Spent, and recurring bills).
  - Active tasks and long-term goals.
- Chat transcripts are no longer retained or sent to the AI as context. Any existing `data/chat_history.json` is left untouched and is not read.
- Substantive standalone personal statements classified as notes are saved verbatim with a timestamp; greetings, acknowledgments, questions, and requests are not auto-saved. Listing or reading saved notes is handled locally; saved-note context is supplied to the AI only for questions about notes or previously shared information.
- Email context uses the local cache; live mailbox access is performed only for explicit email actions, not on every chat turn.

---

### C. Real Account Balance Ledger & Google Sheet Sync (`app/services/expense_service.py`)
- **Philosophy:** Operates as a real bank / cash-in-hand ledger. There are **NO artificial budget caps or monthly limits**.
- **Google Apps Script Webhook:**
  `<configured locally; do not commit>`
- **Target Sheet Tab:** Exclusively targets the tab named **`Finnaces`**.
- **Sheet columns:**
  `Date | Category | Description | Amount | Type | Balance | Record ID | Status | Due Date | Person | Direction | Amount Repaid | Amount Left | Updated At`
- **Account Balance Rules:**
  - **Adding Cash / Inflow:** When the owner adds money (e.g. *"added 10000"*, *"got 5000 pocket money"*, or *"my balance is 25000"*), the amount is credited directly to his **Account Balance**.
  - **Spending / Outflow:** When the owner logs an expense (e.g. *"spent 350 biryani"*), the amount is deducted from his **Account Balance**.
  - **Incomplete Expense:** If the owner says *"spent money"*, the assistant asks: *"How much did you spend in PKR?"*
  - **Recurring Bills & Deadlines:** Records fixed commitments in [data/recurring_bills.json](./data/recurring_bills.json) without deducting them prematurely until actually paid.
  - **Google Sheets Sync:** Transactions, loans, due payments, recurring bills, and the wallet snapshot use stable record IDs for idempotent upserts. Sheet history is preserved; removed records are marked as voided or removed rather than deleting rows. A full synchronization can be run with `expense_service.sync_all_financial_data()`. Sync failures are reported independently of the local ledger write.

---

### D. Air University Student Email Feed (`app/services/email_service.py`)
- **Student Email:** `<configured email>`
- **Constraint Solved:** Air University restricts standard IMAP and disables Google App Passwords for student accounts.
- **Bypass Mechanism:** Authenticated Google Session Cookies:
  - Stored in [data/gmail_cookies.json](./data/gmail_cookies.json).
  - Critical root cookies: `SID`, `HSID`, `__Secure-1PSID`, and `OSID`.
  - Queries Google's live XML Atom feed:
    `https://mail.google.com/mail/feed/atom`
  - Parses real-time sender, subject, summary, and date of unread academic emails without requiring IMAP access.

---

### E. Academic Schedule & Timetable (`app/services/academic_service.py`)
- **Class Schedule Data:** [data/class_schedule.json](./data/class_schedule.json)
  - Timetable for BSCS-VII-A (Shift-II): Monday through Thursday (03:45 PM – 09:30 PM).
  - Courses: Data Mining (Lab & Theory), FYP-I, Artificial Intelligence, Technical Writing, etc.
- **Assignments:** [data/assignments.json](./data/assignments.json).

---

## 4. 📁 Project Structure

```
assistant/
├── app/
│   ├── config.py              # Environment variables & runtime settings
│   ├── main.py                # ASGI re-export
│   ├── services/
│   │   ├── groq_service.py    # AI brain, system prompt & dynamic context builder
│   │   ├── whatsapp_service.py# WhatsApp state controller & webhook router
│   │   ├── whatsapp_bridge.mjs# Baileys WhatsApp WebSocket gateway (Node.js)
│   │   ├── expense_service.py # Google Sheet sync & financial CFO logic
│   │   ├── email_service.py   # Air University cookie-based Atom feed parser
│   │   ├── academic_service.py# BSCS timetable & assignments manager
│   │   ├── alert_service.py   # Class alerts, daily briefings, and habit reminders
│   │   ├── habit_service.py   # Daily habit tracking, streaks, and schedules
│   │   ├── memory_service.py  # Persistent notes, tasks, goals, & pending actions
│   │   └── openclaw_service.py# OpenClaw tool registry & gateway manager
│   └── routers/
│       ├── chat.py            # /api/chat endpoints
│       ├── whatsapp.py        # /api/whatsapp/* webhook & status
│       ├── expense.py         # /api/expense/* ledger & config
│       ├── email.py           # /api/email/* inbox & cookies
│       ├── academic.py        # /api/academic/* assignments
│       ├── notify.py          # /api/notify external alert forwarding
│       ├── tools.py           # /api/tools/* notes & tasks
│       └── openclaw.py        # /api/openclaw/* gateway status
├── data/                      # Active storage ledgers & credentials
│   ├── class_schedule.json    # Air University BSCS-VII-A schedule
│   ├── gmail_cookies.json     # AU Google session cookies (SID, HSID, etc.)
│   ├── expenses.json          # Local expense ledger cache
│   ├── expense_config.json    # Google Sheet Webhook URL
│   ├── recurring_bills.json   # Recurring commitments (Rent, bills)
│   ├── assignments.json       # Academic deadlines
│   ├── habits.json            # Active habits and streak definitions
│   ├── habit_logs.json        # Habit completion logs
│   ├── chat_history.json      # Legacy file, if present; never read or modified
│   ├── notes.json             # Personal notes
│   ├── tasks.json             # To-do items
│   └── whatsapp_auth/         # Baileys multi-device cryptographic keys
├── main.py                    # Clean FastAPI headless application
├── run.py                     # Server bootstrap
├── requirements.txt           # Python dependencies
├── openclaw.json              # OpenClaw agent configuration
└── .env                       # API keys & configuration
```

---

## 5. 🛠️ How to Run & Operate the Assistant

### A. Starting the FastAPI Headless Backend
```bash
python run.py
```
Starts the backend server on `http://localhost:8080` (or `http://0.0.0.0:8080`).

### B. Starting the WhatsApp Baileys Bridge
Set `WHATSAPP_OWNER_ALLOWLIST` in the ignored local `.env` file to the comma-separated owner phone/LID IDs. Then ask the backend to pair:
```powershell
Invoke-RestMethod -Method Post http://localhost:8080/api/whatsapp/pair
```
The backend passes its loaded environment to the bridge. The bridge refuses to start without an owner allowlist and ignores senders outside it. Check `/api/whatsapp/status` for pairing status; credentials remain in `data/whatsapp_auth/`.

### C. Isolated Oracle Docker Deployment
`compose.yml` runs the assistant separately from other services, limits it to 0.5 CPU and 512 MB RAM, persists `data/`, and binds its API to host loopback only on port 8001. Pairing is available through an SSH tunnel; open `/api/whatsapp/qr.png` in a browser to scan the current QR code. The bridge starts automatically and is restarted if its process exits. `/api/whatsapp/status` checks the bridge's live health rather than trusting saved status; failed morning and night briefs retry twice within ten minutes.

---

## 6. WhatsApp and Personal Workflow Behavior

- Add tasks with `task: submit the assignment by Friday`; complete one with `done task <id>`.
- Task and loan deadlines are stored as text. Automatic reminder notifications are not implemented.
- Log expenses with phrases such as `spent 350 biryani`; use `paid 75 to Ali` to repay a loan you owe, and `received 25 from Ali` when someone repays a loan you gave.
- Clearing expenses requires a confirmation and clears only local expense entries; it does not change wallet cash, income, loans, or Google Sheets.
- One-off due payments are stored separately from recurring bills. The assistant asks for clarification rather than guessing when a financial update is ambiguous.
- Email search covers only messages available in the recent feed/cache; full-mailbox search is not supported.
- WhatsApp replies are formatted for WhatsApp. Direct sends through `/api/whatsapp/send` are limited to numbers in `WHATSAPP_OWNER_ALLOWLIST`; the bridge control port is loopback-only.
- Configure API keys, phone allowlists, and webhook URLs through ignored local runtime configuration. Do not put credentials or personal identifiers in this document or source control.

## 7. 🌐 REST API Endpoints Reference

For a complete explanation of all assistant subsystems, environment variables, and full API schemas/examples, see [docs/ASSISTANT_AND_API_GUIDE.md](./docs/ASSISTANT_AND_API_GUIDE.md).

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Returns headless system status and active endpoints. |
| `GET` | `/health` | Health check and Groq API readiness. |
| `POST` | `/api/notify` | Formats an incoming alert for WhatsApp and sends it to the owner. |
| `POST` | `/api/whatsapp/pair` | Starts the Baileys bridge and pairing flow. |
| `GET` | `/api/whatsapp/qr.png` | Private, uncached QR image for device pairing. |
| `POST` | `/api/whatsapp/webhook` | Ingests incoming WhatsApp message and returns AI reply. |
| `GET` | `/api/whatsapp/status` | Current WhatsApp bridge status and connected phone number. |
| `POST` | `/api/whatsapp/send` | Sends a message only to a number in the configured owner allowlist. |
| `POST` | `/api/chat` | Direct conversational endpoint for testing. |
| `GET` | `/api/expense/transactions` | Retrieves logged transactions. |
| `POST` | `/api/expense/add` | Logs an expense and syncs to Google Sheets. |
| `GET` | `/api/expense/summary` | Returns monthly budget, spent amount, and balance. |
| `GET` | `/api/email/inbox` | Returns recent student university emails from Atom feed. |
| `GET` | `/api/email/summary` | Generates a 2-sentence AI digest of recent student emails. |
| `GET` | `/api/academic/assignments` | Returns university assignments and statuses. |
| `GET` | `/api/tools/schedule` | Returns today's class schedule. |

---

## 8. ⚠️ Guidelines for Future AI Assistants & Maintainers

1. **DO NOT CREATE A WEB FRONTEND:**
   the owner explicitly requested no frontend or UI. Do not create HTML templates, static CSS/JS folders, or frontend dashboards unless explicitly instructed.
2. **DO NOT WIPE `data/whatsapp_auth/`:**
   This folder contains active Baileys cryptographic credentials. Deleting it unlinks WhatsApp.
3. **DO NOT EXPOSE OR CORRUPT `data/gmail_cookies.json`:**
   These cookies (`SID`, `HSID`) authenticate the live university email Atom feed. Never overwrite with mock/empty data.
4. **DO NOT HARDCODE PORT 8000:**
   The backend uses dynamic port resolution in `run.py` (defaults to 8080 if 8000 is occupied).
5. **ALWAYS RESPECT AHMED'S LID WHITELIST:**
   In `whatsapp_bridge.mjs`, never remove or bypass the check `<configured WhatsApp LID>` / `<configured owner number>`.
