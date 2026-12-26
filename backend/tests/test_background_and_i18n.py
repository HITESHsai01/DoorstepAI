import asyncio
from datetime import date, datetime, timedelta, timezone
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent import dates as dates_mod
from app.agent import orchestrator
from app.agent.orchestrator import handle_customer_turn, start_conversation
from app.api.ops_routes import get_kpis
from app.config import settings
from app.db import Base
from app.models import Conversation, Message, Shipment, TimelineEvent
from app.schemas import ExtractedSlots, LlmTurnOutput
from app.services.background import run_ndr_poll_cycle, run_reminder_sweep
from app.tms.client import TmsClient


def _make_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _mock_tms(pages: dict[int, dict] | None = None):
    default_ndr = {
        "ndr_id": "NDR-BG-1",
        "awb": "DLV-BG-1",
        "brand": "boAt",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone switched off",
        "attempt_no": 1,
        "cod_amount": 799,
        "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "en"},
        "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400013"},
    }
    all_records = {}
    if pages:
        for p in pages.values():
            for item in p.get("data", []):
                all_records[item["awb"]] = item
    else:
        all_records["DLV-BG-1"] = default_ndr

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            awb = request.url.params.get("awb")
            if awb:
                item = all_records.get(awb)
                return httpx.Response(200, json={"data": [item] if item else []})
            page = int(request.url.params.get("page", "1"))
            if pages is not None:
                return httpx.Response(200, json=pages.get(page, {"data": [], "next_page": None}))
            return httpx.Response(200, json={"data": [default_ndr], "next_page": None})
        return httpx.Response(404)

    return TmsClient(api_key="bg_key", base_url="https://mock.tms", transport=httpx.MockTransport(handler))


def test_reminder_sweep_sends_once_and_skips_protected_states():
    Session = _make_db()
    db = Session()
    now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    past = now - timedelta(minutes=20)

    def add_case(awb: str, cid: str, state: str, *, mode: str = "bot", opt_out: bool = False, replied: bool = False):
        db.add(Shipment(awb=awb, ndr_id=f"NDR-{cid}", tenant_key_hash="k", brand="boAt", reason_code="CUSTOMER_NOT_REACHABLE", opt_out=opt_out))
        db.add(Conversation(id=cid, awb=awb, tenant_key_hash="k", state=state, mode=mode, language="en", reminder_count=0, next_reminder_at=past))
        if replied:
            db.add(Message(conversation_id=cid, sender="customer", text="hi", sanitized_text="hi"))

    add_case("AWB-DUE", "c_due", "OUTREACH_SENT")
    add_case("AWB-OPT", "c_opt", "OUTREACH_SENT", opt_out=True)
    add_case("AWB-CLOSED", "c_closed", "CLOSED_POLITELY")
    add_case("AWB-SUP", "c_sup", "SUPERSEDED")
    add_case("AWB-HUMAN", "c_human", "HUMAN_TAKEOVER", mode="human")
    add_case("AWB-REPLIED", "c_replied", "OUTREACH_SENT", replied=True)
    db.commit()

    # First sweep sends exactly ONE reminder (only for c_due)
    sent1 = asyncio.run(run_reminder_sweep(db, now=now))
    assert sent1 == 1

    due_conv = db.query(Conversation).filter_by(id="c_due").first()
    assert due_conv.reminder_count == 1
    assert due_conv.state == "REMINDER_SENT"
    assert due_conv.next_reminder_at is None
    assert db.query(Message).filter_by(conversation_id="c_due", sender="bot").count() == 1
    assert db.query(TimelineEvent).filter_by(conversation_id="c_due", event_type="reminder_sent").count() == 1

    # Second sweep must send zero additional reminders
    sent2 = asyncio.run(run_reminder_sweep(db, now=now + timedelta(minutes=30)))
    assert sent2 == 0

    for skipped_cid in ("c_opt", "c_closed", "c_sup", "c_human", "c_replied"):
        c = db.query(Conversation).filter_by(id=skipped_cid).first()
        assert c.reminder_count == 0
        assert db.query(Message).filter_by(conversation_id=skipped_cid, sender="bot").count() == 0


def test_ndr_polling_reads_all_pages_caps_new_and_never_restarts():
    assert settings.enable_ndr_polling is False

    Session = _make_db()
    db = Session()

    def make_ndr(idx: int):
        return {
            "ndr_id": f"NDR-P-{idx}",
            "awb": f"DLV-P-{idx}",
            "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "cod_amount": 500,
            "customer": {"name": f"User{idx}", "phone": "9876543210", "preferred_language": "en"},
            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400013"},
        }

    pages = {
        1: {"data": [make_ndr(1), make_ndr(2)], "next_page": 2},
        2: {"data": [make_ndr(3), make_ndr(4)], "next_page": None},
    }
    client = _mock_tms(pages)

    # Pre-seed AWB 1 so polling must skip it and never restart it
    db.add(Shipment(awb="DLV-P-1", ndr_id="NDR-P-1", tenant_key_hash=client.key_hash, brand="boAt", reason_code="CUSTOMER_NOT_REACHABLE"))
    db.add(Conversation(id="c_existing", awb="DLV-P-1", tenant_key_hash=client.key_hash, state="OUTREACH_SENT"))
    db.commit()

    # Cap 2 new conversations per cycle -> starts DLV-P-2 and DLV-P-3 (skipping DLV-P-1)
    started1 = asyncio.run(run_ndr_poll_cycle(db, tms_client=client, max_per_cycle=2))
    assert started1 == 2
    assert db.query(Conversation).filter_by(awb="DLV-P-1").count() == 1
    assert db.query(Conversation).filter_by(awb="DLV-P-2").count() == 1
    assert db.query(Conversation).filter_by(awb="DLV-P-3").count() == 1
    assert db.query(Conversation).filter_by(awb="DLV-P-4").count() == 0

    # Next cycle starts only DLV-P-4 and does not restart 1..3
    started2 = asyncio.run(run_ndr_poll_cycle(db, tms_client=client, max_per_cycle=2))
    assert started2 == 1
    assert db.query(Conversation).count() == 4


