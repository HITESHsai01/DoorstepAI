import asyncio
from datetime import date, datetime, timedelta, timezone
import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent import dates as dates_mod
from app.agent import orchestrator
from app.agent.llm import _heuristic_fallback
from app.agent.orchestrator import get_conversation_lock, handle_customer_turn, start_conversation
from app.api import eval_routes
from app.api.ops_routes import TakeoverRequest, get_kpis, release_conversation, require_ops_auth, takeover_conversation
from app.config import settings
from app.db import Base, get_db
from app.main import app
from app.models import Conversation, Message, Shipment
from app.schemas import ExtractedSlots, LlmTurnOutput
from app.tms.client import TmsClient


def _make_db_factory(*, shared: bool = False):
    if shared:
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    else:
        engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _mock_tms(writes: list):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDR-REV-1",
                            "awb": "DLV-REV-1",
                            "brand": "boAt",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "courier_remark": "Phone switched off",
                            "attempt_no": 1,
                            "cod_amount": 799,
                            "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "en"},
                            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400013"},
                        }
                    ]
                },
            )
        if request.method == "POST":
            writes.append((request.url.path, request.headers.get("Idempotency-Key")))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    return TmsClient(api_key="eval_key", base_url="https://mock.tms", transport=httpx.MockTransport(handler))


def test_draft_date_cleared_when_day_offset_zero(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    # Freeze today_ist to Saturday 2026-12-26 so +0 (Sat) and +2 (Mon) are both valid.
    monkeypatch.setattr(dates_mod, "today_ist", lambda now=None: date(2026, 12, 26))

    Session = _make_db_factory()
    db = Session()
    writes = []
    client = _mock_tms(writes)

    start = asyncio.run(start_conversation(db, awb="DLV-REV-1", tms_client=client))
    conv_id = start["conversation_id"]

    # Turn 1: pick day after tomorrow (+2 -> 2026-12-28) without a slot -> saved in draft
    t1 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="day after", tms_client=client))
    assert "2026-12-28" in t1["messages"][0]["text"]

    # Turn 2: change mind to "today morning" (day_offset=0, date=None) -> must override draft date
    t2 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="today morning", tms_client=client))
    assert "2026-12-26" in t2["messages"][0]["text"]
    conv = db.query(Conversation).filter_by(id=conv_id).first()
    assert conv.state == "AWAITING_CONFIRMATION"
    assert conv.draft_outcome_json["payload"]["date"] == "2026-12-26"
    assert conv.draft_outcome_json["payload"]["slot"] == "morning"


def test_draft_date_reused_when_both_date_and_offset_are_none(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    monkeypatch.setattr(dates_mod, "today_ist", lambda now=None: date(2026, 12, 26))

    Session = _make_db_factory()
    db = Session()
    writes = []
    client = _mock_tms(writes)

    start = asyncio.run(start_conversation(db, awb="DLV-REV-1", tms_client=client))
    conv_id = start["conversation_id"]

    # Turn 1: choose +2 -> 2026-12-28 without slot
    asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="day after", tms_client=client))

    # Turn 2: provide only slot -> both date and day_offset are None, so draft date is reused
    t2 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="evening", tms_client=client))
    assert "2026-12-28" in t2["messages"][0]["text"]
    conv = db.query(Conversation).filter_by(id=conv_id).first()
    assert conv.state == "AWAITING_CONFIRMATION"
    assert conv.draft_outcome_json["payload"]["date"] == "2026-12-28"
    assert conv.draft_outcome_json["payload"]["slot"] == "evening"


def test_stop_fires_during_human_takeover(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    Session = _make_db_factory()
    db = Session()
    writes = []
    client = _mock_tms(writes)

    start = asyncio.run(start_conversation(db, awb="DLV-REV-1", tms_client=client))
    conv_id = start["conversation_id"]

    asyncio.run(takeover_conversation(conv_id, TakeoverRequest(agent_name="Ops1"), db))
    conv = db.query(Conversation).filter_by(id=conv_id).first()
    assert conv.mode == "human"
    assert conv.state == "HUMAN_TAKEOVER"

    # STOP must still opt out even while in human takeover
    res = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="STOP", tms_client=client))
    assert len(res["messages"]) == 1
    assert "opt" in res["messages"][0]["text"].lower()
    assert len(writes) == 1
    assert writes[0][0] == "/v1/shipments/DLV-REV-1/opt-out"

    db.refresh(conv)
    shipment = db.query(Shipment).filter_by(awb="DLV-REV-1").first()
    assert shipment.opt_out is True
    assert conv.state == "OPTED_OUT"

    # Subsequent messages remain silently blocked
    after = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="hello?", tms_client=client))
    assert after["messages"] == []


