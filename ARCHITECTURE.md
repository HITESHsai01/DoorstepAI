# Doorstep AI — System Architecture

## 1. High-Level Overview

**Doorstep AI** is a single-container full-stack application combining a **FastAPI** backend, an **SQLAlchemy** operational store (SQLite WAL for single-node pilots; PostgreSQL-ready via `DATABASE_URL`), and a **React + TypeScript + Vite** frontend serving both the Gurugram **Ops Console** and the **Customer Chat + Interactive Voice Call** simulators.

```mermaid
flowchart LR
    subgraph External["External Services"]
        TMS["Dellivery TMS Sandbox\n(30 rpm, 5xx, dropped acks)"]
        GEMINI["Gemini API\n(Flash Lite NLU + Flash TTS)"]
        GROQ["Groq API\n(Llama 3.3/3.1 Fallback + Whisper STT)"]
    end

    subgraph Backend["FastAPI Backend (app/)"]
        API["API Layer\n/api/chat, /api/ops, /api/voice, /api/eval, /health"]
        ORCH["Orchestrator & Lock\n(agent/orchestrator.py)"]
        SAFE["Safety & PII Vault\n(agent/safety.py)"]
        DATES["IST Date & Weekday Parser\n(agent/dates.py)"]
        LLM["3-Tier NLU Adapter\n(agent/llm.py)"]
        OUTBOX["Durable Outbox & Reconciler\n(tms/outbox.py)"]
        TCLIENT["Priority TMS Client\n(tms/client.py)"]
        VOICE["Voice Service\n(services/voice.py)"]
        DB[("SQLite WAL / PostgreSQL\n8 Core Tables")]
    end

    subgraph Frontend["React SPA (frontend/)"]
        OPS["Ops Console + Shipment Detail"]
        CHAT["Customer Chat Simulator"]
        VMODAL["Two-Way VoiceCallModal\n(MediaRecorder + Web Speech Fallback)"]
    end

    OPS -->|"X-Ops-Key"| API
    CHAT -->|"X-Chat-Token"| API
    VMODAL --> API
    API --> ORCH
    API --> VOICE
    ORCH <--> SAFE
    ORCH --> DATES
    ORCH --> LLM
    ORCH --> OUTBOX
    ORCH <--> DB
    OUTBOX --> TCLIENT
    TCLIENT --> TMS
    LLM --> GEMINI
    LLM --> GROQ
    VOICE --> GROQ
    VOICE --> GEMINI
```

---

## 2. Conversation & Shipment State Machine

Every customer turn passes through [`handle_customer_turn`](../backend/app/agent/orchestrator.py) using a two-phase per-conversation `asyncio.Lock` (`get_conversation_lock`) so an in-flight LLM call cannot block human takeover **and** cannot overwrite state after Ops claims control.

```mermaid
stateDiagram-v2
    [*] --> OPEN
    OPEN --> OUTREACH_SENT: start_conversation() sends localized opener
    OUTREACH_SENT --> COLLECTING: Customer replies
    OUTREACH_SENT --> OPTED_OUT: Deterministic STOP / opt-out
    OUTREACH_SENT --> HUMAN_TAKEOVER: Ops Take Over (_pre_takeover_state saved)
    OUTREACH_SENT --> SUPERSEDED: New chat started for same AWB

    COLLECTING --> AWAITING_CONFIRMATION: Valid date+slot / verified pincode+address / prepaid / rto
    COLLECTING --> CLOSED_POLITELY: Abuse detected (zero TMS write)
    COLLECTING --> OPTED_OUT: STOP / opt-out

    AWAITING_CONFIRMATION --> COLLECTING: Customer rejects or edits
    AWAITING_CONFIRMATION --> WRITE_PENDING: Customer confirms + executable draft verified
    AWAITING_CONFIRMATION --> HUMAN_TAKEOVER: Ops Take Over (_pre_takeover_state preserved)
    HUMAN_TAKEOVER --> AWAITING_CONFIRMATION: Ops Release restores saved state

    WRITE_PENDING --> RESOLVED: TMS write succeeded or reconciled
    WRITE_PENDING --> ESCALATED_HUMAN: Unrecoverable TMS failure

    OPTED_OUT --> [*]: Local + remote opt-out lock enforced
    RESOLVED --> [*]
```

