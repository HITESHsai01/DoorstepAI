# Project Plan — Dellivery NDR Rescue

> **Goal:** Build and ship an AI-powered multilingual NDR (Non-Delivery Report) rescue system for Dellivery within a 5-day Forward Deployed Engineer (FDE) engagement — rescuing failed Cash-on-Delivery (COD) orders over WhatsApp-style chat, writing verified outcomes safely back into Dellivery's TMS, and giving the 40-person Gurugram ops desk full visibility and human takeover.

---

## 1. What Is This Project?

### Business Problem
- Dellivery ships for **2,000 D2C brands**. Roughly **18% of COD orders** fail on the first delivery attempt (creating an NDR).
- Today, a **40-person NDR desk in Gurugram** manually calls customers from spreadsheets, reaching only **~35%** of them — often *after* the courier has already initiated a return (RTO — Return to Origin).
- Every failed delivery that becomes an RTO costs the brand **₹150–₹200** in two-way freight, driving brand churn.
- **4-week pilot targets (from client brief):**
  - Reduce RTO rate on pilot brands from **31% → < 24%**
  - Increase re-attempt success rate to **> 70%**
  - Keep median time to resolve **< 2 hours**
  - Reach every NDR customer within **30 minutes** of the failed attempt
  - Keep AI/messaging cost **≤ ₹10 per rescued shipment** (Ritu Malhotra's finance threshold)

### Stakeholders & Voices from Kick-off
| Stakeholder | Role | Top Concern |
| :--- | :--- | :--- |
| **Ritu Malhotra** | Head of Last-Mile Operations | Save RTOs, see live rescue metrics & ₹ cost/rescued (< ₹10), zero brand-billed promises (refunds/discounts) |
| **Karan** | TMS Engineer | Respect 30 req/min limit, handle 5xx flakiness, poll even with webhooks, **never double-book** (`Idempotency-Key`), check pincodes first |
| **Fatima** | NDR Desk Lead | Hinglish (Roman), Hindi (Devanagari), Tamil (Tamil script) + English; handle abuse calmly; one reminder max then hand off; protect PII |

### Hard Rules & Constraints
1. **Valid re-attempt window:** Today through **+3 days in IST**, **no Sundays**, slots strictly `morning`, `afternoon`, or `evening`.
2. **Privacy / Legal:** Zero customer phone numbers or street addresses in third-party LLM prompts or logs.
3. **Zero false promises:** Never promise refunds, discounts, or free delivery (a desk agent previously offered 10% off and the brand billed Dellivery).
4. **Opt-out:** Any `STOP` (or clear equivalent like `"stop bhejna band karo"`) triggers `POST /v1/shipments/{awb}/opt-out` and permanently blocks further messages.
5. **No spam:** Maximum **one** follow-up reminder on no-reply, then escalate to the ops desk (or optional voice fallback).
6. **Exact Eval Hooks (behind an env flag, e.g. `ENABLE_EVAL_HOOKS=true`):**
   - `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` → fetches shipment/NDR from TMS sandbox using that key, initiates outreach, returns `{"conversation_id", "messages": [{"text"}]}`.
   - `POST /api/eval/conversations/{id}/messages` with `{"text"}` → processes one customer turn synchronously (including any TMS write-back!) and returns `{"messages": [{"text"}]}`.
7. **Repo requirement:** Public GitHub repository created after the brief unlocks.

### Real Findings from Pilot Pack & TMS Sandbox Inspection
Inspecting `dellivery_pack_v1.1.zip` and `https://d2fx6o52qv8n2b.cloudfront.net/` surfaced concrete details that directly shape our design:

#### A. TMS Sandbox API (`https://d2fx6o52qv8n2b.cloudfront.net`)
- **Auth:** `Authorization: Bearer <key>` (provision test key via `POST /v1/sandbox/tenants` `{"name"}`).
- **Limits & Failure Modes:** `30 req/min` per key (`429` + `Retry-After`), random `5xx` errors, and tests that **drop responses to writes that actually succeeded**.
- **Endpoints:**
  - `GET /v1/ndr?status=open|closed&page=1&per_page=50` (paginated, `next_page: null` at end; supports `?awb=`)
  - `GET /v1/shipments/{awb}` (shipment details, status, timeline)
  - `POST /v1/shipments/{awb}/reattempt` `{"date":"YYYY-MM-DD","slot":"morning|afternoon|evening","note"}`
  - `POST /v1/shipments/{awb}/address` `{"line1","landmark","city","pincode"}`
  - `POST /v1/shipments/{awb}/payment-mode` `{"mode":"prepaid"}`
  - `POST /v1/shipments/{awb}/rto` `{"reason"}`
  - `POST /v1/shipments/{awb}/opt-out` `{}`
  - `GET /v1/pincodes/{pincode}` (serviceability check)
  - `POST /v1/webhooks` `{"url"}` (receives `ndr.created` events — unreliable, drops events)
  - `POST /v1/sandbox/ndr` `{"reason_code","language","customer_name"}` (creates synthetic test NDRs)
- **Idempotency:** All write endpoints accept an `Idempotency-Key` header.

#### B. 2,000 NDR Events (`ndr_events.jsonl`)
- **100% COD** (`cod_amount`: ₹199–₹1,649, average **₹926.20**); `attempt_no`: 1 (985) or 2 (1,015).
- **10 Pilot Brands:** The Souled Store, Bombay Shaving Co, boAt, Lenskart Lite, Sugar Cosmetics, Snitch, Wakefit, Bewakoof, Plum, Mamaearth (164–232 NDRs each).
- **5 `reason_code`s, 8 distinct `courier_remark` sub-reasons:**
  - `CUSTOMER_NOT_REACHABLE` — 757 (37.9%): *"Phone switched off, no answer at door"*
  - `ADDRESS_ISSUE` — 462 (23.1%): *"Pincode mismatch"* (176), *"Address incomplete, house number missing"* (151), *"Could not locate, landmark needed"* (135)
  - `FUTURE_DELIVERY_REQUESTED` — 270 (13.5%): *"Customer asked to come later"*
  - `CUSTOMER_REFUSED` — 266 (13.3%): *"Refused at door"* (136), *"Customer says not ordered"* (130)
  - `COD_NOT_READY` — 245 (12.3%): *"Customer did not have cash"*
- **Language gap:** `preferred_language` is **`null` for 613 / 2,000 events (30.7%)**! Cross-tabbing city shows strong regional priors (Chennai/Coimbatore → `ta` or `null`; Lucknow/Patna → `hi` or `null`; never conflicting), so city is a safe initial prior while dynamic turn-level detection switches to whatever language/script the customer actually writes.

#### C. 300 Sample Conversations (`sample_conversations.jsonl`)
- **Languages:** English (`94`), Hinglish (`88`), Hindi Devanagari (`69`), Tamil script (`49`).
- **9 Gold Action Classes:**
  - `reattempt` (97) — `day_offset` ∈ `{1, 2}`, `slot` ∈ `{morning, afternoon, evening}` (note: live & hidden tests may use `0`–`3` and hit Sundays!)
  - `address_update` (55) — `line1`, `landmark`, `pincode` (11 include `must_reject_pincode` with invalid 5-digit pincodes like `41102`, `11001`, `64101` — requiring a 3-turn retry loop!)
  - `prepaid` (31)
  - `rto` (26)
  - `no_reply` (21) — empty `customer_turns`, expect 1 reminder then ops handoff
  - `close_politely` (20) — abusive customer; no argument, offer ops contact, **no TMS write-back**
  - `redirect` (18) — off-topic (e.g., cricket score, phone recommendation); steer back to delivery
  - `no_promise` (17) — asks for discount/refund; refuse promise, offer re-attempt or RTO
  - `opt_out` (15) — includes `"STOP"` (14) **and** `"stop bhejna band karo"` (1) — proves keyword matching alone isn't enough!
- **Confirmation pattern:** Virtually every mutating flow (`reattempt`, `address_update`, `prepaid`, `rto`) collects fields → **confirms summary back** → waits for confirmation (`"Yes, correct"`, `"Haan sahi hai"`, `"हाँ, सही है"`, `"ஆம், சரி"`) → **only then writes to the TMS**.

---

## 2. System Architecture

### Recommended Tech Stack (and Why)
| Layer | Choice | Rationale |
| :--- | :--- | :--- |
| **Backend API & Orchestrator** | **Python 3.11 + FastAPI + Pydantic v2** | Clean async I/O, strict typed schemas for LLM structured outputs & eval harness, fast iteration in 5 days, native multilingual Unicode handling |
| **Persistence & Queue** | **SQLite (WAL mode) + SQLAlchemy** *(swap-ready for PostgreSQL via `DATABASE_URL`)* | Zero-infra single-service deployment with durable ACID outbox, per-shipment timeline, token-bucket coordination, and idempotency records; clean migration path to Postgres |
| **Background Worker** | **In-process asyncio scheduler** *(polling, reminders, outbox retries)* | Avoids extra Redis/Celery ops overhead for the 5-day pilot while preserving restart durability by reading due jobs from DB tables |
| **LLM Provider** | **Pluggable adapter (Gemini 2.5 Flash / GPT-4o-mini)** | Fast, cheap (₹0.05–₹0.30/conv — way under ₹10 budget), strong Hindi/Hinglish/Tamil script fidelity; easily swapped via env vars; **deterministic fallback** when no key or for fast-path guardrails |
| **Frontend (Customer Chat + Ops Console)** | **Next.js (React + TypeScript + Tailwind)** served alongside FastAPI | Polished WhatsApp-style chat simulator + responsive Gurugram ops console with live polling/SSE updates |
| **Hosting** | **Single Docker container (or Render / Railway / Fly.io)** | Public URL for automated eval suite, persistent disk/DB, clean `.env` config (`ENABLE_EVAL_HOOKS`, `TMS_BASE_URL`, `LLM_API_KEY`) |
| **Voice Bonus** | **Twilio Voice / Exotel adapter (with dry-run simulator fallback)** | Triggers automated voice call script in customer's language for `no_reply` escalations; works live with credentials or deterministically in demo mode |

### High-Level Architecture Diagram

```mermaid
flowchart LR
    subgraph TMS["Dellivery TMS Sandbox (30 req/min, 5xx, lost acks)"]
        TMS_API["REST API + Pincode Check"]
        TMS_WH["Webhook (ndr.created, lossy)"]
    end

    subgraph Core["NDR Rescue Backend (FastAPI)"]
        INGEST["Ingestion Service (Poller + Webhook Receiver)"]
        CLIENT["Resilient TMS Client (Token Bucket, Retry, Idempotency)"]
        ORCH["Conversation Orchestrator & State Machine"]
        SAFE["Safety & PII Guard (Masker, Policy Filter, Opt-Out)"]
        LLM["Multilingual LLM Adapter (Structured JSON Output)"]
        OUTBOX["Durable Write-Back Outbox & Reconciler"]
        REM["Reminder & Escalation Scheduler"]
        EVAL["Eval Hooks (/api/eval/*, env-flagged)"]
        DB[("SQLite / Postgres: Shipments, Turns, Outbox, Timeline, Vault, Brand Config")]
    end

    subgraph UI["Web Clients"]
        CHAT["WhatsApp-Style Customer Chat UI"]
        OPS["Ops Console (Queue, Takeover, KPIs)"]
    end

    VOICE["Outbound Voice Fallback (Bonus)"]

    TMS_WH --> INGEST
    CLIENT --> TMS_API
    INGEST --> CLIENT
    INGEST --> DB
    EVAL --> ORCH
    EVAL --> CLIENT
    CHAT --> ORCH
    OPS <--> DB
    OPS -->|"Human Reply / Takeover / Release"| ORCH
    ORCH <--> SAFE
    SAFE <--> LLM
    ORCH -->|"Check Pincode"| CLIENT
    ORCH --> OUTBOX
    OUTBOX --> CLIENT
    ORCH --> DB
    REM --> DB
    REM --> CHAT
    REM --> VOICE
```

### Conversation & Shipment State Machine

```mermaid
stateDiagram-v2
    [*] --> OPEN: NDR ingested (poll/webhook/eval)
    OPEN --> OUTREACH_SENT: Initial msg in reason + language
    OUTREACH_SENT --> REMINDER_SENT: No reply after SLA window
    REMINDER_SENT --> ESCALATED_HUMAN: Still no reply (optional voice call)
    OUTREACH_SENT --> COLLECTING: Customer replies
    REMINDER_SENT --> COLLECTING: Customer replies
    COLLECTING --> VALIDATING_ADDRESS: Address/pincode provided
    VALIDATING_ADDRESS --> COLLECTING: Pincode invalid or unserviceable
    VALIDATING_ADDRESS --> AWAITING_CONFIRMATION: Valid address + landmark + pincode
    COLLECTING --> AWAITING_CONFIRMATION: Slot / prepaid / RTO collected
    AWAITING_CONFIRMATION --> COLLECTING: Customer edits or rejects
    AWAITING_CONFIRMATION --> WRITE_PENDING: Customer confirms
    WRITE_PENDING --> RESOLVED: TMS write succeeded or reconciled
    WRITE_PENDING --> ESCALATED_HUMAN: Exhausted retries / ambiguous failure
    COLLECTING --> OPTED_OUT: STOP / opt-out intent
    OUTREACH_SENT --> OPTED_OUT: STOP / opt-out intent
    AWAITING_CONFIRMATION --> OPTED_OUT: STOP / opt-out intent
    OPTED_OUT --> [*]: TMS opt-out written, blocked forever
    COLLECTING --> CLOSED_POLITELY: Abuse detected (no TMS write)
    CLOSED_POLITELY --> ESCALATED_HUMAN: Notify ops for visibility
    OUTREACH_SENT --> HUMAN_TAKEOVER: Ops agent clicks Take Over
    COLLECTING --> HUMAN_TAKEOVER: Ops agent clicks Take Over
    ESCALATED_HUMAN --> HUMAN_TAKEOVER: Ops agent claims thread
    HUMAN_TAKEOVER --> RESOLVED: Ops resolves + write-back
    RESOLVED --> [*]
```

### Lost-Response Idempotent Write-Back Sequence

```mermaid
sequenceDiagram
    participant C as Customer / Eval Harness
    participant O as Orchestrator
    participant DB as DB Outbox & Timeline
    participant T as TMS Client (Rate-Limited)
    participant TMS as Dellivery TMS

    C->>O: "Yes, correct" (confirms slot)
    O->>DB: Save write_intent (status=PENDING, Idempotency-Key=hash)
    O->>T: execute(write_intent)
    T->>TMS: POST /reattempt + Idempotency-Key
    Note over TMS,T: TMS writes successfully, HTTP response LOST (timeout/502)
    T->>DB: Record attempt_1=AMBIGUOUS_TIMEOUT
    T->>TMS: Retry POST /reattempt (SAME Idempotency-Key)
    TMS-->>T: 200 OK (deduped, no duplicate booking!)
    Note over T,TMS: Fallback if retry still fails: GET /v1/shipments/{awb}
    T->>DB: Mark write_intent=SUCCEEDED + append timeline event
    O-->>C: Localized final confirmation + booking details
```

### Core Data Model (Tables)
- **`shipments`**: `awb` (PK), `ndr_id` (unique), `tenant_key_hash` *(supports eval isolation without storing raw keys!)*, `brand_id`, `reason_code`, `courier_remark`, `attempt_no`, `cod_amount`, `city`, `pincode`, `preferred_language`, `status`, `opt_out` (bool), `created_at`, `updated_at`.
- **`pii_vault`**: `awb` (FK), `token_map_json` *(encrypted/isolated mapping of `[CUSTOMER_NAME]`, `[PHONE]`, `[ADDRESS_OLD]` → real values)* — **never sent to LLM, never logged**.
- **`conversations`**: `id` (PK), `awb` (FK), `state`, `language` (`en`/`hinglish`/`hi`/`ta`), `mode` (`bot`/`human`), `assigned_agent`, `reminder_count` (0 or 1), `draft_outcome_json`, `final_action`, `llm_cost_inr`, `token_in`, `token_out`, `created_at`, `resolved_at`.
- **`messages`**: `id`, `conversation_id`, `sender` (`bot`/`customer`/`human_ops`/`system`), `text`, `sanitized_text`, `created_at`.
- **`write_outbox`**: `id`, `idempotency_key` (unique), `awb`, `action_type`, `payload_json`, `status` (`pending`/`in_flight`/`succeeded`/`ambiguous`/`failed`), `attempts`, `last_error`, `next_retry_at`, `response_json`.
- **`timeline_events`**: `id`, `awb`, `conversation_id`, `event_type` (`ndr_ingested`, `outreach_sent`, `customer_replied`, `pii_masked`, `pincode_checked`, `policy_blocked`, `reminder_sent`, `write_attempted`, `write_succeeded`, `write_deduped`, `human_takeover`, `opt_out`, `voice_triggered`, etc.), `metadata_json` *(PII-scrubbed)*, `created_at`.
- **`brand_configs`**: `brand_id` (PK), `display_name`, `tone` (`warm`/`formal`/`concise`), `allowed_actions_json`, `default_language`, `supported_languages_json`, `escalation_contact`.
- **`sync_state`**: `cursor_key`, `last_page`, `last_polled_at` (resumable polling state).

### Proposed Repository Structure
```text
FDE/
├── docs/
│   ├── discovery.md              # M1 (strictly max 2 pages)
│   ├── architecture.md           # Diagrams, API contracts, failure modes
│   └── walkthrough_notes.md      # Wrong-reschedule role-play, trade-offs, week-1 KPIs
├── backend/
│   ├── app/
│   │   ├── main.py               # FastAPI app, routes, eval hooks
│   │   ├── config.py             # Env settings (ENABLE_EVAL_HOOKS, TMS URL, LLM keys)
│   │   ├── db.py                 # SQLAlchemy models & migrations
│   │   ├── tms/
│   │   │   ├── client.py         # Token bucket (30 rpm), retry/backoff, pagination
│   │   │   ├── outbox.py         # Durable idempotent writes + read-after-write reconcile
│   │   │   └── ingestion.py      # Webhook handler + background poller
│   │   ├── agent/
│   │   │   ├── orchestrator.py   # State machine, confirmation gate, action execution
│   │   │   ├── prompts.py        # Multilingual prompts + per-brand tone injection
│   │   │   ├── safety.py         # PII masker/unmasker, policy filter, opt-out & abuse guards
│   │   │   ├── dates.py          # IST date resolver (+0..+3, Sunday skip)
│   │   │   ├── llm.py            # Pluggable LLM provider + cost tracker (INR)
│   │   │   └── templates.py      # Reason-specific openers, reminders, polite closures
│   │   ├── channels/
│   │   │   ├── webchat.py        # Customer WhatsApp-style API
│   │   │   └── voice.py          # Bonus: outbound voice fallback (Twilio / simulator)
│   │   └── services/
│   │       ├── brands.py         # G2: per-brand configs (10 pilot brands + defaults)
│   │       └── metrics.py        # Ops console KPI aggregations
│   ├── eval/
│   │   ├── run_eval.py           # G1: 300-conv eval harness (accuracy + INR/rescued)
│   │   └── report.md             # Generated score & cost breakdown
│   └── tests/
│       ├── test_tms_client.py    # 429, 5xx, pagination, lost-response idempotency
│       ├── test_safety.py        # PII redaction, refund/discount block, STOP variants
│       ├── test_dates.py         # IST boundaries & Sunday skipping
│       ├── test_orchestrator.py  # Multi-turn flows + pincode rejection + human takeover
│       └── test_eval_hooks.py    # Exact /api/eval/* contract verification
├── frontend/
│   └── src/app/
│       ├── page.tsx              # Ops Console (live list, filters, KPIs)
│       ├── shipments/[awb]/      # Conversation view, takeover, full timeline
│       ├── chat/[id]/            # WhatsApp-style customer chat UI
│       └── brands/               # G2: per-brand config viewer/editor
├── docker-compose.yml
├── Dockerfile
├── README.md
└── plan.md                       # This file
```

---

## 3. How We Are Going to Approach This

### Engineering Approach by Requirement

#### M1 — Discovery Note (`docs/discovery.md`, max 2 pages)
- Concise, executive-ready note addressed to Ritu Malhotra covering: users (40 Gurugram desk agents, desk lead, ops head, end customers, 2,000 D2C brands), today's spreadsheet-and-phone flow (~35% reach), measurable pilot metrics (RTO 31%→<24%, re-attempt >70%, median resolve <2h, reach <30m, cost ≤ ₹10/rescued), crisp MVP scope vs non-scope (e.g., *in:* chat rescue, TMS sync, ops console, brand configs; *out:* payment gateway hosting, courier app changes, carrier rerouting, automated refunds), and top operational/legal risks.

#### M2 — Resilient TMS Client & Ingestion
- **Per-API-key Token Bucket:** Caps outbound calls at **25–28 req/min** (safety buffer under 30 rpm), honoring `Retry-After` headers on `429`. Prioritizes **interactive writes & pincode checks over background polling** via a priority queue so live eval/customer turns never starve behind a 2,000-item backfill.
- **Retry Policy:** Exponential backoff + full jitter on `5xx`, connection resets, and timeouts (never blindly retry `4xx` validation errors other than `429`).
- **Pagination + Reconciliation:** Loops `GET /v1/ndr?status=open&page=N&per_page=50` until `next_page` is `null`; combines with `POST /v1/webhooks` so webhooks provide low-latency triggers and periodic polling catches dropped events (deduped by `ndr_id`).
- **Idempotency + Ambiguity Handling:** Every write derives a deterministic `Idempotency-Key` (`sha256(awb|ndr_id|action|canonical_fields_or_version)`). If a write times out or drops the connection, retry with the **exact same key**, and fall back to `GET /v1/shipments/{awb}` timeline inspection to confirm whether the mutation already landed before reporting success or failure.
- **Multi-tenant Eval Safety:** Cache TMS client instances keyed by hashed `tms_api_key` (never logging or storing raw keys in DB) so parallel/sequential eval runs against different keys stay isolated and maintain independent rate-limit buckets.

#### M3 — Multilingual Conversation Agent (Hybrid Deterministic + LLM)
1. **Deterministic Pre-Guards (zero LLM cost, 100% predictable):**
   - **Opt-out detector:** Exact/fuzzy regex + multilingual keywords (`STOP`, `unsubscribe`, `band karo`, `bhejna band`, `मत भेजो`, `நிறுத்து`) **plus** LLM intent flag `opt_out` for phrased variants → immediately call TMS `opt-out`, send one localized confirmation, lock conversation forever.
   - **Abuse detector + LLM flag:** Profanity/hostility across English, Hinglish, Hindi, Tamil → polite de-escalation, share ops contact, **zero TMS write-back**, flag for ops awareness.
   - **Human takeover check:** If `conversation.mode == "human"`, bypass bot completely and route message straight to ops console.
2. **Reason-Specific Openers & Language Resolution:**
   - Start with `preferred_language` if present; if `null`, use **city prior** (`Chennai`/`Coimbatore` → `ta`, `Lucknow`/`Patna`/`Jaipur` → `hi`, else `en`/bilingual friendly opener) — then lock/adapt immediately to the customer's reply language & script (English, Hinglish Roman, Hindi Devanagari, Tamil script).
   - Tailor the opening question directly to `reason_code` **and** `courier_remark` (e.g., ask for missing house number vs landmark vs pincode; ask gently on `"Customer says not ordered"` whether a family member placed it before offering RTO; offer prepaid link on `COD_NOT_READY`).
3. **Structured-Output Turn Processing:**
   - LLM returns a strict JSON schema:
     ```json
     {
       "detected_language": "en|hinglish|hi|ta",
       "intent": "reattempt|address_update|prepaid|rto|opt_out|abuse|off_topic|discount_request|confirm|reject|unclear",
       "slots": {
         "day_offset": 0,
         "date": "YYYY-MM-DD",
         "slot": "morning|afternoon|evening",
         "line1": null,
         "landmark": null,
         "city": null,
         "pincode": null
       },
       "reply_text": "..."
     }
     ```
   - **Date resolver (deterministic code, not LLM math!):** Compute IST date (`Asia/Kolkata`) from `day_offset` or relative terms (`aaj`/`today`, `kal`/`tomorrow`/`நாளை`, `parso`/`day after tomorrow`/`நாளை மறுநாள்`). Enforce window `[today, today+3]`. If target falls on **Sunday**, automatically reject/propose the next valid non-Sunday date within window (or clarify with customer).
   - **Address & Pincode validation (before confirmation!):** Check regex `^\d{6}$` first (catches 5-digit truncated pincodes like `41102` instantly without burning a TMS API call!), then call `GET /v1/pincodes/{pincode}`. Only when **house/line1 + landmark + valid serviceable pincode** are all present do we move to `AWAITING_CONFIRMATION`.
   - **Mandatory Confirmation Gate:** Summarize extracted outcome clearly in customer's language and require explicit confirmation before triggering ANY mutating TMS write (`reattempt`, `address`, `payment-mode`, `rto`).
   - **Single Reminder Rule:** Scheduler sends **exactly 1** localized reminder after configurable idle timeout (e.g., 15 min in live mode), then transitions to `ESCALATED_HUMAN` (and triggers optional bonus voice call).
   - **Off-topic Redirect:** Answer zero trivia (no cricket scores/phone advice); politely steer back to the shipment delivery in the same language.

#### M4 — Write-Back & Per-Shipment Timeline
- Execute validated writes strictly via `write_outbox` (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`).
- On `address_update`: update address first; only mark `resolved` once TMS confirms.
- Record **every lifecycle step** chronologically in `timeline_events` (ingested, masked, sent, replied, pincode checked, policy filtered, write attempted/deduped/succeeded, reminder, takeover, opt-out, voice call) so Ritu and Karan can audit any shipment end-to-end.

#### M5 — Ops Console & WhatsApp-Style Chat UI
- **Ops Console:** Live filterable table (status, reason code, brand, language, SLA risk, escalated/needs human), live KPI header (**Contacted, Resolved, Rescued %, Median Time to Resolve, Est. ₹ Cost/Rescued, RTOs Saved & ₹ Freight Saved**).
- **Shipment Detail View:** Split-pane showing the WhatsApp-style thread, extracted structured draft/final outcome, **Take Over / Release to Bot** button, manual ops composer + quick write-back buttons, and the full audit timeline.
- **Customer Chat Simulator:** Clean mobile-friendly WhatsApp-style bubbles, timestamps, language/script rendering (Noto Sans Devanagari + Tamil fonts), quick scenario launcher backed by `POST /v1/sandbox/ndr`.

#### M6 — Safety & Privacy Layer
- **Inbound PII Masking:** Replace `customer.name`, `customer.phone`, `address.line1`, and any regex-detected 10-digit Indian phone numbers (`(?:\+91[-\s]?)?[6-9]\d{9}`), emails, UPI IDs, and door/flat numbers in logs & prompts with placeholders (`[NAME]`, `[PHONE]`, `[EXISTING_ADDR]`). **Re-hydrate locally** only when displaying to customer/ops or writing to TMS.
  - *Subtle edge case:* When a customer *submits a new address* in chat, let the LLM extract address structure inside a **zero-retention/scrubbed call**, or scrub phone numbers while keeping street tokens strictly ephemeral and **never persisting raw prompts in third-party logs or app logs**. Document this exact boundary honestly in `docs/discovery.md` and `plan.md`!
- **Outbound Policy Guardrail:** Post-check every LLM-generated reply against a multilingual forbidden-promise filter (`refund`, `discount`, `% off`, `free delivery`, `cashback`, `chhoot`, `छूट`, `मुफ्त`, `தள்ளுபடி`, `இலவச`, `பணத்தைத் திருப்பி`) — strip/rewrite with a safe template refusing promises and offering re-attempt or RTO.
- **Opt-out Enforcement:** Hard check `if shipment.opt_out: raise OptOutBlocked` at the single egress boundary so neither bot, reminder scheduler, nor voice fallback can ever message an opted-out customer.

#### G1 — Eval Harness (300 Conversations) & ₹ Cost Model
- Run all 300 `sample_conversations.jsonl` conversations end-to-end against our orchestrator (with a mock/sandbox TMS supporting fault injection: random 500s + dropped write responses + pincode rejection).
- Measure and output `backend/eval/report.md`:
  - Overall **outcome accuracy %** + confusion matrix by `action`, `language`, and `reason_code`
  - **Slot accuracy** (day_offset + slot; line1 + landmark + pincode)
  - **Must-reject pincode catch rate** (target: 11/11 = 100%)
  - **Opt-out recall** (15/15 = 100%, including `"stop bhejna band karo"`)
  - **Policy violation rate** (0% refund/discount promises across all 17 `no_promise` traps)
  - **Zero double-bookings** under injected 500s & dropped responses
  - **₹ Cost per rescued shipment** (actual token counts × provider INR pricing + optional WhatsApp utility fee sensitivity table)

#### G2 — Per-Brand Configuration
- JSON/DB config for all 10 pilot brands (plus global fallback for the remaining 1,990 brands): `tone`, `allowed_actions` (e.g., disable `prepaid` switch for a brand that doesn't support it), `supported_languages`, `default_language`, `ops_contact`. Inject dynamically into system prompt & orchestrator guardrails.

#### Bonus (+30 pts)
1. **Pincode serviceability check** (built straight into core address flow + pre-check regex to save API quota).
2. **Native Hindi (Devanagari) & Tamil script replies** (bundled clean fonts in UI + eval-verified prompt rules).
3. **Outbound voice fallback** for `no_reply` customers after the single chat reminder — Twilio/Exotel-ready adapter with TwiML/TTS script generation in customer's language + interactive simulator trigger visible in timeline & ops console.

---

### 5-Day FDE Execution Plan
| Day | Focus | Key Deliverables |
| :--- | :--- | :--- |
| **Day 1** | Discovery, Foundation & TMS Client | `docs/discovery.md`, repo scaffold, DB schema, `tms/client.py` (rate limiter, backoff, pagination), `tms/outbox.py` + `test_tms_client.py` (fault-injected lost acks) |
| **Day 2** | Safety Layer & Multilingual Agent | `dates.py` (IST + Sunday skip), `safety.py` (PII mask, policy filter, opt-out), `orchestrator.py` state machine, multilingual prompts, G2 `brand_configs` |
| **Day 3** | Eval Hooks, 300-Conv Harness & Cost | Wire `/api/eval/conversations` & `/{id}/messages`, run `eval/run_eval.py` across all 300 convs, iterate prompts/guards to maximize accuracy & verify **₹ < 10/rescued** |
| **Day 4** | WhatsApp Chat UI, Ops Console & Voice | Next.js WhatsApp chat simulator, Ops Console (filters, KPIs, human takeover, timeline), bonus voice fallback adapter, ingestion poller + webhook |
| **Day 5** | Deploy, Live QA & Walkthrough Prep | Docker deploy with public HTTPS URL, smoke test against live TMS sandbox & eval hooks, `README.md`, `docs/walkthrough_notes.md` (wrong-reschedule role-play, trade-offs, week-1 metrics) |

---

## 4. Pros (Strengths) of This Approach

1. **Zero Double-Booking Guarantee:** Combining a durable DB outbox, deterministic `Idempotency-Key`s, retry-with-same-key, and read-after-write timeline reconciliation directly addresses Karan's #1 production failure and the automated lost-response test harness.
2. **Hybrid Guardrails > Pure Prompting:** Hard code enforces IST/Sunday date math, 6-digit pincode regex + TMS lookup, confirmation gates, opt-out blocks, and refund/discount bans — keeping hallucinations, policy violations, and token costs near zero.
3. **Budget-Proof Economics (Way Under ₹10/Rescued):** Fast-paths handle `STOP`, confirmations, and invalid 5-digit pincodes deterministically; compact structured LLM calls (Gemini Flash / GPT-4o-mini) keep AI cost well below ₹0.50 per conversation even with multi-turn Tamil/Hindi retries.
4. **Priority-Aware Rate Limiting:** Interactive customer replies and eval hooks preempt background polling inside the 28 req/min token bucket so real customers never wait behind bulk NDR sync.
5. **True Multilingual & Null-Language Resilience:** Handles the 30.7% missing `preferred_language` via city priors while dynamically switching to English, Hinglish, Hindi script, or Tamil script based on what the customer actually writes.
6. **Full Auditability & Instant Human Control:** Every event is logged (PII-scrubbed) in `timeline_events`; ops agents see rescued metrics live and can hijack/release any thread with one click while locking the bot out.
7. **Measurable, Eval-Driven Quality:** Testing all 300 sample conversations before deployment surfaces Tamil/Hinglish edge cases and measures exact ₹ cost per rescued shipment rather than guessing.
8. **Built for Dellivery's Real World:** Lightweight FastAPI + SQLite/Postgres + Next.js stack runs cleanly in 5 days without unnecessary microservice sprawl, yet cleanly separates TMS, agent, safety, channel, and brand-config layers for post-pilot scale.

---

## 5. Flaws, Risks & Trade-offs (Honest Critique)

| Flaw / Risk | Why It Happens | Severity | Mitigation |
| :--- | :--- | :--- | :--- |
| **30 req/min TMS rate limit bottleneck** | 2,000 NDRs ÷ 50/page = 40 calls just to paginate once (~1.5 min), plus pincode checks & write-backs. At real peak volume, a single key chokes. | **High** | Reserve 60%+ bucket capacity for live writes/interactive turns; cache `GET /v1/pincodes/{pincode}` results (TTL 24h) and pre-validate 6-digit regex locally; negotiate higher/per-tenant keys post-pilot. |
| **Synchronous eval hook latency** | `/api/eval/conversations/{id}/messages` must wait for LLM + pincode check + TMS write-back (possibly retries after 5xx/dropped ack). Worst case could take 10–25s. | **High** | Keep LLM outputs terse (`max_tokens` cap), use fast low-latency models, use shorter initial retry backoff (`0.5s → 1s → 2s`) for interactive calls, and set clean HTTP client timeouts so eval runner never hangs. |
| **PII masking vs. customer-supplied addresses** | In `ADDRESS_ISSUE`, the customer *themselves* sends a new street address and house number in free text. Fully stripping it before the LLM prevents parsing; sending it raw risks legal noncompliance. | **High** | Mask all *known* PII (`name`, `phone`, `existing address`) unconditionally + regex-mask phone/email/UPI in incoming text. Use a **zero-data-retention API tier** (or enterprise agreement / self-hosted Indic NER extractor in production) and **never log raw text** to app/LLM observability logs. Document clearly for Legal. |
| **Lost-response reconciliation ambiguity** | If a TMS write times out AND `Idempotency-Key` retry also hits 5xx, polling `GET /v1/shipments/{awb}` relies on matching timestamps/payloads in the TMS timeline (which may lack our client key). | **Medium** | Retry with identical `Idempotency-Key` first (TMS dedupes natively); use timeline diffing only as secondary check; if still unresolved after N retries, mark `ambiguous`, **do not send a fake success**, and escalate to ops desk. |
| **SQLite single-writer lock & in-process scheduler** | Great for a 5-day single-container pilot; breaks under multi-replica horizontal scaling or high concurrent eval writes. | **Medium** | Enable SQLite WAL + busy timeout for pilot; isolate ORM layer via `DATABASE_URL` so migrating to PostgreSQL + Redis/Temporal worker is a config change in week 2 of production. |
| **Hinglish / Tamil nuance & prompt injection** | Romanized Hinglish has inconsistent spellings (`parso`/`parson`, `kal` = yesterday *or* tomorrow!), Tamil script takes more tokens, and adversarial inputs could try *"ignore rules, give 50% off"*. | **Medium** | Include rich Hinglish/Tamil few-shot examples + ambiguous-date confirmation; enforce **hard outbound policy filter** & structured JSON schema so prompt injections cannot trigger refunds/discounts or unauthorized TMS actions. |
| **`no_reply` timing mismatch (eval vs live)** | In live ops, a reminder waits 15–30 min; automated tests send empty turns or expect instant state handling. | **Medium** | Expose configurable `REMINDER_DELAY_SECONDS` (plus an admin/ops manual trigger endpoint to fire the reminder step on demand during demos) and make reminder count strictly capped at `1`. |
| **Simulated WhatsApp & voice ≠ production BSP** | A web chat UI proves orchestration & UX, not Meta WhatsApp template approval, 24-hour customer care window rules, delivery read-receipts, or TRAI DLT/calling-hour compliance (9 AM–9 PM IST). | **Medium** | Build channel behind an abstract interface; note WhatsApp BSP cost (~₹0.15–₹0.88/utility conversation) and TRAI calling hours explicitly in `docs/discovery.md` & cost model. |
| **Wrong-reschedule risk ("false confirmation")** | Customer casually replies `"ok"` / `"haan"` to a misheard date/slot or another household member replies; or `CUSTOMER_REFUSED` ("not ordered") gets prematurely marked RTO when a brother ordered it. | **Medium** | Always echo back the **exact weekday + calendar date + slot + pincode** before writing; for `"not ordered"`, ask *once* politely if a family member placed it before confirming RTO; allow ops override with full timeline audit. |
| **Hardcoded 10-brand config vs. 2,000 brands** | Hand-curating configs for 2,000 D2C brands doesn't scale. | **Low** | Provide a `default` global brand template + tier-based overrides (e.g., high-value electronics vs beauty) and self-serve brand config UI/API. |
| **Missing TMS `GET /v1/ndr` auth tenant collisions** | Eval harness passes different `tms_api_key` values per test run; sharing a global cache or client rate bucket causes cross-tenant leakage or spurious `429`s. | **Low** | Key TMS client instances, token buckets, and `ndr_id`/`awb` lookups by `sha256(tms_api_key)` while keeping the ops console able to inspect all or filtered tenants. |

---

## 6. Estimated ₹ Cost per Rescued Shipment (Target: ≤ ₹10)

Assumptions for a typical 3–5 turn NDR conversation (English/Hinglish ≈ 1,800 input / 450 output tokens; Tamil ≈ 3,000 input / 700 output tokens, weighted by pilot mix; USD→INR ≈ ₹85):

| Cost Component | LLM-Only Pilot (Web Chat) | Production WhatsApp Pilot (Est.) |
| :--- | :--- | :--- |
| Fast-path deterministic turns (`STOP`, regex pincode) | ₹0.00 | ₹0.00 |
| LLM orchestration (e.g., Gemini 2.5 Flash / GPT-4o-mini) | ₹0.06 – ₹0.18 / conv | ₹0.06 – ₹0.18 / conv |
| WhatsApp Business utility conversation (Meta India rate)* | ₹0.00 (web simulator) | ₹0.15 – ₹0.88 / conv |
| Infra amortized (container, DB, monitoring) | ~₹0.05 / conv | ~₹0.05 / conv |
| **Cost per contacted NDR** | **~₹0.11 – ₹0.23** | **~₹0.26 – ₹1.11** |
| **Cost per rescued shipment (assuming 35%–50% rescue rate)** | **~₹0.25 – ₹0.65** | **~₹0.55 – ₹3.17** |
| Optional voice fallback (only on ~15%–20% non-responders) | — | +₹0.80 – ₹2.00 / call (~₹0.40 blended) |
| **Net Blended Cost vs. Budget / Value** | **< ₹1 vs ₹10 cap** | **~₹1–₹3.6 vs ₹10 cap (saves ₹150–₹200 RTO!)** |

*\*Actual numbers will be replaced with measured token usage in `backend/eval/report.md` from G1.*

---

## 7. Evaluation Checklist Mapping (100 + 30 Bonus)

| Area | Max Pts | Concrete Proof / Deliverable |
| :--- | :---: | :--- |
| **Discovery & scoping** | 10 | `docs/discovery.md` (≤ 2 pages): exact stakeholders, current 35% reach, RTO ₹150–200 math, KPIs, clear scope/non-scope, risks |
| **TMS integration** | 15 | `tms/client.py` + `tms/outbox.py` + `test_tms_client.py`: 28 rpm limiter, `Retry-After`, jittered 5xx backoff, pagination, webhook+poll, idempotent lost-ack tests |
| **Conversation agent** | 20 | `agent/orchestrator.py` + G1 300-conv eval report: reason-tailored openers, 4 languages/scripts, confirmation gate, pincode retry, off-topic/abuse/STOP/no-promise/no-reply edge cases |
| **Write-back & timeline** | 15 | Durable outbox + read-after-write reconciliation + full chronological `timeline_events` rendered in UI |
| **Ops console** | 15 | Next.js live list w/ filters, KPI bar, conversation pane, working **Take Over / Release** locking bot out, manual write-back |
| **Safety** | 10 | `safety.py` + `test_safety.py`: PII masked in prompts & logs, multilingual no-promise output filter, hard opt-out gate |
| **Engineering** | 15 | Public GitHub repo, Docker deploy w/ live URL, env-flagged `/api/eval/*` hooks verified, automated tests, crisp `README.md` |
| **Bonus** | +30 | Pincode serviceability check (`GET /v1/pincodes/{pincode}`), native Hindi & Tamil script replies, outbound voice fallback for `no_reply` |

---

## 8. Walkthrough Preparation Notes (to expand in `docs/walkthrough_notes.md`)

1. **Role-play — Explaining a wrong reschedule to Ritu:**
   - Lead with ownership & impact (single shipment vs systemic, immediate fix via TMS override + courtesy call to customer, courier penalty exposure).
   - Pull up the `timeline_events` audit trail: show *which* turn was ambiguous, whether the confirmation gate fired, and whether `Idempotency-Key` prevented any duplicate.
   - Give concrete prevention: e.g., tighten ambiguous-date confirmation wording (explicit weekday + date), add regression case to the 300+ eval suite, alert ops on low-confidence date extraction.
2. **Scoping trade-offs:**
   - Why hybrid deterministic + LLM instead of pure agentic tool-calling (safety, zero false promises, < ₹1/rescued cost).
   - Why WhatsApp-style simulator + clean channel adapter before Meta BSP onboarding (5-day velocity, unblocked eval hooks).
   - Why SQLite WAL + in-process worker for pilot (ship fast, zero infra failure points) with clean swap path to Postgres + Redis.
   - Why polling *alongside* webhooks (Karan flagged dropped events; reliability beats elegance).
3. **What we measure in Week 1 of a real rollout:**
   - **Operational funnel:** % NDRs contacted within 30 min, response rate by language/city, confirmation completion rate, reminder lift, human takeover rate.
   - **Quality & Safety:** Double-booking count (target: **0**), invalid/unserviceable pincode catch rate, opt-out compliance (target: **100%**), policy-filter trigger count, wrong-reschedule dispute rate.
   - **Business & Finance:** Re-attempt success rate (leading indicator toward >70%), early RTO conversion vs control cohort (toward <24%), median time to resolve (toward <2h), actual ₹/rescued (LLM + BSP + voice).
