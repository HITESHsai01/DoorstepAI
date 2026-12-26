# Discovery Note — Dellivery NDR Rescue Pilot (Doorstep AI)

**To:** Ritu Malhotra, Head of Last-Mile Operations, Dellivery  
**From:** Forward Deployed Engineer  
**Engagement:** 5-Day Pilot Build & Deployment  

---

## 1. Executive Summary & Problem Statement

Dellivery manages last-mile logistics across **2,000 D2C brands**. Roughly **18% of Cash-on-Delivery (COD) shipments fail on the first attempt**, generating a Non-Delivery Report (NDR). Currently, a **40-person NDR desk in Gurugram** phones customers manually from spreadsheets—reaching only **~35%** of customers, frequently after couriers have already initiated Return-to-Origin (RTO).

Each RTO costs the brand **₹150–₹200** in two-way freight and drives merchant churn. Analysis of the 2,000 seeded pilot NDRs highlights the operational profile: **100% COD** (mean order value **₹926.20**), dominated by `CUSTOMER_NOT_REACHABLE` (**37.9%**) and `ADDRESS_ISSUE` (**23.1%**, including pincode mismatches and missing house numbers/landmarks), with `preferred_language` missing (`null`) in **30.7%** of events.

---

## 2. Users & Stakeholders

| Stakeholder | Daily Reality & Core Needs |
| :--- | :--- |
| **NDR Desk Agents & Lead (Fatima)** | Triaging high NDR volume manually across regions; needs automated first-touch triage, Tamil/Hindi/Hinglish/English support, polite closure on abusive threads, and instant **Take Over / Release** control. |
| **Head of Last-Mile Ops (Ritu Malhotra)** | Reducing RTO churn; needs live rescue KPIs, strict zero-discount/zero-refund policy enforcement, max 1 follow-up reminder, and total AI cost **≤ ₹10 per rescued shipment**. |
| **TMS Engineering (Karan)** | Protecting a legacy TMS (30 req/min limit, transient 5xx, lossy webhooks); requires idempotent writes (`Idempotency-Key`), zero duplicate courier bookings, and pincode checks before address updates. |
| **End Customers** | Expect fast, respectful chat in their own language/script (`en`, `hinglish`, `hi`, `ta`) with clear date/slot choices and immediate `STOP` opt-out compliance. |

---

## 3. Current vs. Target Pilot Workflow

- **Current:** Batch spreadsheets → manual phone calls → 35% contact rate → missed 3-day re-attempt windows, un-deduped retry double-bookings, occasional off-policy discount promises billed back to Dellivery.
- **Target Pilot (Doorstep AI):** Webhook + paginated TMS polling → outreach in **< 30 minutes** tailored to failure reason and language/city prior → deterministic date (`[today, today+3]` IST, no Sundays), pincode (`6-digit` + `GET /v1/pincodes/{pincode}`), and explicit confirmation gates → durable idempotent write-back → Ops Console with live timeline and human takeover.

---

## 4. 4-Week Pilot Success Metrics

| Metric | Baseline / Constraint | Target |
| :--- | :--- | :--- |
| **Pilot Brand RTO Rate** | 31% | **< 24%** |
| **Re-Attempt Delivery Success** | Manual desk (~35% reach) | **> 70%** |
| **Time to Customer Outreach / Resolution** | Delayed / manual spreadsheets | **< 30 min outreach; < 2 hr median resolve** |
| **AI + Messaging Cost per Rescued Shipment** | Finance threshold | **≤ ₹10.00 / rescued** |
| **Operational Safety & Policy** | Historical duplicate bookings & billing disputes | **0 double-bookings, 0 promise violations, 100% STOP compliance** |

---

## 5. Pilot Scope vs. Non-Scope

| In Scope (5-Day Pilot) | Out of Scope (Post-Pilot) |
| :--- | :--- |
| Automated multilingual chat agent (`en`, `hinglish`, `hi`, `ta`) tailored to all 5 NDR reason codes + per-brand tone configs (10 pilot brands + default). | Hosting payment checkout pages (TMS sends prepaid link on `payment-mode=prepaid`). |
| Resilient TMS client (28 req/min priority bucket, backoff, 24h pincode cache) + durable SHA-256 `Idempotency-Key` outbox + read-after-write reconciliation. | Modifying courier mobile apps, warehouse sortation, or carrier allocation. |
| Gurugram Ops Console (live KPIs, filters, full timeline/outbox audit trail, 1-click Take Over/Release, guarded manual replies) + WhatsApp & Voice simulators. | Meta WhatsApp BSP template onboarding / live carrier SIP trunk provisioning and TRAI DLT registration (adapter interfaces ready). |

---

## 6. Key Risks & Mitigations

1. **TMS 30 req/min Rate Limit & Lost Write Acks:** Reserve bucket capacity for interactive writes over background polling; enforce SHA-256 `Idempotency-Key` reuse and `GET /v1/shipments/{awb}` timeline reconciliation on timeouts.
2. **PII Leakage to Third-Party LLMs (Legal):** Isolate customer names, phones, and addresses in a local `pii_vault` table; mask PII before every LLM prompt/log and scrub unapproved tokens (`[PHONE]`, `[EXISTING_ADDR]`, `[UPI]`, `[EMAIL]`) on egress. Note: customer-supplied new street addresses are analyzed ephemerally via zero-retention LLM calls with zero raw prompt logging.
3. **Unauthorized Refund/Discount Promises:** Enforce pre/post-LLM prompt-injection + clause-aware `has_forbidden_promise` filters on **both** AI and manual Ops replies (`HTTP 400` block).
4. **Silent Opt-Out Bypass:** Run deterministic multilingual `STOP` detection **before** human-takeover bypass, lock local suppression immediately even if TMS write fails, and block bot/ops/voice egress via `enforce_egress_opt_out`.
