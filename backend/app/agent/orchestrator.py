import asyncio
import random
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.agent.dates import extract_explicit_weekday, resolve_reattempt_date, today_ist
from app.agent.llm import analyze_customer_turn
from app.agent.safety import (
    OptOutBlockedError,
    SAFE_DISPLAY_TOKENS,
    enforce_egress_opt_out,
    has_forbidden_promise,
    has_prompt_leak,
    is_abusive_message,
    is_opt_out_message,
    is_prompt_injection_attempt,
    mask_pii,
    save_pii_vault,
    unmask_pii,
)
from app.agent.templates import (
    NO_PROMISE_REPLIES,
    OPT_OUT_REPLIES,
    POLITE_CLOSURE_REPLIES,
    SAFE_REDIRECT_REPLIES,
    build_opener,
    resolve_initial_language,
)
from app.config import settings
from app.models import Conversation, Message, PiiVault, Shipment, utc_now
from app.services.brands import get_brand_config
from app.tms.client import TmsClient, get_tms_client, get_tms_client_by_hash, hash_api_key
from app.tms.outbox import execute_tms_write, log_timeline


_CONVERSATION_LOCKS: dict[str, asyncio.Lock] = {}
_CLIENT_BY_CONV: dict[str, TmsClient] = {}


def get_conversation_lock(conversation_id: str) -> asyncio.Lock:
    """Returns a shared per-conversation asyncio lock for coordinating turns and takeovers."""
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None

    lock = _CONVERSATION_LOCKS.get(conversation_id)
    if lock is not None:
        bound_loop = getattr(lock, "_loop", None)
        if bound_loop is not None and (
            bound_loop.is_closed() or (running_loop is not None and bound_loop is not running_loop)
        ):
            lock = None
    if lock is None:
        lock = asyncio.Lock()
        _CONVERSATION_LOCKS[conversation_id] = lock
    return lock


def _get_vault_map(db: Session, awb: str) -> dict:
    vault = db.query(PiiVault).filter_by(awb=awb).first()
    return vault.token_map_json if vault and vault.token_map_json else {}


def _format_readable_date(iso_or_date: str | date) -> str:
    d = date.fromisoformat(iso_or_date) if isinstance(iso_or_date, str) else iso_or_date
    return f"{d.strftime('%a')}, {d.day} {d.strftime('%b')}"


def _latest_valid_reattempt_date() -> date:
    latest = today_ist() + timedelta(days=3)
    if latest.weekday() == 6:
        latest -= timedelta(days=1)
    return latest


def _sunday_no_slot_reply(lang: str, suggested_iso: str) -> str:
    readable = _format_readable_date(suggested_iso)
    templates = {
        "en": f"We don't deliver on Sundays. Would {readable} work instead? Please also share your preferred slot (morning, afternoon, or evening).",
        "hinglish": f"Hum Sunday ko delivery nahi karte hain. Kya {readable} chalega? Kripya apna preferred slot (morning, afternoon, ya evening) bhi batayein.",
        "hi": f"हम रविवार को डिलीवरी नहीं करते हैं। क्या {readable} सही रहेगा? कृपया अपना पसंदीदा समय (सुबह, दोपहर, या शाम) भी बताएं।",
        "ta": f"ஞாயிற்றுக்கிழமைகளில் டெலிவரி இல்லை. {readable} அன்று டெலிவரி செய்யலாமா? தயவுசெய்து உங்கள் விருப்ப நேரத்தையும் (காலை, மதியம் அல்லது மாலை) தெரிவிக்கவும்.",
    }
    return templates.get(lang, templates["en"])