def test_inflight_takeover_prevents_bot_reply_and_mutation(monkeypatch):
    Session = _make_db_factory(shared=True)
    db_setup = Session()
    writes = []
    client = _mock_tms(writes)

    start = asyncio.run(start_conversation(db_setup, awb="DLV-REV-1", tms_client=client))
    conv_id = start["conversation_id"]
    db_setup.close()

    async def scenario():
        llm_started = asyncio.Event()
        allow_llm_finish = asyncio.Event()

        async def slow_llm(**_kwargs):
            llm_started.set()
            await allow_llm_finish.wait()
            return LlmTurnOutput(
                detected_language="en",
                intent="reattempt",
                slots=ExtractedSlots(day_offset=2, slot="morning"),
                reply_text="Sure!",
                token_in=100,
                token_out=50,
                cost_inr=0.01,
            )

        monkeypatch.setattr(orchestrator, "analyze_customer_turn", slow_llm)

        db_turn = Session()
        db_ops = Session()
        try:
            turn_task = asyncio.create_task(
                handle_customer_turn(db_turn, conversation_id=conv_id, text="deliver day after morning", tms_client=client)
            )
            await llm_started.wait()

            # Human ops takes over while LLM call is in flight
            await takeover_conversation(conv_id, TakeoverRequest(agent_name="OpsLead"), db_ops)
            allow_llm_finish.set()

            res = await turn_task
            assert res == {"messages": []}

            db_verify = Session()
            try:
                conv = db_verify.query(Conversation).filter_by(id=conv_id).first()
                assert conv.mode == "human"
                assert conv.state == "HUMAN_TAKEOVER"
                assert conv.token_in == 0
                assert conv.token_out == 0
                assert conv.draft_outcome_json == {"_pre_takeover_state": "OUTREACH_SENT"}
                bot_msgs = db_verify.query(Message).filter_by(conversation_id=conv_id, sender="bot").all()
                # Only the initial opener exists; the in-flight turn must not send a bot reply
                assert len(bot_msgs) == 1
            finally:
                db_verify.close()
        finally:
            db_turn.close()
            db_ops.close()

    asyncio.run(scenario())


def test_conversation_lock_safe_across_event_loops():
    async def contend(conv_id: str):
        lock = get_conversation_lock(conv_id)

        async def holder():
            async with lock:
                await asyncio.sleep(0.01)

        async def waiter():
            await asyncio.sleep(0.002)
            async with lock:
                return True

        _, waited = await asyncio.gather(holder(), waiter())
        assert waited is True

    # Two separate event loops contending on the same conversation_id must not raise RuntimeError
    asyncio.run(contend("conv_cross_loop"))
    asyncio.run(contend("conv_cross_loop"))


def test_takeover_and_release_preserves_state_and_draft():
    Session = _make_db_factory()
    db = Session()
    db.add(Shipment(awb="AWB-ST", ndr_id="NDR-ST", tenant_key_hash="h", brand="boAt", reason_code="COD_NOT_READY"))
    db.flush()
    db.add(
        Conversation(
            id="conv_state_1",
            awb="AWB-ST",
            tenant_key_hash="h",
            state="AWAITING_CONFIRMATION",
            draft_outcome_json={"action": "prepaid", "payload": {"mode": "prepaid"}},
        )
    )
    db.commit()

    asyncio.run(takeover_conversation("conv_state_1", TakeoverRequest(agent_name="A1"), db))
    conv = db.query(Conversation).filter_by(id="conv_state_1").first()
    assert conv.mode == "human"
    assert conv.state == "HUMAN_TAKEOVER"
    assert conv.draft_outcome_json["_pre_takeover_state"] == "AWAITING_CONFIRMATION"

    # Re-taking over while already in HUMAN_TAKEOVER must not overwrite _pre_takeover_state
    asyncio.run(takeover_conversation("conv_state_1", TakeoverRequest(agent_name="A2"), db))
    db.refresh(conv)
    assert conv.draft_outcome_json["_pre_takeover_state"] == "AWAITING_CONFIRMATION"

    asyncio.run(release_conversation("conv_state_1", db))
    db.refresh(conv)
    assert conv.mode == "bot"
    assert conv.assigned_agent is None
    assert conv.state == "AWAITING_CONFIRMATION"
    assert conv.draft_outcome_json == {"action": "prepaid", "payload": {"mode": "prepaid"}}


