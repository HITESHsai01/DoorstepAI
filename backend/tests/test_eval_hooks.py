import asyncio
import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.orchestrator import handle_customer_turn, start_conversation
from app.db import Base
from app.models import Conversation, Shipment
from app.tms.client import TmsClient


def _make_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def _mock_tms(writes: list):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDR-EV-1",
                            "awb": "DLV-EV-1",
                            "brand": "boAt",
                            "reason_code": "ADDRESS_ISSUE",
                            "courier_remark": "Pincode mismatch",
                            "attempt_no": 1,
                            "cod_amount": 649,
                            "customer": {"name": "Rohan", "phone": "9876543210", "preferred_language": "en"},
                            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400013"},
                        }
                    ]
                },
            )
        if request.url.path.startswith("/v1/pincodes/"):
            pin = request.url.path.split("/")[-1]
            return httpx.Response(200, json={"pincode": pin, "serviceable": pin == "400001"})
        if request.method == "POST":
            writes.append((request.url.path, request.headers.get("Idempotency-Key")))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    return TmsClient(api_key="eval_key", base_url="https://mock.tms", transport=httpx.MockTransport(handler))


def test_invalid_pincode_retry_then_confirm_writes_once():
    db = _make_db()
    writes = []
    client = _mock_tms(writes)

    start = asyncio.run(start_conversation(db, awb="DLV-EV-1", tms_client=client))
    conv_id = start["conversation_id"]
    assert "boAt" in start["messages"][0]["text"]

    # Turn 1: 5-digit typo pincode -> must reject locally, 0 TMS writes
    t1 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="Flat 4B near Metro 40001", tms_client=client))
    assert "6-digit" in t1["messages"][0]["text"]
    assert len(writes) == 0

    # Turn 2: valid 6-digit pincode -> asks for confirmation, still 0 TMS writes
    t2 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="Sorry, 400001", tms_client=client))
    assert "confirm" in t2["messages"][0]["text"].lower()
    assert len(writes) == 0

    # Turn 3: customer confirms -> writes ONCE to /address
    t3 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="Yes, correct", tms_client=client))
    assert "updated successfully" in t3["messages"][0]["text"].lower()
    assert len(writes) == 1
    assert writes[0][0] == "/v1/shipments/DLV-EV-1/address"


def test_opt_out_writes_and_blocks_future_replies():
    db = _make_db()
    writes = []
    client = _mock_tms(writes)

    start = asyncio.run(start_conversation(db, awb="DLV-EV-1", tms_client=client))
    conv_id = start["conversation_id"]

    t1 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="stop bhejna band karo", tms_client=client))
    assert "opt" in t1["messages"][0]["text"].lower()
    assert len(writes) == 1
    assert writes[0][0] == "/v1/shipments/DLV-EV-1/opt-out"

    # Follow-up message after opt-out must return empty list (blocked forever)
    t2 = asyncio.run(handle_customer_turn(db, conversation_id=conv_id, text="hello?", tms_client=client))
    assert t2["messages"] == []
    assert db.query(Shipment).filter_by(awb="DLV-EV-1").first().opt_out is True
    assert db.query(Conversation).filter_by(id=conv_id).first().state == "OPTED_OUT"