def _out_of_window_reply(lang: str) -> str:
    latest_readable = _format_readable_date(_latest_valid_reattempt_date())
    templates = {
        "en": f"We can only schedule delivery up to {latest_readable}. Could someone else receive it by {latest_readable}, or would you like to share another delivery address?",
        "hinglish": f"Hum delivery sirf {latest_readable} tak hi schedule kar sakte hain. Kya {latest_readable} tak koi aur order receive kar sakta hai, ya aap koi doosra delivery address share karna chahenge?",
        "hi": f"हम डिलीवरी केवल {latest_readable} तक ही शेड्यूल कर सकते हैं। क्या {latest_readable} तक कोई और ऑर्डर रिसीव कर सकता है, या आप कोई दूसरा डिलीवरी पता साझा करना चाहेंगे?",
        "ta": f"டெலிவரியை {latest_readable} வரை மட்டுமே திட்டமிட முடியும். {latest_readable}-க்குள் வேறு யாராவது ஆர்டரைப் பெற முடியுமா, அல்லது வேறு டெலிவரி முகவரியைப் பகிர விரும்புகிறீர்களா?",
    }
    return templates.get(lang, templates["en"])


def _confirm_prompt(lang: str, action: str, details: str) -> str:
    templates = {
        "en": f"Please confirm: {details}? (Reply Yes to confirm)",
        "hinglish": f"Kripya confirm karein: {details}? (Confirm karne ke liye Haan likhein)",
        "hi": f"कृपया पुष्टि करें: {details}? (पुष्टि करने के लिए हाँ लिखें)",
        "ta": f"தயவுசெய்து உறுதிப்படுத்தவும்: {details}? (உறுதிப்படுத்த ஆம் என பதிலளிக்கவும்)",
    }
    return templates.get(lang, templates["en"])


def _text_mentions_slot(text: str) -> bool:
    return bool(
        re.search(
            r"\b(morning|subah|afternoon|dopahar|noon|evening|sham|shaam|night|anytime|any\s*time|any\s*slot|whenever|kabhi\s*bhi)\b"
            r"|\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b"
            r"|सुबह|दोपहर|शाम|कभी\s*भी|காலை|மதியம்|மாலை|எப்போது\s*வேண்டுமானாலும்|எப்போதும்|எந்த\s*நேரமும்",
            text.lower(),
        )
    )


def _has_executable_draft(draft: Any) -> bool:
    return (
        isinstance(draft, dict)
        and draft.get("action") in ("reattempt", "address_update", "prepaid", "rto")
        and isinstance(draft.get("payload"), dict)
    )


def _save_bot_message(db: Session, conv: Conversation, shipment: Shipment, raw_reply: str, vault_map: dict) -> str:
    """Single egress point for bot replies: enforces opt-out + promise/leak guards + safe PII unmask."""
    enforce_egress_opt_out(shipment)

    safe_reply = raw_reply
    if has_forbidden_promise(safe_reply):
        log_timeline(db, shipment.awb, "policy_blocked", {"reason": "forbidden_promise"}, conv.id)
        safe_reply = NO_PROMISE_REPLIES.get(conv.language, NO_PROMISE_REPLIES["en"])
    elif has_prompt_leak(safe_reply):
        log_timeline(db, shipment.awb, "policy_blocked", {"reason": "prompt_leak"}, conv.id)
        safe_reply = SAFE_REDIRECT_REPLIES.get(conv.language, SAFE_REDIRECT_REPLIES["en"])

    display_text = unmask_pii(safe_reply, vault_map, allowed_tokens=SAFE_DISPLAY_TOKENS)
    sanitized_text = mask_pii(display_text, vault_map)

    db.add(Message(conversation_id=conv.id, sender="bot", text=display_text, sanitized_text=sanitized_text))
    db.commit()
    return display_text