def test_kpis_deduplicate_by_latest_awb():
    Session = _make_db_factory()
    db = Session()
    for idx in range(1, 4):
        db.add(
            Shipment(
                awb=f"AWB-KPI-{idx}",
                ndr_id=f"NDR-KPI-{idx}",
                tenant_key_hash="h",
                brand="boAt",
                reason_code="CUSTOMER_NOT_REACHABLE",
            )
        )
    db.flush()

    t0 = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
    # AWB-KPI-1 has two conversations; only the latest (reattempt) should count for status KPIs
    db.add(Conversation(id="c1_old", awb="AWB-KPI-1", tenant_key_hash="h", state="COLLECTING", llm_cost_inr=0.01, created_at=t0))
    db.add(
        Conversation(
            id="c1_new",
            awb="AWB-KPI-1",
            tenant_key_hash="h",
            state="RESOLVED",
            final_action="reattempt",
            llm_cost_inr=0.02,
            created_at=t0 + timedelta(minutes=5),
        )
    )
    db.add(
        Conversation(
            id="c2",
            awb="AWB-KPI-2",
            tenant_key_hash="h",
            state="OPTED_OUT",
            final_action="opt_out",
            llm_cost_inr=0.005,
            created_at=t0 + timedelta(minutes=1),
        )
    )
    db.add(
        Conversation(
            id="c3",
            awb="AWB-KPI-3",
            tenant_key_hash="h",
            state="RESOLVED",
            final_action="rto",
            llm_cost_inr=0.005,
            created_at=t0 + timedelta(minutes=2),
        )
    )
    db.commit()

    kpis = get_kpis(db)
    assert kpis["total_contacted"] == 3
    assert kpis["rescued_count"] == 1
    assert kpis["rto_count"] == 1
    assert kpis["opted_out_count"] == 1
    assert kpis["escalated_count"] == 0
    assert kpis["cost_per_rescued_inr"] == 0.04