### Turn Execution Pipeline (`orchestrator.py`)
1. **Persistence & Redaction:** Incoming customer message is masked via `mask_pii()` against `pii_vault` plus phone/email/UPI regexes before saving `sanitized_text` and logging `customer_replied`.
2. **Pre-LLM Lock & Guards:** Under `get_conversation_lock(conversation_id)`:
   - Silently returns `{"messages": []}` if `shipment.opt_out` or `conv.state in ("OPTED_OUT", "SUPERSEDED")`.
   - **STOP Opt-Out First:** Runs `is_opt_out_message(text)` **before** the human-mode early return so a customer saying `STOP` during Ops takeover immediately locks out all channels.
   - **Human Mode:** If `conv.mode == "human"` or `conv.state == "HUMAN_TAKEOVER"`, skips bot generation cleanly.
   - **Abuse & Prompt Injection:** Blocks profanity (`CLOSED_POLITELY` + escalation contact, zero TMS writes) and injection markers (`prompt_injection_blocked` timeline event, zero state mutation).
3. **LLM Call Outside Lock:** `analyze_customer_turn()` inspects `sanitized_text` (never holding the lock during network I/O) wrapped in `<untrusted_customer_message>` tags alongside live IST 4-day calendar context (`format_ist_calendar_context()`).
4. **Post-LLM Lock & Validation:** Re-acquires lock and calls `db.refresh(conv, shipment)` to drop stale replies if Ops took over or the customer opted out mid-request. Enforces post-LLM `has_forbidden_promise` and `has_prompt_leak` guards (`policy_blocked`), confirmation gating (`_has_executable_draft`), deterministic date/weekday (`dates.py`), and live TMS pincode serviceability (`check_pincode`) before touching TMS writes.
5. **Single Egress Gate (`_save_bot_message`):** Calls `enforce_egress_opt_out(shipment)`, re-checks promise/leak filters, restores **only** `SAFE_DISPLAY_TOKENS = {"[NAME]"}` (redacting any echoed `[PHONE]`, `[EXISTING_ADDR]`, `[EMAIL]`, `[UPI]`), and persists the reply.

---

## 3. Resilient TMS Integration & Zero Double-Booking Outbox

Karan's primary TMS risks—**30 req/min rate limits**, **random 5xx failures**, **lossy webhooks**, and **dropped responses after successful writes**—are handled across `app/tms/client.py` and `app/tms/outbox.py`:

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant DB as WriteOutbox & Timeline
    participant C as TmsClient (28 rpm Bucket)
    participant TMS as Dellivery TMS

    O->>DB: Check / Insert deterministic sha256 Idempotency-Key
    alt Already status == "succeeded"
        DB-->>O: Return cached response (event: write_deduped)
    else New write attempt
        O->>C: POST /v1/shipments/{awb}/... + Idempotency-Key
        C->>TMS: HTTP POST (priority="high")
        Note over TMS,C: TMS commits write, HTTP ack dropped (502 / Timeout)
        C->>TMS: Retry up to 3x with SAME Idempotency-Key + jitter
        alt Still ambiguous after retries
            C->>TMS: GET /v1/shipments/{awb}
            alt Mutation present in TMS snapshot
                DB-->>DB: Mark outbox=succeeded (event: write_reconciled)
            else Not confirmed
                DB-->>DB: Mark outbox=ambiguous & escalate to Ops
            end
        end
    end