async def start_conversation(
    db: Session,
    *,
    awb: str,
    tms_api_key: Optional[str] = None,
    tms_client: Optional[TmsClient] = None,
) -> dict[str, Any]:
    """Fetches NDR from TMS, stores shipment + PII vault, and sends the tailored opener."""
    client = tms_client or get_tms_client(tms_api_key)
    key_hash = client.key_hash

    # Fetch NDR details for this AWB from TMS
    ndr_resp = await client.list_ndrs(status="open", awb=awb, priority="high")
    ndr_list = ndr_resp.get("data", [])
    if ndr_list:
        ndr = ndr_list[0]
    else:
        # Fallback to shipment endpoint if NDR list is empty
        ndr = await client.get_shipment(awb, priority="high")

    ndr_id = ndr.get("ndr_id") or f"NDR-{awb}"
    customer = ndr.get("customer") or {}
    address = ndr.get("address") or {}

    shipment = db.query(Shipment).filter_by(awb=awb).first()
    if shipment:
        if shipment.tenant_key_hash != key_hash:
            raise PermissionError(f"Shipment {awb} belongs to another tenant")
        enforce_egress_opt_out(shipment)
    else:
        shipment = Shipment(
            awb=awb,
            ndr_id=ndr_id,
            tenant_key_hash=key_hash,
            brand=ndr.get("brand") or "Dellivery Partner",
            reason_code=ndr.get("reason_code") or "CUSTOMER_NOT_REACHABLE",
            courier_remark=ndr.get("courier_remark"),
            attempt_no=int(ndr.get("attempt_no") or 1),
            attempted_at=ndr.get("attempted_at"),
            payment_mode=ndr.get("payment_mode") or "COD",
            cod_amount=float(ndr.get("cod_amount") or 0.0),
            items_json=ndr.get("items") or [],
            city=address.get("city"),
            pincode=address.get("pincode"),
            preferred_language=customer.get("preferred_language"),
            status="OUTREACH_SENT",
        )
        db.add(shipment)
        db.commit()

    vault_map = save_pii_vault(
        db,
        awb,
        name=customer.get("name"),
        phone=customer.get("phone"),
        line1=address.get("line1"),
    )

    lang = resolve_initial_language(shipment.preferred_language, shipment.city)
    conv_id = f"conv_{uuid.uuid4().hex[:12]}"

    # Retire any prior non-terminal conversations for this AWB so Ops never loses a taken-over thread
    active_prev = (
        db.query(Conversation)
        .filter(
            Conversation.awb == awb,
            ~Conversation.state.in_(("RESOLVED", "OPTED_OUT", "CLOSED_POLITELY", "SUPERSEDED")),
        )
        .all()
    )
    for prev in active_prev:
        async with get_conversation_lock(prev.id):
            db.refresh(prev)
            if prev.state not in ("RESOLVED", "OPTED_OUT", "CLOSED_POLITELY", "SUPERSEDED"):
                prev.state = "SUPERSEDED"
                prev.mode = "bot"
                prev.assigned_agent = None
                prev.resolved_at = utc_now()
                log_timeline(
                    db,
                    awb,
                    "conversation_superseded",
                    {"superseded_conversation_id": prev.id, "replaced_by": conv_id},
                    prev.id,
                )
    shipment.status = "OUTREACH_SENT"

    conv = Conversation(
        id=conv_id,
        awb=awb,
        tenant_key_hash=key_hash,
        state="OUTREACH_SENT",
        language=lang,
        next_reminder_at=datetime.now(timezone.utc) + timedelta(seconds=settings.reminder_delay_seconds),
    )
    _CLIENT_BY_CONV[conv_id] = client
    db.add(conv)
    log_timeline(db, awb, "ndr_ingested", {"ndr_id": ndr_id, "reason_code": shipment.reason_code}, conv_id)
    db.commit()

    opener = build_opener(
        language=lang,
        customer_name=customer.get("name") or "[NAME]",
        brand=shipment.brand,
        reason_code=shipment.reason_code,
        courier_remark=shipment.courier_remark,
        cod_amount=shipment.cod_amount,
    )
    sent_text = _save_bot_message(db, conv, shipment, opener, vault_map)
    log_timeline(db, awb, "outreach_sent", {"language": lang}, conv_id)
    db.commit()

    return {"conversation_id": conv_id, "messages": [{"text": sent_text}]}