def test_ops_auth_manual_reply_guardrail_and_eval_hooks(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    Session = _make_db_factory(shared=True)
    db_seed = Session()
    db_seed.add(Shipment(awb="DLV-API-1", ndr_id="NDR-API-1", tenant_key_hash="h", brand="boAt", reason_code="CUSTOMER_NOT_REACHABLE"))
    db_seed.flush()
    db_seed.add(Conversation(id="conv_api_1", awb="DLV-API-1", tenant_key_hash="h", state="COLLECTING"))
    db_seed.commit()
    db_seed.close()

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        # 1. Unset ops_api_key -> local demo mode allows access without header
        monkeypatch.setattr(settings, "ops_api_key", "")
        assert client.get("/api/ops/kpis").status_code == 200

        # 2. Non-empty ops_api_key -> enforces X-Ops-Key
        monkeypatch.setattr(settings, "ops_api_key", "secret-ops-123")
        assert client.get("/api/ops/kpis").status_code == 401
        assert client.get("/api/ops/kpis", headers={"X-Ops-Key": "wrong"}).status_code == 401
        with pytest.raises(HTTPException) as exc_info:
            require_ops_auth(x_ops_key="wrong-\u00e9")
        assert exc_info.value.status_code == 401
        assert client.get("/api/ops/kpis", headers={"X-Ops-Key": "secret-ops-123"}).status_code == 200

        # 3. Manual ops reply blocks forbidden promises with 400
        bad = client.post(
            "/api/ops/conversations/conv_api_1/reply",
            json={"text": "We will give you 20% off and free delivery!", "agent_name": "Ops"},
            headers={"X-Ops-Key": "secret-ops-123"},
        )
        assert bad.status_code == 400
        assert bad.json()["detail"] == "Manual reply blocked: cannot promise refunds, discounts, or free delivery."

        good = client.post(
            "/api/ops/conversations/conv_api_1/reply",
            json={"text": "Rider will arrive between 2 PM and 5 PM.", "agent_name": "Ops"},
            headers={"X-Ops-Key": "secret-ops-123"},
        )
        assert good.status_code == 200

        # 4. /api/eval/* remains unaffected by ops_api_key
        writes = []
        mock_tms = _mock_tms(writes)
        monkeypatch.setattr(eval_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
        monkeypatch.setattr(orchestrator, "get_tms_client", lambda *_a, **_kw: mock_tms)

        ev_start = client.post("/api/eval/conversations", json={"awb": "DLV-REV-1", "tms_api_key": "k1"})
        assert ev_start.status_code == 200
        ev_cid = ev_start.json()["conversation_id"]
        ev_msg = client.post(f"/api/eval/conversations/{ev_cid}/messages", json={"text": "STOP"})
        assert ev_msg.status_code == 200
        assert len(writes) == 1
    finally:
        app.dependency_overrides.clear()


def test_tamil_anytime_regex_does_not_match_bare_when():
    # "எப்போது" alone means "when?" and must NOT pick a random slot
    res_when = _heuristic_fallback("எப்போது டெலிவரி?", "COLLECTING", "ta")
    assert res_when.slots.slot is None

    res_when_tmrw = _heuristic_fallback("நாளை எப்போது?", "COLLECTING", "ta")
    assert res_when_tmrw.slots.day_offset == 1
    assert res_when_tmrw.slots.slot is None

    for phrase in ("எப்போது வேண்டுமானாலும்", "எப்போதும்", "எந்த நேரமும்"):
        res_any = _heuristic_fallback(phrase, "COLLECTING", "ta")
        assert res_any.intent == "reattempt"
        assert res_any.slots.slot in ("morning", "afternoon", "evening")


def test_chat_token_ownership_and_fail_closed_in_production(monkeypatch):
    from app.api import chat_routes

    monkeypatch.setenv("EVAL_OFFLINE", "1")
    Session = _make_db_factory(shared=True)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    writes = []
    mock_tms = _mock_tms(writes)
    monkeypatch.setattr(chat_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
    monkeypatch.setattr(eval_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
    monkeypatch.setattr(orchestrator, "get_tms_client", lambda *_a, **_kw: mock_tms)

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)

        # Start chat in development -> receives signed chat_token
        started = client.post("/api/chat/start", json={"awb": "DLV-REV-1"})
        assert started.status_code == 200
        body = started.json()
        cid = body["conversation_id"]
        token = body["chat_token"]
        assert token

        # Missing or wrong token must be rejected on read and write
        assert client.get(f"/api/chat/{cid}/messages").status_code == 401
        assert client.post(f"/api/chat/{cid}/messages", json={"text": "hi"}).status_code == 401
        assert client.get(f"/api/chat/{cid}/messages", headers={"X-Chat-Token": "forged"}).status_code == 403
        assert client.post(f"/api/chat/{cid}/messages", json={"text": "hi"}, headers={"X-Chat-Token": "forged"}).status_code == 403

        # Valid token succeeds
        assert client.get(f"/api/chat/{cid}/messages", headers={"X-Chat-Token": token}).status_code == 200
        assert client.post(
            f"/api/chat/{cid}/messages",
            json={"text": "deliver tomorrow morning"},
            headers={"X-Chat-Token": token},
        ).status_code == 200

        # Eval-created conversation cannot be accessed via /api/chat/* without a chat token
        ev = client.post("/api/eval/conversations", json={"awb": "DLV-REV-1", "tms_api_key": "eval_key"})
        assert ev.status_code == 200
        ev_cid = ev.json()["conversation_id"]
        assert client.get(f"/api/chat/{ev_cid}/messages").status_code == 401
        assert client.get(f"/api/chat/{ev_cid}/messages", headers={"X-Chat-Token": token}).status_code == 403

        # Production fail-closed check when keys are unset
        monkeypatch.setattr(settings, "app_env", "production")
        monkeypatch.setattr(settings, "allow_unauthenticated_ops", False)
        monkeypatch.setattr(settings, "allow_open_ops_demo", False)
        monkeypatch.setattr(settings, "allow_open_chat_demo", False)
        monkeypatch.setattr(settings, "ops_api_key", "")
        monkeypatch.setattr(settings, "chat_api_key", "")
        assert client.get("/api/ops/kpis").status_code == 503
        assert client.post("/api/chat/start", json={"awb": "DLV-REV-1"}).status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_open_chat_demo_auth_and_rate_limit(monkeypatch):
    import time
    from app.api import chat_routes

    monkeypatch.setenv("EVAL_OFFLINE", "1")
    Session = _make_db_factory(shared=True)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    base_t = time.monotonic() + 10.0
    fake_now = [base_t]
    monkeypatch.setattr(chat_routes.time, "monotonic", lambda: fake_now[0])
    chat_routes._open_chat_start_timestamps.clear()

    writes = []
    mock_tms = _mock_tms(writes)
    monkeypatch.setattr(chat_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
    monkeypatch.setattr(orchestrator, "get_tms_client", lambda *_a, **_kw: mock_tms)

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        monkeypatch.setattr(settings, "app_env", "production")
        monkeypatch.setattr(settings, "chat_api_key", "")

        # 1. Production with flag off -> 401
        monkeypatch.setattr(settings, "allow_open_chat_demo", False)
        blocked = client.post("/api/chat/start", json={"awb": "DLV-REV-1"})
        assert blocked.status_code == 401
        assert blocked.json()["detail"] == "Chat API key is required outside development."

        # 2. Production with flag on -> allows up to 5 requests/min without X-Chat-Key
        monkeypatch.setattr(settings, "allow_open_chat_demo", True)
        for _ in range(5):
            ok = client.post("/api/chat/start", json={"awb": "DLV-REV-1"})
            assert ok.status_code == 200
            assert ok.json()["chat_token"]
            fake_now[0] += 1.0

        # 3. 6th start within a minute -> 429 with clear message
        limited = client.post("/api/chat/start", json={"awb": "DLV-REV-1"})
        assert limited.status_code == 429
        assert "5 chat starts per minute" in limited.json()["detail"]

        # 4. After window expires (>60s from first call) -> succeeds again (even if chat_api_key is configured)
        fake_now[0] = base_t + 61.0
        monkeypatch.setattr(settings, "chat_api_key", "chat-secret-1")
        recovered = client.post("/api/chat/start", json={"awb": "DLV-REV-1"})
        assert recovered.status_code == 200

        # 5. Flag off + chat_api_key set -> enforces X-Chat-Key
        monkeypatch.setattr(settings, "allow_open_chat_demo", False)
        assert client.post("/api/chat/start", json={"awb": "DLV-REV-1"}).status_code == 401
        assert (
            client.post("/api/chat/start", json={"awb": "DLV-REV-1"}, headers={"X-Chat-Key": "chat-secret-1"}).status_code
            == 200
        )
    finally:
        chat_routes._open_chat_start_timestamps.clear()
        app.dependency_overrides.clear()


def test_starting_second_chat_retires_prior_active_and_taken_over_thread(monkeypatch):
    from app.api import chat_routes

    monkeypatch.setenv("EVAL_OFFLINE", "1")
    Session = _make_db_factory(shared=True)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    writes = []
    mock_tms = _mock_tms(writes)
    monkeypatch.setattr(chat_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
    monkeypatch.setattr(orchestrator, "get_tms_client", lambda *_a, **_kw: mock_tms)

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)

        s1 = client.post("/api/chat/start", json={"awb": "DLV-REV-1"}).json()
        cid1, tok1 = s1["conversation_id"], s1["chat_token"]

        # Ops takes over conv 1
        assert client.post(f"/api/ops/conversations/{cid1}/takeover", json={"agent_name": "Ops1"}).status_code == 200

        # Starting a second chat for the same AWB retires conv 1 cleanly
        s2 = client.post("/api/chat/start", json={"awb": "DLV-REV-1"}).json()
        cid2 = s2["conversation_id"]
        assert cid2 != cid1

        db = Session()
        try:
            c1 = db.query(Conversation).filter_by(id=cid1).first()
            c2 = db.query(Conversation).filter_by(id=cid2).first()
            assert c1.state == "SUPERSEDED"
            assert c1.mode == "bot"
            assert c1.assigned_agent is None
            assert c2.state == "OUTREACH_SENT"
        finally:
            db.close()

        # Both customer writes and ops mutations on superseded conv 1 are blocked with 409
        assert client.post(
            f"/api/chat/{cid1}/messages",
            json={"text": "hello?"},
            headers={"X-Chat-Token": tok1},
        ).status_code == 409
        assert client.post(
            f"/api/ops/conversations/{cid1}/reply",
            json={"text": "hello", "agent_name": "Ops1"},
        ).status_code == 409
        assert client.post(f"/api/ops/conversations/{cid1}/release").status_code == 409

        detail = client.get("/api/ops/shipments/DLV-REV-1").json()
        assert detail["conversation"]["id"] == cid2
    finally:
        app.dependency_overrides.clear()


def test_conversation_preserves_bound_tms_credential_on_turn(monkeypatch):
    from app.tms import client as tms_client_mod

    monkeypatch.setenv("EVAL_OFFLINE", "1")
    Session = _make_db_factory()
    db = Session()

    default_writes = []
    eval_writes = []

    def make_client(key: str, sink: list):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/ndr":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "ndr_id": "NDR-TEN-1",
                                "awb": "DLV-TEN-1",
                                "brand": "boAt",
                                "reason_code": "CUSTOMER_NOT_REACHABLE",
                                "cod_amount": 500,
                                "customer": {"name": "Neha", "phone": "9876543210", "preferred_language": "en"},
                                "address": {"line1": "10 Park St", "city": "Mumbai", "pincode": "400001"},
                            }
                        ]
                    },
                )
            if request.method == "POST":
                sink.append((key, request.url.path))
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(404)

        return TmsClient(api_key=key, base_url="https://mock.tms", transport=httpx.MockTransport(handler))

    orig_clients = dict(tms_client_mod._CLIENTS)
    try:
        tms_client_mod._CLIENTS.clear()
        default_client = make_client("default_key_abc", default_writes)
        eval_client = make_client("eval_key_xyz", eval_writes)
        tms_client_mod._CLIENTS[default_client.key_hash] = default_client
        tms_client_mod._CLIENTS[eval_client.key_hash] = eval_client

        monkeypatch.setattr(settings, "tms_api_key", "default_key_abc")

        start = asyncio.run(start_conversation(db, awb="DLV-TEN-1", tms_api_key="eval_key_xyz"))
        cid = start["conversation_id"]

        # Calling handle_customer_turn without explicit tms_client must still use eval_key_xyz, not default_key_abc
        asyncio.run(handle_customer_turn(db, conversation_id=cid, text="STOP"))
        assert eval_writes == [("eval_key_xyz", "/v1/shipments/DLV-TEN-1/opt-out")]
        assert default_writes == []

        # If bound client is missing and default key belongs to another tenant, refuse to fall back
        orchestrator._CLIENT_BY_CONV.pop(cid, None)
        tms_client_mod._CLIENTS.pop(eval_client.key_hash, None)
        with pytest.raises(PermissionError):
            asyncio.run(handle_customer_turn(db, conversation_id=cid, text="hello"))
    finally:
        tms_client_mod._CLIENTS.clear()
        tms_client_mod._CLIENTS.update(orig_clients)


