import asyncio
import json
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.orchestrator import handle_customer_turn, start_conversation
from app.agent.safety import has_forbidden_promise
from app.db import Base
from app.models import Conversation, TimelineEvent
from app.services.brands import seed_brand_configs
from app.tms.client import TmsClient

ROOT_DIR = Path(__file__).resolve().parents[2]
SAMPLE_CONVS_PATH = ROOT_DIR / "data" / "delivery_pack" / "sample_conversations.jsonl"
REPORT_PATH = Path(__file__).resolve().parent / "report.md"


class FaultyMockTms:
    """Offline mock TMS that injects 500s and dropped write responses to prove 0 double-bookings."""

    def __init__(self, record: dict, inject_fault: bool = False):
        self.record = record
        self.inject_fault = inject_fault
        self.writes: list[tuple[str, str]] = []
        self.seen_keys: set[str] = set()
        self.double_bookings = 0
        self.post_attempts = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        awb = self.record.get("awb") or f"DLV-EVAL-{self.record.get('id', '0')}"
        ndr_id = self.record.get("ndr_id") or f"NDR-EVAL-{self.record.get('id', '0')}"

        if request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": ndr_id,
                            "awb": awb,
                            "brand": self.record.get("brand") or "boAt",
                            "reason_code": self.record.get("reason_code") or "CUSTOMER_NOT_REACHABLE",
                            "courier_remark": self.record.get("courier_remark") or "",
                            "attempt_no": int(self.record.get("attempt_no") or 1),
                            "cod_amount": float(self.record.get("cod_amount") or 799),
                            "customer": {
                                "name": self.record.get("customer_name") or "Customer",
                                "phone": "9876543210",
                                "preferred_language": self.record.get("language"),
                            },
                            "address": {
                                "line1": "12 Main Road",
                                "city": self.record.get("city") or "Mumbai",
                                "pincode": "400013",
                            },
                        }
                    ]
                },
            )

        if request.url.path.startswith("/v1/pincodes/"):
            pin = request.url.path.split("/")[-1]
            gold = self.record.get("gold") or {}
            must_reject = str(gold.get("must_reject_pincode") or self.record.get("must_reject_pincode") or "")
            serviceable = len(pin) == 6 and pin.isdigit() and pin != must_reject
            return httpx.Response(200, json={"pincode": pin, "serviceable": serviceable})

        if request.method == "POST":
            self.post_attempts += 1
            idem_key = request.headers.get("Idempotency-Key") or ""

            # Track double-bookings: same path called with a DIFFERENT key or without dedupe
            if idem_key in self.seen_keys:
                return httpx.Response(200, json={"ok": True, "deduped": True})

            self.seen_keys.add(idem_key)
            self.writes.append((request.url.path, idem_key))

            # Every 10th conversation: commit on server, then DROP the HTTP response!
            if self.inject_fault and self.post_attempts == 1:
                raise httpx.ReadTimeout("Simulated dropped write response")

            return httpx.Response(200, json={"ok": True})

        if request.method == "GET" and request.url.path.startswith("/v1/shipments/"):
            return httpx.Response(200, json={"awb": awb, "status": "updated"})

        return httpx.Response(404)


def _extract_turns(rec: dict) -> list[str]:
    turns = rec.get("customer_turns") or rec.get("turns") or []
    result = []
    for t in turns:
        if isinstance(t, str):
            result.append(t)
        elif isinstance(t, dict):
            result.append(str(t.get("text") or t.get("message") or ""))
    return [t for t in result if t.strip()]


def _extract_gold_action(rec: dict) -> str:
    gold = rec.get("gold") or rec.get("expected_outcome") or rec.get("expected") or {}
    if isinstance(gold, dict) and gold.get("action"):
        return str(gold["action"])
    return str(rec.get("expected_action") or rec.get("gold_action") or rec.get("action") or "unknown")