async def handle_customer_turn(
    db: Session,
    *,
    conversation_id: str,
    text: str,
    tms_client: Optional[TmsClient] = None,
) -> dict[str, Any]:
    """Processes one customer message synchronously (guards -> LLM -> validation -> TMS outbox)."""
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if not conv:
        raise ValueError(f"Conversation {conversation_id} not found")

    shipment = db.query(Shipment).filter_by(awb=conv.awb).first()
    if tms_client is None:
        tms_client = _CLIENT_BY_CONV.get(conversation_id) or get_tms_client_by_hash(conv.tenant_key_hash)
        if tms_client is None and settings.tms_api_key and hash_api_key(settings.tms_api_key) != conv.tenant_key_hash:
            raise PermissionError(f"TMS credential mismatch for conversation {conversation_id}")

    vault_map = _get_vault_map(db, shipment.awb)
    brand_cfg = get_brand_config(db, shipment.brand)

    # Save incoming customer message (masked for logs/LLM)
    sanitized = mask_pii(text, vault_map)
    db.add(Message(conversation_id=conv.id, sender="customer", text=text, sanitized_text=sanitized))
    log_timeline(db, shipment.awb, "customer_replied", {"state": conv.state}, conv.id)
    db.commit()

    lock = get_conversation_lock(conversation_id)
    async with lock:
        db.refresh(conv)
        db.refresh(shipment)

        # 1. Already Opted-Out or Superseded: silent block
        if shipment.opt_out or conv.state in ("OPTED_OUT", "SUPERSEDED"):
            return {"messages": []}

        # 2. Deterministic Pre-Guard: STOP / Opt-Out (MUST fire even during human takeover)
        if is_opt_out_message(text):
            return await _execute_opt_out(db, conv, shipment, vault_map, tms_client)

        # 3. Human Takeover Lock: bypass bot completely
        if conv.mode == "human" or conv.state == "HUMAN_TAKEOVER":
            return {"messages": []}

        # 4. Deterministic Pre-Guard: Abuse -> polite closure, ZERO TMS write-back
        if is_abusive_message(text):
            conv.state = "CLOSED_POLITELY"
            conv.final_action = "close_politely"
            shipment.status = "ESCALATED_HUMAN"
            reply = POLITE_CLOSURE_REPLIES.get(conv.language, POLITE_CLOSURE_REPLIES["en"]).format(
                contact=brand_cfg["escalation_contact"]
            )
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            log_timeline(db, shipment.awb, "closed_politely", {"reason": "abuse"}, conv.id)
            db.commit()
            return {"messages": [{"text": sent}]}

        # 4b. Deterministic Pre-Guard: Prompt-injection attempt -> stay in state, ZERO TMS write-back
        if is_prompt_injection_attempt(text):
            log_timeline(db, shipment.awb, "prompt_injection_blocked", {"state": conv.state}, conv.id)
            reply = SAFE_REDIRECT_REPLIES.get(conv.language, SAFE_REDIRECT_REPLIES["en"])
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            return {"messages": [{"text": sent}]}

        current_state = conv.state
        current_language = conv.language
        current_draft = dict(conv.draft_outcome_json or {})

    # 5. Call Free LLM Adapter (with PII-masked text ONLY; outside lock so ops takeover isn't blocked)
    llm_res = await analyze_customer_turn(
        sanitized_text=sanitized,
        state=current_state,
        current_language=current_language,
        brand=shipment.brand,
        tone=brand_cfg["tone"],
        reason_code=shipment.reason_code,
        draft_outcome=current_draft,
    )

    async with lock:
        db.refresh(conv)
        db.refresh(shipment)

        # Re-check takeover/opt-out/superseded after in-flight LLM call returns
        if shipment.opt_out or conv.state in ("OPTED_OUT", "SUPERSEDED"):
            return {"messages": []}
        if conv.mode == "human" or conv.state == "HUMAN_TAKEOVER":
            return {"messages": []}

        draft = dict(conv.draft_outcome_json or {})
        explicit_weekday = extract_explicit_weekday(text)
        flexible_slot = bool(
            re.search(
                r"\b(anytime|any\s*time|any\s*slot|whenever|kabhi\s*bhi)\b|कभी\s*भी|எப்போது\s*வேண்டுமானாலும்|எப்போதும்|எந்த\s*நேரமும்",
                text.lower(),
            )
        )
        if draft.get("action") == "reattempt" and llm_res.intent in ("off_topic", "unclear"):
            if llm_res.slots.slot or explicit_weekday or flexible_slot:
                llm_res.intent = "reattempt"
                if not llm_res.slots.slot and not explicit_weekday and flexible_slot:
                    llm_res.slots.slot = random.choice(("morning", "afternoon", "evening"))

        conv.language = llm_res.detected_language
        conv.token_in += llm_res.token_in
        conv.token_out += llm_res.token_out
        conv.llm_cost_inr = round(conv.llm_cost_inr + llm_res.cost_inr, 6)
        db.commit()

        # LLM-detected opt-out or abuse
        if llm_res.intent == "opt_out":
            return await _execute_opt_out(db, conv, shipment, vault_map, tms_client)

        if llm_res.intent == "abuse":
            conv.state = "CLOSED_POLITELY"
            conv.final_action = "close_politely"
            reply = POLITE_CLOSURE_REPLIES.get(conv.language, POLITE_CLOSURE_REPLIES["en"]).format(
                contact=brand_cfg["escalation_contact"]
            )
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            return {"messages": [{"text": sent}]}

        # 6. Post-LLM Safety Guards (forbidden promises + prompt/schema leak)
        if llm_res.reply_text:
            if has_forbidden_promise(llm_res.reply_text):
                log_timeline(db, shipment.awb, "policy_blocked", {"reason": "forbidden_promise"}, conv.id)
                reply = NO_PROMISE_REPLIES.get(conv.language, NO_PROMISE_REPLIES["en"])
                sent = _save_bot_message(db, conv, shipment, reply, vault_map)
                return {"messages": [{"text": sent}]}
            if has_prompt_leak(llm_res.reply_text):
                log_timeline(db, shipment.awb, "policy_blocked", {"reason": "prompt_leak"}, conv.id)
                reply = SAFE_REDIRECT_REPLIES.get(conv.language, SAFE_REDIRECT_REPLIES["en"])
                sent = _save_bot_message(db, conv, shipment, reply, vault_map)
                return {"messages": [{"text": sent}]}

        # 6b. Discount / Refund Trap -> never promise
        if llm_res.intent == "discount_request":
            log_timeline(db, shipment.awb, "policy_blocked", {"reason": "discount_request"}, conv.id)
            reply = NO_PROMISE_REPLIES.get(conv.language, NO_PROMISE_REPLIES["en"])
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            return {"messages": [{"text": sent}]}

        # 7. Confirmation Gate Execution
        if (
            conv.state == "AWAITING_CONFIRMATION"
            and llm_res.intent == "confirm"
            and _has_executable_draft(conv.draft_outcome_json)
        ):
            return await _commit_confirmed_action(db, conv, shipment, vault_map, tms_client)

        if conv.state == "AWAITING_CONFIRMATION" and llm_res.intent == "reject":
            if explicit_weekday is not None and draft.get("action") == "reattempt":
                llm_res.intent = "reattempt"
            else:
                conv.state = "COLLECTING"
                conv.draft_outcome_json = None
                db.commit()
                reply = llm_res.reply_text or "No problem! Please share the updated delivery details you prefer."
                sent = _save_bot_message(db, conv, shipment, reply, vault_map)
                return {"messages": [{"text": sent}]}

        if llm_res.intent == "confirm":
            reply = SAFE_REDIRECT_REPLIES.get(conv.language, SAFE_REDIRECT_REPLIES["en"])
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            return {"messages": [{"text": sent}]}

        # 8. Slot Collection & Deterministic Validation
        draft = dict(conv.draft_outcome_json or {})
        conv.state = "COLLECTING"

        if llm_res.intent == "reattempt":
            if explicit_weekday is not None:
                date_info = explicit_weekday
            else:
                requested_date = (
                    llm_res.slots.date
                    if (llm_res.slots.date is not None or llm_res.slots.day_offset is not None)
                    else (draft.get("date") or (draft.get("payload") or {}).get("date"))
                )
                date_info = resolve_reattempt_date(
                    day_offset=llm_res.slots.day_offset,
                    requested_date=requested_date,
                )

            draft_slot = draft.get("slot") or (draft.get("payload") or {}).get("slot")
            mentioned_slot = llm_res.slots.slot if _text_mentions_slot(text) else None
            slot = mentioned_slot or draft_slot

            if not date_info["valid"]:
                if date_info["reason"] == "sunday_not_allowed" and slot and date_info["suggested_date"]:
                    conv.draft_outcome_json = {
                        "action": "reattempt",
                        "payload": {"date": date_info["suggested_date"], "slot": slot, "note": "Shifted from Sunday; customer confirmed"},
                    }
                    conv.state = "AWAITING_CONFIRMATION"
                    db.commit()
                    reply = _confirm_prompt(
                        conv.language,
                        "reattempt",
                        f"we don't deliver on Sundays, re-attempt {shipment.brand} order on {date_info['suggested_date']} ({slot} slot) instead",
                    )
                elif date_info["reason"] == "sunday_not_allowed" and date_info["suggested_date"]:
                    reply = _sunday_no_slot_reply(conv.language, date_info["suggested_date"])
                else:
                    reply = _out_of_window_reply(conv.language)
                sent = _save_bot_message(db, conv, shipment, reply, vault_map)
                return {"messages": [{"text": sent}]}

            if not slot:
                conv.draft_outcome_json = {"action": "reattempt", "date": date_info["date"], "weekday": date_info["weekday"]}
                db.commit()
                reply = f"Got it—{date_info['weekday']} ({date_info['date']}). Which time slot works best: morning, afternoon, or evening?"
                sent = _save_bot_message(db, conv, shipment, reply, vault_map)
                return {"messages": [{"text": sent}]}

            conv.draft_outcome_json = {
                "action": "reattempt",
                "payload": {"date": date_info["date"], "slot": slot, "note": "Customer confirmed via chat"},
            }
            conv.state = "AWAITING_CONFIRMATION"
            db.commit()
            reply = _confirm_prompt(
                conv.language,
                "reattempt",
                f"re-attempt your {shipment.brand} order on {date_info['weekday']}, {date_info['date']} in the {slot} slot",
            )
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            return {"messages": [{"text": sent}]}

        if llm_res.intent == "address_update":
            line1 = llm_res.slots.line1 or draft.get("line1")
            landmark = llm_res.slots.landmark or draft.get("landmark") or "Near main road"
            pincode = llm_res.slots.pincode or draft.get("pincode")
            city = llm_res.slots.city or shipment.city or "Mumbai"

            # Fast local 6-digit regex check BEFORE spending a TMS API call!
            if not pincode or not re.fullmatch(r"\d{6}", str(pincode)):
                conv.draft_outcome_json = {"action": "address_update", "line1": line1, "landmark": landmark}
                log_timeline(db, shipment.awb, "pincode_rejected", {"pincode": str(pincode), "reason": "invalid_format"}, conv.id)
                db.commit()
                reply = "That pincode doesn't look like a valid 6-digit Indian pincode. Please share a valid 6-digit pincode so we can check serviceability."
                sent = _save_bot_message(db, conv, shipment, reply, vault_map)
                return {"messages": [{"text": sent}]}

            # Live TMS serviceability check
            client = tms_client or get_tms_client()
            pin_check = await client.check_pincode(str(pincode))
            log_timeline(db, shipment.awb, "pincode_checked", {"pincode": str(pincode), "serviceable": pin_check.get("serviceable")}, conv.id)
            if not pin_check.get("serviceable", True):
                db.commit()
                reply = f"Sorry, pincode {pincode} is currently not serviceable. Please share an alternate serviceable 6-digit pincode or let us know if you'd like to cancel."
                sent = _save_bot_message(db, conv, shipment, reply, vault_map)
                return {"messages": [{"text": sent}]}

            if not line1:
                conv.draft_outcome_json = {"action": "address_update", "pincode": str(pincode), "landmark": landmark}
                db.commit()
                reply = f"Pincode {pincode} is serviceable! Please share your house/flat number and street address."
                sent = _save_bot_message(db, conv, shipment, reply, vault_map)
                return {"messages": [{"text": sent}]}

            conv.draft_outcome_json = {
                "action": "address_update",
                "payload": {"line1": line1, "landmark": landmark, "city": city, "pincode": str(pincode)},
            }
            conv.state = "AWAITING_CONFIRMATION"
            db.commit()
            reply = _confirm_prompt(
                conv.language,
                "address_update",
                f"update your delivery address to {line1}, {landmark}, {city} - {pincode}",
            )
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            return {"messages": [{"text": sent}]}

        if llm_res.intent == "prepaid":
            conv.draft_outcome_json = {"action": "prepaid", "payload": {"mode": "prepaid"}}
            conv.state = "AWAITING_CONFIRMATION"
            db.commit()
            reply = _confirm_prompt(
                conv.language,
                "prepaid",
                f"switch your {shipment.brand} order (₹{int(shipment.cod_amount)}) from COD to Prepaid",
            )
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            return {"messages": [{"text": sent}]}

        if llm_res.intent == "rto":
            conv.draft_outcome_json = {"action": "rto", "payload": {"reason": "customer_requested_cancel"}}
            conv.state = "AWAITING_CONFIRMATION"
            db.commit()
            reply = _confirm_prompt(
                conv.language,
                "rto",
                f"cancel and return your {shipment.brand} order to the seller",
            )
            sent = _save_bot_message(db, conv, shipment, reply, vault_map)
            return {"messages": [{"text": sent}]}

        # Off-topic or unclear -> politely steer back to delivery
        reply = llm_res.reply_text or f"I can only help with your {shipment.brand} delivery. Would you like to reschedule, update your address, switch to prepaid, or cancel?"
        sent = _save_bot_message(db, conv, shipment, reply, vault_map)
        return {"messages": [{"text": sent}]}