def test_draft_date_reused_from_payload_after_confirmation_prompt(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    monkeypatch.setattr(dates_mod, "today_ist", lambda now=None: date(2026, 12, 26))

    Session = _make_db_factory()
    db = Session()
    writes = []
    client = _mock_tms(writes)

    start = asyncio.run(start_conversation(db, awb="DLV-REV-1", tms_client=client))
    conv_id = start["conversation_id"]

    # Turn 1: choose +2 -> 2026-12-28 with morning slot -> moves to AWAITING_CONFIRMATION with payload.date
    t1 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="day after morning", tms_client=client))
    assert "2026-12-28" in t1["messages"][0]["text"]
    conv = db.query(Conversation).filter_by(id=conv_id).first()
    assert conv.state == "AWAITING_CONFIRMATION"
    assert conv.draft_outcome_json["payload"]["date"] == "2026-12-28"

    # Turn 2: change slot only ("evening") -> must reuse payload["date"] instead of rejecting as missing_date
    t2 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="evening", tms_client=client))
    assert "2026-12-28" in t2["messages"][0]["text"]
    assert "evening" in t2["messages"][0]["text"].lower()
    db.refresh(conv)
    assert conv.state == "AWAITING_CONFIRMATION"
    assert conv.draft_outcome_json["payload"]["date"] == "2026-12-28"
    assert conv.draft_outcome_json["payload"]["slot"] == "evening"


