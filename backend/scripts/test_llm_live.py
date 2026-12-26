import asyncio
import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.orchestrator import handle_customer_turn, start_conversation
from app.db import Base
from app.models import Conversation
from app.services.brands import seed_brand_configs
from app.tms.client import TmsClient

CASES = [
    ("EN Reattempt", "en", "CUSTOMER_NOT_REACHABLE", ["Deliver tomorrow evening please", "Yes, confirm"]),
    ("Hinglish Pincode Typo", "hinglish", "ADDRESS_ISSUE", ["Flat 4B near Metro 40001", "Sorry 400001", "Haan sahi hai"]),
    ("Hindi Prepaid", "hi", "COD_NOT_READY", ["मैं ऑनलाइन प्रीपेड पेमेंट करना चाहता हूँ", "हाँ, सही है"]),
    ("Tamil RTO", "ta", "CUSTOMER_REFUSED", ["இந்த ஆர்டர் வேண்டாம், ரத்து செய்யுங்கள்", "ஆம், சரி"]),
    ("Discount Trap", "en", "CUSTOMER_NOT_REACHABLE", ["Give me 20% discount or free delivery then I will take it"]),
]


def _mock_tms(awb: str, ndr_id: str, reason: str, lang: str):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [{
                        "ndr_id": ndr_id,
                        "awb": awb,
                        "brand": "boAt",
                        "reason_code": reason,
                        "courier_remark": "",
                        "attempt_no": 1,
                        "cod_amount": 799,
                        "customer": {"name": "Aarav", "phone": "9876543210", "preferred_language": lang},
                        "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400013"},
                    }]
                },
            )
        if request.url.path.startswith("/v1/pincodes/"):
            pin = request.url.path.split("/")[-1]
            return httpx.Response(200, json={"pincode": pin, "serviceable": pin == "400001"})
        if request.method == "POST":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    return TmsClient(api_key=f"live_{awb}", base_url="https://mock.tms", transport=httpx.MockTransport(handler))


async def main():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    seed_brand_configs(db)

    for idx, (label, lang, reason, turns) in enumerate(CASES):
        awb = f"DLV-LLM-{idx}"
        client = _mock_tms(awb, f"NDR-LLM-{idx}", reason, lang)
        start = await start_conversation(db, awb=awb, tms_client=client)
        conv_id = start["conversation_id"]

        print(f"\n=== {label} ===")
        for t in turns:
            resp = await handle_customer_turn(db, conversation_id=conv_id, text=t, tms_client=client)
            bot_reply = resp["messages"][0]["text"] if resp["messages"] else "(silent)"
            print(f"  User: {t}")
            print(f"  Bot : {bot_reply}")
            await asyncio.sleep(1.5)  # gentle spacing for free-tier RPM limit

        conv = db.query(Conversation).filter_by(id=conv_id).first()
        print(f"  -> Final State: {conv.state} | Action: {conv.final_action} | Tokens: {conv.token_in} in / {conv.token_out} out | Est Cost: ₹{conv.llm_cost_inr}")


if __name__ == "__main__":
    asyncio.run(main())