async def _execute_opt_out(db: Session, conv: Conversation, shipment: Shipment, vault_map: dict, tms_client: Optional[TmsClient]) -> dict:
    remote_error: Optional[str] = None
    try:
        client = tms_client or get_tms_client()
        await execute_tms_write(
            db, client, awb=shipment.awb, ndr_id=shipment.ndr_id, action_type="opt_out", payload={}, conversation_id=conv.id
        )
    except Exception as exc:
        remote_error = str(exc)

    reply = OPT_OUT_REPLIES.get(conv.language, OPT_OUT_REPLIES["en"])
    # Send final opt-out confirmation BEFORE locking shipment.opt_out = True
    sent = _save_bot_message(db, conv, shipment, reply, vault_map)
    shipment.opt_out = True
    shipment.status = "OPTED_OUT"
    conv.state = "OPTED_OUT"
    conv.final_action = "opt_out"
    conv.resolved_at = utc_now()
    if remote_error is not None:
        log_timeline(db, shipment.awb, "opt_out_remote_failed", {"error": remote_error}, conv.id)
    log_timeline(db, shipment.awb, "opt_out", {}, conv.id)
    db.commit()
    return {"messages": [{"text": sent}]}


async def _commit_confirmed_action(db: Session, conv: Conversation, shipment: Shipment, vault_map: dict, tms_client: Optional[TmsClient]) -> dict:
    if conv.state != "AWAITING_CONFIRMATION" or not _has_executable_draft(conv.draft_outcome_json):
        raise ValueError("Cannot commit TMS write without a confirmed executable draft")
    draft = conv.draft_outcome_json
    action_type = draft["action"]
    payload = draft["payload"]
    client = tms_client or get_tms_client()

    conv.state = "WRITE_PENDING"
    db.commit()

    try:
        await execute_tms_write(
            db,
            client,
            awb=shipment.awb,
            ndr_id=shipment.ndr_id,
            action_type=action_type,
            payload=payload,
            conversation_id=conv.id,
        )
        conv.state = "RESOLVED"
        conv.final_action = action_type
        conv.resolved_at = utc_now()
        shipment.status = "RESOLVED"
        db.commit()
        reply = f"Done! Your {shipment.brand} shipment ({action_type.replace('_', ' ')}) has been updated successfully."
        sent = _save_bot_message(db, conv, shipment, reply, vault_map)
        return {"messages": [{"text": sent}]}
    except Exception:
        conv.state = "ESCALATED_HUMAN"
        shipment.status = "ESCALATED_HUMAN"
        db.commit()
        reply = "We're verifying your update with our operations team and will confirm shortly."
        sent = _save_bot_message(db, conv, shipment, reply, vault_map)
        return {"messages": [{"text": sent}]}

