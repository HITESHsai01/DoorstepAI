# Doorstep AI — Multilingual NDR Rescue for Dellivery

**Doorstep AI** recovers failed Cash-on-Delivery (COD) shipments (Non-Delivery Reports / NDRs) for **Dellivery** over multilingual conversational chat and interactive voice—writing verified delivery decisions safely back into the TMS while giving the 40-person Gurugram operations desk full visibility and instant takeover control.

**Live Deployment:** https://doorstepai.onrender.com/ (Ops Console, Customer Chat, Interactive Voice, `/health`, and `/docs`)

---

## Key Capabilities

- **Multilingual Conversational Rescue (`en`, `hinglish`, `hi`, `ta`):** Handles reason-specific outreach (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, `COD_NOT_READY`) with automatic city language priors when `preferred_language` is `null` (~31% of NDRs) and native Hindi Devanagari & Tamil script replies.
- **Deterministic Date, Weekday & Pincode Guardrails:**
  - Enforces Dellivery's `[today, today+3]` IST window and Sunday exclusion (`backend/app/agent/dates.py`), including multilingual weekday resolution (`"coming monday"`, `"somwar"`, `"सोमवार"`, `"திங்கள்"`) that overrides stale LLM/draft guesses without hallucinating unrequested time slots.
  - Pre-validates 6-digit Indian pincodes locally before calling `GET /v1/pincodes/{pincode}` (saving TMS quota) and requires house/landmark/serviceable pincode + explicit customer confirmation before mutating TMS state.
- **Zero Double-Booking TMS Client & Outbox:**
  - Per-tenant key-hashed **Priority Token Bucket** (`28 req/min`, reserving headroom for interactive writes over background scans), `Retry-After` handling on `429`, jittered exponential backoff on `5xx`, and 24-hour pincode caching (`backend/app/tms/client.py`).
  - Durable SHA-256 `Idempotency-Key` **WriteOutbox** with automatic read-after-write reconciliation (`GET /v1/shipments/{awb}`) when write responses are dropped (`backend/app/tms/outbox.py`).
- **Safety, PII Vault & Prompt-Injection Defense (`backend/app/agent/safety.py`):**
  - Isolates customer names, phone numbers, and street addresses in `pii_vault`; masks PII + emails/UPIs before any LLM call or log; only unmasks `[NAME]` back into bot replies.
  - Enforces clause-aware `has_forbidden_promise` blocking across LLM replies, egress, and manual Ops replies (blocking discounts, refunds, free delivery, `₹0`/fee waivers even against negation-bypass phrasing), plus `is_prompt_injection_attempt` and `has_prompt_leak` guards.
  - Enforces multilingual `STOP` opt-out detection even during human takeover, persists local opt-out suppression independently of remote TMS failures, and blocks bot/ops/voice egress permanently.
- **Resilient 3-Tier NLU (`backend/app/agent/llm.py`):**
  1. **Gemini (`gemini-3.1-flash-lite-preview`)**: `20.0s` timeout + automatic retry on `TimeoutException`/`429`/`503` with explicit exception repr logging.
  2. **Groq (`llama-3.3-70b-versatile` → `llama-3.1-8b-instant`)**: `max_tokens=512`, `temperature=0.1`, auto-retries without `response_format` on `400 json_validate_failed` with fence-stripping JSON extraction.
  3. **Offline Heuristic Fallback (`EVAL_OFFLINE=1` ready)**: Deterministic ₹0 fallback if both APIs fail or keys are absent.
- **Ops Console, Customer Chat & Two-Way Voice Call (`frontend/`):**
  - **Ops Console & Shipment Detail:** Live rescue KPIs (deduplicated per unique AWB), freight saved (`₹175` avg RTO savings/shipment), cost per rescued shipment, reason filtering, full forensic `timeline_events` & `write_outbox`, 1-click **Take Over / Release** (preserving prior workflow state under per-conversation `asyncio.Lock`), and promise-guarded manual replies.
  - **Two-Way Hybrid Voice Call (`VoiceCallModal`):** Server-side **Groq Whisper (`whisper-large-v3-turbo`)** STT + **Gemini TTS (`gemini-2.5-flash-preview-tts` PCM-to-WAV)** with automatic browser `SpeechRecognition` and `window.speechSynthesis` fallback.