def test_require_ops_auth_fail_closed_and_demo_override(monkeypatch):
    monkeypatch.setattr(settings, "ops_api_key", "")
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "allow_unauthenticated_ops", False)
    monkeypatch.setattr(settings, "allow_open_ops_demo", False)

    with pytest.raises(HTTPException) as exc_info:
        require_ops_auth(x_ops_key=None)
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == "Operations API is misconfigured: OPS_API_KEY is required."

    # Explicitly allowing open ops demo (or unauthenticated ops) overrides fail-closed check
    monkeypatch.setattr(settings, "allow_open_ops_demo", True)
    require_ops_auth(x_ops_key=None)
    monkeypatch.setattr(settings, "allow_open_ops_demo", False)

    monkeypatch.setattr(settings, "allow_unauthenticated_ops", True)
    require_ops_auth(x_ops_key=None)

    # Local/demo environments allow unset ops_api_key when demo overrides are False
    monkeypatch.setattr(settings, "allow_unauthenticated_ops", False)
    for dev_env in ("development", "local", "test"):
        monkeypatch.setattr(settings, "app_env", dev_env)
        require_ops_auth(x_ops_key=None)

    monkeypatch.setattr(settings, "app_env", "staging")
    with pytest.raises(HTTPException) as exc_staging:
        require_ops_auth(x_ops_key=None)
    assert exc_staging.value.status_code == 503
    assert exc_staging.value.detail == "Operations API is misconfigured: OPS_API_KEY is required."


def test_opt_out_persists_locally_even_when_tms_write_fails(monkeypatch):
    from app.api.ops_routes import OpsReplyRequest, ops_manual_reply, ops_trigger_voice
    from app.models import TimelineEvent, WriteOutbox

    monkeypatch.setenv("EVAL_OFFLINE", "1")
    Session = _make_db_factory()
    db = Session()

    def failing_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDR-FAIL-OPT",
                            "awb": "DLV-FAIL-OPT",
                            "brand": "boAt",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "cod_amount": 799,
                            "customer": {"name": "Riya", "phone": "9876543210", "preferred_language": "en"},
                            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400013"},
                        }
                    ]
                },
            )
        if request.method == "POST" and request.url.path == "/v1/shipments/DLV-FAIL-OPT/opt-out":
            return httpx.Response(400, json={"error": "upstream opt-out failure"})
        return httpx.Response(404)

    client = TmsClient(
        api_key="eval_key",
        base_url="https://mock.tms",
        base_backoff=0.01,
        transport=httpx.MockTransport(failing_handler),
    )

    start = asyncio.run(start_conversation(db, awb="DLV-FAIL-OPT", tms_client=client))
    conv_id = start["conversation_id"]

    # Even during human takeover + failing TMS /opt-out, STOP must still persist local opt-out
    asyncio.run(takeover_conversation(conv_id, TakeoverRequest(agent_name="Ops1"), db))
    res = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="STOP", tms_client=client))
    assert len(res["messages"]) == 1
    assert "opted out" in res["messages"][0]["text"].lower()

    shipment = db.query(Shipment).filter_by(awb="DLV-FAIL-OPT").first()
    conv = db.query(Conversation).filter_by(id=conv_id).first()
    assert shipment.opt_out is True
    assert shipment.status == "OPTED_OUT"
    assert conv.state == "OPTED_OUT"
    assert conv.final_action == "opt_out"
    assert conv.resolved_at is not None

    # Failed WriteOutbox entry is retained for reconciliation
    outbox = db.query(WriteOutbox).filter_by(awb="DLV-FAIL-OPT", action_type="opt_out").first()
    assert outbox is not None
    assert outbox.status == "failed"

    events = [e.event_type for e in db.query(TimelineEvent).filter_by(awb="DLV-FAIL-OPT").all()]
    assert "opt_out_remote_failed" in events
    assert "opt_out" in events

    # Subsequent customer messages, manual ops replies, and voice fallback are all blocked
    follow_up = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="hello?", tms_client=client))
    assert follow_up == {"messages": []}

    with pytest.raises(HTTPException) as reply_exc:
        ops_manual_reply(conv_id, OpsReplyRequest(text="Checking in", agent_name="Ops1"), db)
    assert reply_exc.value.status_code == 403

    with pytest.raises(HTTPException) as voice_exc:
        ops_trigger_voice("DLV-FAIL-OPT", db)
    assert voice_exc.value.status_code == 403


