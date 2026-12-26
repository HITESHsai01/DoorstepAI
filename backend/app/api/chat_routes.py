from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agent.orchestrator import handle_customer_turn, start_conversation
from app.db import get_db
from app.models import Conversation, Message, Shipment
from app.tms.client import TmsError, get_tms_client

router = APIRouter(prefix="/api/chat", tags=["chat"])


class StartDemoRequest(BaseModel):
    awb: Optional[str] = None
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str = "hinglish"


class ChatMessageRequest(BaseModel):
    text: str


@router.post("/start")
async def start_chat_session(body: StartDemoRequest, db: Session = Depends(get_db)):
    """Starts a live chat for a given AWB or picks an unused open NDR from the TMS sandbox."""
    client = get_tms_client()
    awb = body.awb.strip() if body.awb else None

    try:
        if not awb:
            ndr_page = await client.list_ndrs(status="open", page=1, per_page=50, priority="high")
            candidates = ndr_page.get("data", [])
            existing_awbs = {row[0] for row in db.query(Shipment.awb).all()}

            # 1. Match unused + reason_code + language
            match = next(
                (
                    n for n in candidates
                    if n.get("awb") not in existing_awbs
                    and n.get("reason_code") == body.reason_code
                    and (n.get("customer") or {}).get("preferred_language") == body.language
                ),
                None,
            )
            # 2. Match unused + reason_code
            if not match:
                match = next(
                    (n for n in candidates if n.get("awb") not in existing_awbs and n.get("reason_code") == body.reason_code),
                    None,
                )
            # 3. Any unused open NDR
            if not match:
                match = next((n for n in candidates if n.get("awb") not in existing_awbs), None)
            if not match and candidates:
                match = candidates[0]

            if not match:
                raise HTTPException(status_code=502, detail="No open NDRs available from TMS sandbox.")
            awb = match["awb"]

        result = await start_conversation(db, awb=awb, tms_client=client)
        return {"awb": awb, **result}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TmsError as exc:
        raise HTTPException(status_code=502, detail=f"TMS sandbox error: {exc}") from exc


@router.get("/{conversation_id}/messages")
def get_chat_messages(conversation_id: str, db: Session = Depends(get_db)):
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    msgs = db.query(Message).filter_by(conversation_id=conversation_id).order_by(Message.created_at.asc()).all()
    return {
        "conversation_id": conv.id,
        "awb": conv.awb,
        "state": conv.state,
        "mode": conv.mode,
        "language": conv.language,
        "messages": [
            {"id": m.id, "sender": m.sender, "text": m.text, "created_at": m.created_at.isoformat()}
            for m in msgs
        ],
    }


@router.post("/{conversation_id}/messages")
async def send_chat_message(conversation_id: str, body: ChatMessageRequest, db: Session = Depends(get_db)):
    try:
        return await handle_customer_turn(db, conversation_id=conversation_id, text=body.text)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc