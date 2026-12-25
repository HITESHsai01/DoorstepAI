import asyncio
import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import Shipment, TimelineEvent, WriteOutbox
from app.tms.client import TmsClient
from app.tms.outbox import execute_tms_write


def _make_test_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    db.add(
        Shipment(
            awb="DLVTEST001",
            ndr_id="NDRTEST001",
            tenant_key_hash="testhash",
            brand="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
        )
    )
    db.commit()
    return db


def test_retries_on_429_and_500():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.05"})
        if calls["count"] == 2:
            return httpx.Response(500, json={"error": "flaky tms"})
        return httpx.Response(200, json={"awb": "DLVTEST001", "status": "open"})

    client = TmsClient(
        api_key="test_key",
        base_url="https://mock.tms",
        base_backoff=0.02,
        transport=httpx.MockTransport(handler),
    )

    result = asyncio.run(client.get_shipment("DLVTEST001"))
    assert result["awb"] == "DLVTEST001"
    assert calls["count"] == 3


def test_lost_response_causes_zero_double_bookings():
    """Simulates TMS succeeding on attempt 1, dropping the response, then deduping attempt 2."""
    db = _make_test_db()
    server_bookings = []
    seen_keys: dict[str, dict] = {}
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        idem_key = request.headers.get("Idempotency-Key")
        assert idem_key is not None

        # TMS commits the booking ONLY if it hasn't seen this Idempotency-Key before
        if idem_key not in seen_keys:
            booking = {"booking_id": f"BK-{len(server_bookings) + 1}", "key": idem_key}
            server_bookings.append(booking)
            seen_keys[idem_key] = booking

        # Attempt 1: TMS already committed, then drops the HTTP response!
        if calls["count"] == 1:
            raise httpx.ReadTimeout("Connection dropped after server write")

        # Attempt 2: Retry arrives with SAME Idempotency-Key -> TMS returns cached booking
        return httpx.Response(200, json=seen_keys[idem_key])

    client = TmsClient(
        api_key="test_key",
        base_url="https://mock.tms",
        base_backoff=0.02,
        transport=httpx.MockTransport(handler),
    )

    payload = {"date": "2026-12-26", "slot": "morning", "note": "Customer confirmed"}
    res1 = asyncio.run(
        execute_tms_write(
            db,
            client,
            awb="DLVTEST001",
            ndr_id="NDRTEST001",
            action_type="reattempt",
            payload=payload,
        )
    )
    # Calling the exact same write again should dedupe locally without another TMS call
    res2 = asyncio.run(
        execute_tms_write(
            db,
            client,
            awb="DLVTEST001",
            ndr_id="NDRTEST001",
            action_type="reattempt",
            payload=payload,
        )
    )

    assert len(server_bookings) == 1, "Double booking occurred!"
    assert res1["booking_id"] == "BK-1"
    assert res2["booking_id"] == "BK-1"
    assert calls["count"] == 2  # 1 dropped + 1 retry; second execute_tms_write hit local cache

    outbox = db.query(WriteOutbox).first()
    assert outbox.status == "succeeded"
    events = [e.event_type for e in db.query(TimelineEvent).all()]
    assert "write_succeeded" in events
    assert "write_deduped" in events


def test_read_after_write_reconciliation_when_all_post_retries_fail():
    """If POST keeps failing ambiguously after landing, GET /v1/shipments/{awb} reconciles it."""
    db = _make_test_db()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(502, text="Bad Gateway after commit")
        if request.method == "GET" and request.url.path == "/v1/shipments/DLVTEST001":
            return httpx.Response(
                200,
                json={
                    "awb": "DLVTEST001",
                    "timeline": [{"event": "reattempt_scheduled", "date": "2026-12-26", "slot": "evening"}],
                },
            )
        return httpx.Response(404)

    client = TmsClient(
        api_key="test_key",
        base_url="https://mock.tms",
        max_retries=1,
        base_backoff=0.01,
        transport=httpx.MockTransport(handler),
    )

    res = asyncio.run(
        execute_tms_write(
            db,
            client,
            awb="DLVTEST001",
            ndr_id="NDRTEST001",
            action_type="reattempt",
            payload={"date": "2026-12-26", "slot": "evening", "note": "ok"},
        )
    )
    assert res["reconciled"] is True
    outbox = db.query(WriteOutbox).first()
    assert outbox.status == "succeeded"


def test_pincode_cache_avoids_duplicate_api_calls():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(200, json={"pincode": "400013", "serviceable": True})

    client = TmsClient(
        api_key="test_key",
        base_url="https://mock.tms",
        transport=httpx.MockTransport(handler),
    )

    r1 = asyncio.run(client.check_pincode("400013"))
    r2 = asyncio.run(client.check_pincode("400013"))
    assert r1["serviceable"] is True
    assert r2["serviceable"] is True
    assert calls["count"] == 1