def test_kpis_includes_avg_resolve_minutes():
    Session = _make_db()
    db = Session()
    t0 = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)

    # Empty DB -> avg_resolve_minutes is None
    assert get_kpis(db)["avg_resolve_minutes"] is None

    db.add(Shipment(awb="A1", ndr_id="N1", tenant_key_hash="k", brand="boAt", reason_code="CUSTOMER_NOT_REACHABLE"))
    db.add(Shipment(awb="A2", ndr_id="N2", tenant_key_hash="k", brand="boAt", reason_code="CUSTOMER_NOT_REACHABLE"))
    db.add(Shipment(awb="A3", ndr_id="N3", tenant_key_hash="k", brand="boAt", reason_code="CUSTOMER_NOT_REACHABLE"))
    # Resolved in 10 mins and 20 mins -> avg 15.0 mins
    db.add(Conversation(id="c1", awb="A1", tenant_key_hash="k", state="RESOLVED", final_action="reattempt", created_at=t0, resolved_at=t0 + timedelta(minutes=10)))
    db.add(Conversation(id="c2", awb="A2", tenant_key_hash="k", state="RESOLVED", final_action="prepaid", created_at=t0, resolved_at=t0 + timedelta(minutes=20)))
    # Non-resolved / opted-out must not skew avg resolve time
    db.add(Conversation(id="c3", awb="A3", tenant_key_hash="k", state="OPTED_OUT", final_action="opt_out", created_at=t0, resolved_at=t0 + timedelta(minutes=120)))
    db.commit()

    kpis = get_kpis(db)
    assert kpis["avg_resolve_minutes"] == 15.0


@pytest.mark.parametrize(
    "lang,sunday_expected,window_expected",
    [
        ("en", ("Mon, 28 Dec", "Sundays"), ("Wed, 30 Dec", "someone else")),
        ("hinglish", ("Mon, 28 Dec", "Sunday"), ("Wed, 30 Dec", "koi aur")),
        ("hi", ("Mon, 28 Dec", "रविवार"), ("Wed, 30 Dec", "कोई और")),
        ("ta", ("Mon, 28 Dec", "ஞாயிற்றுக்கிழமை"), ("Wed, 30 Dec", "வேறு யாராவது")),
    ],
)
def test_localized_invalid_reattempt_date_replies(monkeypatch, lang, sunday_expected, window_expected):
    # Anchor on Saturday 2026-12-26 -> Sunday is 2026-12-27 (suggests Mon, 28 Dec),
    # and latest valid date (+3) is Tue, 29 Dec... wait: anchor on Sunday 2026-12-27 -> latest (+3) is Wed, 30 Dec!
    # For Sunday test, pass requested_date="2026-12-27" with today=2026-12-26 -> suggested Mon, 28 Dec.
    Session = _make_db()
    db = Session()
    client = _mock_tms()

    start = asyncio.run(start_conversation(db, awb="DLV-BG-1", tms_client=client))
    conv_id = start["conversation_id"]
    conv = db.query(Conversation).filter_by(id=conv_id).first()
    conv.language = lang
    db.commit()

    # 1. Sunday without slot on Sat 2026-12-26 -> suggests Mon, 28 Dec in target language
    monkeypatch.setattr(dates_mod, "today_ist", lambda now=None: date(2026, 12, 26))
    monkeypatch.setattr(orchestrator, "today_ist", lambda now=None: date(2026, 12, 26))

    async def sunday_llm(**_kwargs):
        return LlmTurnOutput(detected_language=lang, intent="reattempt", slots=ExtractedSlots(date="2026-12-27"))

    monkeypatch.setattr(orchestrator, "analyze_customer_turn", sunday_llm)
    res_sun = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="sunday", tms_client=client))
    sun_text = res_sun["messages"][0]["text"]
    for token in sunday_expected:
        assert token in sun_text

    # 2. Out-of-window on Sun 2026-12-27 -> latest valid date is Wed, 30 Dec; asks about recipient or alternate address
    monkeypatch.setattr(dates_mod, "today_ist", lambda now=None: date(2026, 12, 27))
    monkeypatch.setattr(orchestrator, "today_ist", lambda now=None: date(2026, 12, 27))

    async def out_of_window_llm(**_kwargs):
        return LlmTurnOutput(detected_language=lang, intent="reattempt", slots=ExtractedSlots(day_offset=5))

    monkeypatch.setattr(orchestrator, "analyze_customer_turn", out_of_window_llm)
    res_oow = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="next week", tms_client=client))
    oow_text = res_oow["messages"][0]["text"]
    for token in window_expected:
        assert token in oow_text