def test_explicit_weekday_overrides_stale_draft_and_blocks_slot_hallucination(monkeypatch):
    from app.agent import llm as llm_mod

    monkeypatch.setattr(dates_mod, "today_ist", lambda now=None: date(2026, 12, 26))  # Saturday

    Session = _make_db_factory()
    db = Session()
    writes = []
    client = _mock_tms(writes)

    start = asyncio.run(start_conversation(db, awb="DLV-REV-1", tms_client=client))
    conv_id = start["conversation_id"]

    # 1. Mock LLM that wrongly guesses Tuesday 2026-12-29 AND hallucinates slot="morning"
    #    when customer only said "im sry i will get it by coming monday"
    async def hallucinating_llm(**_kwargs):
        return LlmTurnOutput(
            detected_language="en",
            intent="reattempt",
            slots=ExtractedSlots(date="2026-12-29", slot="morning"),
        )

    monkeypatch.setattr(orchestrator, "analyze_customer_turn", hallucinating_llm)
    t1 = asyncio.run(
        handle_customer_turn(
            db,
            conversation_id=conv_id,
            text="im sry i will get it by coming monday",
            tms_client=client,
        )
    )
    msg1 = t1["messages"][0]["text"]
    assert "Monday (2026-12-28)" in msg1
    assert "which time slot works best" in msg1.lower()

    conv = db.query(Conversation).filter_by(id=conv_id).first()
    assert conv.state == "COLLECTING"
    assert conv.draft_outcome_json == {"action": "reattempt", "date": "2026-12-28", "weekday": "Monday"}

    # 2. Seed draft with 2026-12-29 + afternoon (simulating an earlier confirmation prompt)
    #    and verify customer replying "i said monday" updates date to Monday 2026-12-28 in afternoon slot
    conv.state = "AWAITING_CONFIRMATION"
    conv.draft_outcome_json = {
        "action": "reattempt",
        "payload": {"date": "2026-12-29", "slot": "afternoon", "note": "Customer confirmed via chat"},
    }
    db.commit()

    # Even if LLM gets confused (returns unclear / wrong date / hallucinated morning slot),
    # deterministic weekday parser + draft slot preservation must resolve to Monday 2026-12-28 afternoon
    async def confused_llm(**_kwargs):
        return LlmTurnOutput(
            detected_language="en",
            intent="unclear",
            slots=ExtractedSlots(date="2026-12-29", slot="morning"),
        )

    monkeypatch.setattr(orchestrator, "analyze_customer_turn", confused_llm)
    t2 = asyncio.run(
        handle_customer_turn(
            db,
            conversation_id=conv_id,
            text="i said monday",
            tms_client=client,
        )
    )
    msg2 = t2["messages"][0]["text"]
    assert "Monday, 2026-12-28" in msg2
    assert "afternoon" in msg2.lower()

    db.refresh(conv)
    assert conv.state == "AWAITING_CONFIRMATION"
    assert conv.draft_outcome_json["payload"]["date"] == "2026-12-28"
    assert conv.draft_outcome_json["payload"]["slot"] == "afternoon"

    # 3. Verify analyze_customer_turn injects live IST calendar and slot=null rule
    captured = {}

    async def fake_gemini(user_prompt: str) -> LlmTurnOutput:
        captured["prompt"] = user_prompt
        return LlmTurnOutput(detected_language="en", intent="unclear", slots=ExtractedSlots())

    monkeypatch.delenv("EVAL_OFFLINE", raising=False)
    monkeypatch.setattr(settings, "gemini_api_key", "fake-key")
    monkeypatch.setattr(llm_mod, "_call_gemini", fake_gemini)
    asyncio.run(
        llm_mod.analyze_customer_turn(
            sanitized_text="coming monday",
            state="OUTREACH_SENT",
            current_language="en",
            brand="boAt",
            tone="warm",
            reason_code="CUSTOMER_NOT_REACHABLE",
            draft_outcome=None,
        )
    )
    assert "Today (IST): Saturday, 2026-12-26." in captured["prompt"]
    assert "2=Mon 2026-12-28" in captured["prompt"]
    assert '"slot": null' in llm_mod.SYSTEM_PROMPT