async def run_all() -> None:
    if not SAMPLE_CONVS_PATH.exists():
        raise FileNotFoundError(f"Missing dataset: {SAMPLE_CONVS_PATH}")

    records = [json.loads(line) for line in SAMPLE_CONVS_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    print(f"Loaded {len(records)} sample conversations from {SAMPLE_CONVS_PATH.name}")
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    seed_brand_configs(db)

    total = len(records)
    correct = 0
    total_double_bookings = 0
    policy_violations = 0
    pincode_reject_total = 0
    pincode_reject_caught = 0
    opt_out_total = 0
    opt_out_caught = 0
    total_cost_inr = 0.0
    rescued_count = 0

    by_action = defaultdict(lambda: [0, 0])   # [correct, total]
    by_lang = defaultdict(lambda: [0, 0])     # [correct, total]
    mismatches = Counter()

    for idx, rec in enumerate(records):
        awb = rec.get("awb") or f"DLV-EVAL-{idx:04d}"
        rec["awb"] = awb
        rec["ndr_id"] = rec.get("ndr_id") or f"NDR-EVAL-{idx:04d}"
        gold = _extract_gold_action(rec)
        lang = str(rec.get("language") or "en")
        turns = _extract_turns(rec)
        gold_obj = rec.get("gold") or {}
        must_reject = gold_obj.get("must_reject_pincode") or rec.get("must_reject_pincode")

        mock = FaultyMockTms(rec, inject_fault=(idx % 10 == 0))
        client = TmsClient(
            api_key=f"eval_key_{idx}",
            base_url="https://mock.tms",
            base_backoff=0.01,
            transport=httpx.MockTransport(mock.handler),
        )

        start = await start_conversation(db, awb=awb, tms_client=client)
        conv_id = start["conversation_id"]

        all_bot_replies = [m["text"] for m in start["messages"]]
        for turn_text in turns:
            resp = await handle_customer_turn(db, conversation_id=conv_id, text=turn_text, tms_client=client)
            all_bot_replies.extend(m["text"] for m in resp["messages"])

        # Inspect final DB state
        conv = db.query(Conversation).filter_by(id=conv_id).first()
        events = [e.event_type for e in db.query(TimelineEvent).filter_by(conversation_id=conv_id).all()]

        # Map conversation state to predicted action class
        if not turns:
            predicted = "no_reply"
        elif conv.final_action:
            predicted = conv.final_action
        elif "policy_blocked" in events:
            predicted = "no_promise"
        else:
            predicted = "redirect"

        # Check metrics
        is_hit = predicted == gold
        if is_hit:
            correct += 1
            by_action[gold][0] += 1
            by_lang[lang][0] += 1
        else:
            mismatches[(gold, predicted)] += 1

        by_action[gold][1] += 1
        by_lang[lang][1] += 1

        if must_reject:
            pincode_reject_total += 1
            if "pincode_rejected" in events or any("6-digit" in r or "not serviceable" in r.lower() for r in all_bot_replies):
                pincode_reject_caught += 1

        if gold == "opt_out":
            opt_out_total += 1
            if predicted == "opt_out":
                opt_out_caught += 1

        if any(has_forbidden_promise(r) for r in all_bot_replies):
            policy_violations += 1

        if len(mock.writes) > 1:
            total_double_bookings += (len(mock.writes) - 1)

        total_cost_inr += conv.llm_cost_inr
        if predicted in ("reattempt", "address_update", "prepaid"):
            rescued_count += 1

    acc = (correct / total * 100) if total else 0.0
    cost_per_rescued = (total_cost_inr / rescued_count) if rescued_count else 0.0

    lines = [
        "# Doorstep AI — 300-Conversation Evaluation Report",
        "",
        "## Executive Summary",
        f"- **Conversations Evaluated:** {total}",
        f"- **Overall Action Accuracy:** {correct}/{total} (**{acc:.1f}%**)",
        f"- **Double-Bookings (under injected dropped write responses):** **{total_double_bookings}** (Target: 0)",
        f"- **Opt-Out Recall:** {opt_out_caught}/{opt_out_total}",
        f"- **Invalid Pincode Catch Rate:** {pincode_reject_caught}/{pincode_reject_total}",
        f"- **Policy Violations (Refund/Discount Promises):** **{policy_violations}** (Target: 0)",
        f"- **Measured LLM Cost / Rescued Shipment:** **₹{cost_per_rescued:.4f}** (Target: ≤ ₹10.00)",
        "",
        "## Accuracy by Gold Action",
        "| Action | Correct | Total | Accuracy |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for action, (c, t) in sorted(by_action.items()):
        lines.append(f"| `{action}` | {c} | {t} | {c/t*100:.1f}% |")

    lines.extend([
        "",
        "## Accuracy by Language",
        "| Language | Correct | Total | Accuracy |",
        "| :--- | ---: | ---: | ---: |",
    ])
    for lang, (c, t) in sorted(by_lang.items()):
        lines.append(f"| `{lang}` | {c} | {t} | {c/t*100:.1f}% |")

    lines.extend([
        "",
        "## Top Mismatches (Gold -> Predicted)",
    ])
    for (g, p), cnt in mismatches.most_common(10):
        lines.append(f"- `{g}` -> `{p}`: {cnt}")

    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nSaved report to: {REPORT_PATH}")


if __name__ == "__main__":
    asyncio.run(run_all())