```

- **Priority Rate Limiting (`PriorityTokenBucket`):** Caps outbound traffic at **28 req/min** (`reserved_high=8`), prioritizing live write-backs and pincode checks over background list scans (`priority="low"`). Honors `Retry-After` on `429` and uses exponential backoff + jitter on `5xx`/timeouts.
- **24-Hour Pincode Cache:** `TmsClient._pincode_cache` avoids burning TMS quota on repeat 6-digit checks, while regex `^\d{6}$` rejects malformed inputs (e.g., 5-digit typos) locally at zero API cost.
- **Tenant Key Isolation (`tenant_key_hash`):** `_CLIENTS` caches `TmsClient` instances by truncated SHA-256 of the API key (`_CLIENT_BY_CONV`, `_EVAL_KEY_BY_CONV`), keeping concurrent eval tenants isolated without persisting raw API keys to the database.
- **Fail-Safe Opt-Out Persistence:** In `_execute_opt_out`, if the remote `/opt-out` TMS call raises an error, the failed `WriteOutbox` record and `opt_out_remote_failed` timeline event are retained for reconciliation while local `shipment.opt_out = True` is persisted immediately after the single final opt-out reply.

---

## 4. Multilingual 3-Tier NLU & Deterministic Calendars

| Tier | Provider / Model | Timeout & Retry Behavior | Purpose |
| :--- | :--- | :--- | :--- |
| **1. Primary** | Gemini (`gemini-3.1-flash-lite-preview`) | `20.0s` client timeout, 1 retry after `0.5s` on `TimeoutException`/`429`/`503` | High-accuracy EN / Hinglish / Devanagari / Tamil JSON extraction |
| **2. Fallback** | Groq (`llama-3.3-70b-versatile` → `llama-3.1-8b-instant`) | `20.0s` timeout, `temp=0.1`, `max_tokens=512`; auto-retries once without `response_format` on `400 json_validate_failed` + `_extract_json_object` brace extraction | Eliminates reasoning-model JSON failures when Gemini rate-limits or times out |
| **3. Offline** | `_heuristic_fallback` (also active under `EVAL_OFFLINE=1`) | Deterministic `0 ms` regex + Unicode script detection | Zero-cost resilience and deterministic CI/eval baseline |

### Deterministic Date, Weekday & Slot Rules (`dates.py`, `orchestrator.py`)
- **Explicit Weekday Extraction (`extract_explicit_weekday`):** Recognizes weekday names in English, Hinglish, Hindi, and Tamil (e.g., `"coming monday"`, `"somwar"`, `"सोमवार"`, `"திங்கள்"`). Always takes precedence over stale `draft_outcome_json["payload"]["date"]` or LLM date guesses when the customer names a weekday.
- **Window & Sunday Guard:** `resolve_reattempt_date` enforces `[today, today+3]` in `Asia/Kolkata` and automatically rejects Sundays, proposing the adjacent valid Mon–Sat date.
- **Slot-Hallucination Guard (`_text_mentions_slot`):** Even if an LLM guesses `"slot": "morning"` unprompted, `orchestrator.py` strips unmentioned slots unless explicitly present in the customer's text (including flexible-time phrases such as Tamil `"எப்போது வேண்டுமானாலும்"` without matching bare `"எப்போது"` = *"when?"*).

---

## 5. Security, Privacy & Auth Boundaries

- **PII Vault Isolation:** Raw `name`, `phone`, and `line1` live exclusively in `pii_vault`. All third-party LLM requests receive only `sanitized_text`; `unmask_pii(..., allowed_tokens={"[NAME]"})` replaces any echoed `[PHONE]`, `[EXISTING_ADDR]`, `[EMAIL]`, or `[UPI]` with `[REDACTED]`.
- **Clause-Aware Policy Guard (`has_forbidden_promise`):** Splits replies on sentence/conjunction boundaries (`.`, `!`, `?`, `;`, `,`, `but`, `however`, `lekin`, `पर`, `आனால்`) so earlier negations like *"No problem, we offer free delivery"* **cannot bypass** the filter (flagged as `True`), while legitimate refusals like *"No, we cannot give a refund"* pass (`False`). Also blocks sneaky waivers (`₹0`, `zero rupees`, `waive the amount`, `pay nothing`). Enforced across LLM output, egress, and manual Ops replies (`POST /api/ops/conversations/{id}/reply`).
- **Endpoint Auth Matrix:**
  - `/api/ops/*` & `/api/voice/ops/*`: Protected by `require_ops_auth` (`X-Ops-Key` via `hmac.compare_digest`). When `OPS_API_KEY` is unset, fails **closed (`503`)** unless `APP_ENV` is in `("development", "local", "test")` or `ALLOW_OPEN_OPS_DEMO=true` / `ALLOW_UNAUTHENTICATED_OPS=true`.
  - `/api/chat/start`: Optional `X-Chat-Key` enforced outside `development`/`dev`/`test`/`testing`.
  - `/api/chat/{id}/*` & `/api/voice/chat/{id}/*`: Require signed HMAC-SHA256 `X-Chat-Token` bound to `conversation_id:awb` (`401` missing, `403` mismatch/eval-owned thread).
  - `/api/eval/*`: Gated behind `ENABLE_EVAL_HOOKS` (`true` by default for sandbox evaluation).

---

## 6. Hybrid Voice & Database Layer

- **Voice Pipeline (`services/voice.py`, `api/voice_routes.py`, `VoiceCallModal.tsx`, `utils/speech.ts`):**
  - Supports interactive customer voice turns via **Groq Whisper (`whisper-large-v3-turbo`)** STT + **Gemini TTS (`gemini-2.5-flash-preview-tts`)** wrapping raw 24kHz 16-bit mono PCM into a standard WAV container.
  - Degrades cleanly to browser `SpeechRecognition` and `window.speechSynthesis` if `MediaRecorder`, Whisper, or Gemini TTS fails (`audio: null`), and enforces `enforce_egress_opt_out` (`403`) and human-takeover lock (`409` on Ops voice turn).
- **Data Model (8 SQLAlchemy Tables in `models.py`):**
  - `shipments`, `pii_vault`, `conversations`, `messages`, `write_outbox`, `timeline_events`, `brand_configs` (10 seeded D2C brands + `_default`), `sync_state`.
- **Single-Container Serving (`Dockerfile`, `main.py`):**
  - Multi-stage Docker build compiles `frontend/dist` with Node 20 and copies it into Python 3.11; FastAPI mounts `/assets` and safely serves SPA routes while blocking path traversal and unhandled `/api/*` paths.