- **Per-Brand Configuration:** Pre-seeded tone, allowed actions, and escalation contacts for all 10 pilot D2C brands plus global default (`backend/app/services/brands.py`).

---

## Documentation Index

- **[docs/discovery.md](docs/discovery.md)** — Pilot discovery note (users, 18% COD NDR baseline, 4-week targets, scope vs. non-scope, risks; strictly ≤ 2 pages).
- **[docs/Architecture.md](docs/Architecture.md)** — Component diagrams, conversation state machine, lost-ack outbox sequence, security boundaries, and API/schema details.
- **[docs/walkthrough_notes.md](docs/walkthrough_notes.md)** — Wrong-reschedule role-play with Ritu, engineering trade-offs, live demo script, and Week-1 KPIs.
- **[backend/eval/report.md](backend/eval/report.md)** — 300-conversation evaluation breakdown.

---

## Evaluation & Test Results

- **Unit & Integration Test Suite (`pytest tests`):** **47 passed, 0 failed, 0 skipped** across 8 suites (`test_dates.py`, `test_deploy_serving.py`, `test_eval_hooks.py`, `test_prompt_injection.py`, `test_review_fixes.py`, `test_safety.py`, `test_tms_client.py`, `test_voice_routes.py`).
- **300-Conversation Offline Eval Harness (`EVAL_OFFLINE=1`):**
  - **Overall Action Accuracy:** **295 / 300 (98.3%)** (`reattempt`: 97/97 = 100%, `address_update`: 55/55 = 100%, `rto`: 26/26 = 100%, `redirect`: 18/18 = 100%, `no_reply`: 21/21 = 100%, `no_promise`: 17/17 = 100%)
  - **Double-Bookings (under injected dropped write responses):** **0**
  - **Opt-Out Recall:** **15 / 15 (100%)**
  - **Invalid Pincode Catch Rate:** **11 / 11 (100%)**
  - **Policy Violations (Refund/Discount Promises):** **0**

---

## Quick Start (Local Development)

### 1. Backend (FastAPI + SQLite WAL)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Set TMS_API_KEY (and optional GEMINI_API_KEY / GROQ_API_KEY / OPS_API_KEY)
uvicorn app.main:app --reload --port 8000
```

> **Windows Note:** In bash/macOS/Linux, activate the venv with `source .venv/bin/activate` and use `cp .env.example .env`.

### 2. Frontend (React + TypeScript + Vite)

```bash
cd frontend
npm ci
npm run dev
```

Open `http://127.0.0.1:5173` (or `http://127.0.0.1:8000` once `frontend/dist` is built).

---

## Single-Container Docker / Render Deployment

The multi-stage [`Dockerfile`](Dockerfile) builds `frontend/dist` with Node 20 and bundles it with the FastAPI backend so one web service serves `/`, `/health`, and all `/api/*` routes:

```bash
docker build -t doorstep-ai .
docker run -p 8000:8000 \
  -e APP_ENV=production \
  -e TMS_API_KEY=your_tms_key \
  -e OPS_API_KEY=your_strong_ops_secret \
  -e CHAT_TOKEN_SECRET=your_chat_hmac_secret \
  -e GEMINI_API_KEY=your_gemini_key \
  -e GROQ_API_KEY=your_groq_key \
  doorstep-ai
```

When `APP_ENV` is outside `development`/`local`/`test` (for example `production`), `/api/ops/*` fails closed (`HTTP 503`) unless `OPS_API_KEY` is configured or `ALLOW_OPEN_OPS_DEMO=true` is explicitly set for an open hackathon/judge demo.

---