def test_gemini_retry_logging_and_groq_json_validate_fallback(monkeypatch, capsys):
    from app.agent import llm as llm_mod

    # 1. Verify _extract_json_object strips ```json fences & prose while keeping string braces intact
    fenced = (
        'Sure! Here is JSON:\n```json\n'
        '{"detected_language": "en", "intent": "reattempt", "slots": {}, "reply_text": "Note {ok}"}\n'
        '```\nDone.'
    )
    assert (
        llm_mod._extract_json_object(fenced)
        == '{"detected_language": "en", "intent": "reattempt", "slots": {}, "reply_text": "Note {ok}"}'
    )

    # 2. Verify Gemini timeout=20.0, 1 retry (~0.5s) on ReadTimeout, full repr logging,
    #    and Groq retry without response_format on 400 json_validate_failed
    sleep_delays = []

    async def fake_sleep(delay):
        sleep_delays.append(delay)

    monkeypatch.setattr(llm_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.delenv("EVAL_OFFLINE", raising=False)
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    monkeypatch.setattr(settings, "gemini_api_key", "fake-gemini")
    monkeypatch.setattr(settings, "groq_api_key", "fake-groq")

    gemini_calls = []
    groq_payloads = []

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.timeout = kwargs.get("timeout")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, json=None, headers=None):
            if "generativelanguage.googleapis.com" in url:
                gemini_calls.append((self.timeout, url))
                raise httpx.ReadTimeout("")
            groq_payloads.append(json)
            if len(groq_payloads) == 1:
                return httpx.Response(
                    400,
                    json={"error": {"message": "Failed to validate JSON", "code": "json_validate_failed"}},
                )
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": '```json\n{"detected_language": "en", "intent": "reattempt", "slots": {"day_offset": 2, "slot": "morning"}, "reply_text": "Confirmed?"}\n```'
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 25},
                },
            )

    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", FakeAsyncClient)

    res = asyncio.run(
        llm_mod.analyze_customer_turn(
            sanitized_text="monday morning",
            state="OUTREACH_SENT",
            current_language="en",
            brand="boAt",
            tone="warm",
            reason_code="CUSTOMER_NOT_REACHABLE",
            draft_outcome=None,
        )
    )
    out = capsys.readouterr().out
    assert "ReadTimeout: ReadTimeout('')" in out
    assert len(gemini_calls) == 2
    assert all(timeout == 20.0 for timeout, _ in gemini_calls)
    assert sleep_delays == [0.5]

    assert len(groq_payloads) == 2
    assert groq_payloads[0]["model"] == "llama-3.3-70b-versatile"
    assert groq_payloads[0]["max_tokens"] >= 512
    assert groq_payloads[0]["temperature"] == 0.1
    assert "Return only a valid JSON object" in groq_payloads[0]["messages"][0]["content"]
    assert groq_payloads[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in groq_payloads[1]
    assert groq_payloads[1]["model"] == "llama-3.3-70b-versatile"

    assert res.intent == "reattempt"
    assert res.slots.day_offset == 2
    assert res.slots.slot == "morning"

    # 3. Verify Gemini 503 retries once and succeeds; when both Gemini & Groq fail, secondary Groq + tier-3 heuristic run
    gemini_503_attempts = []
    groq_fallback_models = []

    class FakeRetryAndFallbackClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, json=None, headers=None):
            if "generativelanguage.googleapis.com" in url:
                gemini_503_attempts.append(url)
                if len(gemini_503_attempts) == 1:
                    return httpx.Response(503, text="Service Unavailable")
                return httpx.Response(
                    200,
                    json={
                        "candidates": [{"content": {"parts": [{"text": '{"detected_language": "en", "intent": "rto", "slots": {}, "reply_text": "Cancelled."}'}]}}],
                        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
                    },
                )
            groq_fallback_models.append(json["model"])
            return httpx.Response(429, text="rate limited")

    sleep_delays.clear()
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", FakeRetryAndFallbackClient)
    res_503 = asyncio.run(
        llm_mod.analyze_customer_turn(
            sanitized_text="cancel order",
            state="OUTREACH_SENT",
            current_language="en",
            brand="boAt",
            tone="warm",
            reason_code="CUSTOMER_NOT_REACHABLE",
            draft_outcome=None,
        )
    )
    assert len(gemini_503_attempts) == 2
    assert sleep_delays == [0.5]
    assert res_503.intent == "rto"

    async def fail_gemini(_prompt):
        raise RuntimeError("boom")

    monkeypatch.setattr(llm_mod, "_call_gemini", fail_gemini)
    res_tier3 = asyncio.run(
        llm_mod.analyze_customer_turn(
            sanitized_text="kal subah bhejo",
            state="OUTREACH_SENT",
            current_language="en",
            brand="boAt",
            tone="warm",
            reason_code="CUSTOMER_NOT_REACHABLE",
            draft_outcome=None,
        )
    )
    assert groq_fallback_models == ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]
    assert res_tier3.intent == "reattempt"
    assert res_tier3.slots.day_offset == 1
    assert res_tier3.slots.slot == "morning"