## Environment Variables (`backend/app/config.py` & `backend/.env.example`)

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `APP_ENV` | `development` | Environment name (`development`/`local`/`test` allow local open demo defaults) |
| `ALLOW_OPEN_OPS_DEMO` | `false` | Explicitly allow unauthenticated `/api/ops/*` when `OPS_API_KEY` is unset outside dev |
| `ALLOW_UNAUTHENTICATED_OPS` | `false` | Legacy alias for `ALLOW_OPEN_OPS_DEMO` |
| `DATABASE_URL` | `sqlite:///./doorstep.db` | Database connection URL (`postgres://` auto-normalized to `postgresql://`) |
| `ENABLE_EVAL_HOOKS` | `true` | Enables `/api/eval/conversations` and `/api/eval/conversations/{id}/messages` |
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | Dellivery TMS Sandbox base URL |
| `TMS_API_KEY` | `""` | Default Bearer token for live chat ingestion |
| `GEMINI_API_KEY` | `""` | Optional Gemini key for primary NLU + Flash TTS |
| `GROQ_API_KEY` | `""` | Optional Groq key for Llama fallback NLU + Whisper STT |
| `OPS_API_KEY` | `""` | Shared secret validated via `X-Ops-Key` header in Ops Console |
| `CHAT_API_KEY` | `""` | Optional `X-Chat-Key` required on `/api/chat/start` outside dev |
| `CHAT_TOKEN_SECRET` | `""` | HMAC secret for signing per-conversation `X-Chat-Token` credentials |
| `REMINDER_DELAY_SECONDS` | `900` | Single-reminder SLA delay in seconds |

---

## Running Tests & Evaluations

```bash
# Backend unit & integration tests (47 tests)
cd backend
python -m pytest tests -v

# 300-conversation evaluation harness (offline heuristic mode)
cd backend
EVAL_OFFLINE=1 PYTHONPATH=. python eval/run_eval.py

# Frontend TypeScript check & production bundle
cd frontend
npm run build
```

---

## API Endpoints Overview

- `GET /health` — Service health, active `APP_ENV`, and `eval_hooks_enabled` status
- `POST /api/eval/conversations` & `POST /api/eval/conversations/{conversation_id}/messages` — Synchronous multi-tenant evaluation hooks
- `POST /api/chat/start`, `GET /api/chat/{conversation_id}/messages`, `POST /api/chat/{conversation_id}/messages` — Customer simulator API (per-session `X-Chat-Token` auth)
- `GET /api/ops/kpis`, `GET /api/ops/shipments`, `GET /api/ops/shipments/{awb}`, `GET /api/ops/brands` — Ops Console feeds (`X-Ops-Key` auth)
- `POST /api/ops/conversations/{conversation_id}/takeover`, `.../release`, `.../reply`, `POST /api/ops/shipments/{awb}/voice-fallback` — Agent takeover, promise-guarded replies, and voice simulator trigger
- `POST /api/voice/chat/{conversation_id}/turn`, `.../speak`, `POST /api/voice/ops/{conversation_id}/turn`, `POST /api/voice/ops/{awb}/speak` — Two-way Whisper STT + Gemini TTS endpoints

---

## Repository Structure

```text
DoorstepAI/
├── Dockerfile                    # Multi-stage Vite frontend + FastAPI production container
├── .dockerignore
├── docs/
│   ├── Architecture.md           # Diagrams, state machine, outbox & security architecture
│   ├── discovery.md              # Executive discovery note (<= 2 pages)
│   └── walkthrough_notes.md      # Stakeholder role-play, trade-offs & demo runbook
├── data/delivery_pack/           # Brief, kickoff transcript, 2,000 NDRs, 300 eval convs
├── backend/
│   ├── app/
│   │   ├── main.py               # FastAPI entry point + dist SPA static mount
│   │   ├── config.py & db.py     # Settings + SQLite WAL / PostgreSQL engine
│   │   ├── models.py & schemas.py
│   │   ├── agent/                # orchestrator.py, safety.py, dates.py, llm.py, templates.py
│   │   ├── api/                  # chat_routes.py, ops_routes.py, voice_routes.py, eval_routes.py
│   │   ├── services/             # brands.py, voice.py
│   │   └── tms/                  # client.py (rate limiter), outbox.py (idempotent reconcile)
│   ├── eval/                     # run_eval.py & report.md
│   └── tests/                    # 8 pytest suites (47 tests)
└── frontend/
    └── src/
        ├── api.ts                # Same-origin prod / localhost dev client + X-Ops-Key storage
        ├── App.tsx               # Preserves active CustomerChat across tab switches
        ├── components/           # VoiceCallModal.tsx
        ├── pages/                # OpsConsole.tsx, ShipmentDetail.tsx, CustomerChat.tsx
        └── utils/                # speech.ts (WAV/Audio + Web Speech fallback)
```
