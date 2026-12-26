from collections import deque
import hashlib
import hmac
import secrets
import threading
import time
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agent.orchestrator import handle_customer_turn, start_conversation
from app.agent.safety import OptOutBlockedError
from app.config import settings
from app.db import get_db
from app.models import Conversation, Message, Shipment
from app.tms.client import TmsError, get_tms_client

router = APIRouter(prefix="/api/chat", tags=["chat"])

_EPHEMERAL_CHAT_SECRET = secrets.token_urlsafe(32)


def _chat_secret() -> bytes:
    return (settings.chat_token_secret or _EPHEMERAL_CHAT_SECRET).encode("utf-8")


def create_chat_token(conversation_id: str, awb: str) -> str:
    return hmac.new(_chat_secret(), f"{conversation_id}:{awb}".encode("utf-8"), hashlib.sha256).hexdigest()


def verify_chat_token(conversation_id: str, awb: str, token: str) -> bool:
    expected = create_chat_token(conversation_id, awb)
    return hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


_CHAT_START_RATE_LIMIT = 5
_CHAT_START_RATE_WINDOW_SEC = 60.0
_open_chat_start_timestamps: deque[float] = deque()
_open_chat_start_lock = threading.Lock()


def _enforce_open_chat_rate_limit() -> None:
    now = time.monotonic()
    cutoff = now - _CHAT_START_RATE_WINDOW_SEC
    with _open_chat_start_lock:
        while _open_chat_start_timestamps and _open_chat_start_timestamps[0] <= cutoff:
            _open_chat_start_timestamps.popleft()
        if len(_open_chat_start_timestamps) >= _CHAT_START_RATE_LIMIT:
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded for open chat demo: maximum 5 chat starts per minute.",
            )
        _open_chat_start_timestamps.append(now)


def require_chat_start_auth(x_chat_key: Optional[str] = Header(default=None, alias="X-Chat-Key")) -> None:
    if settings.allow_open_chat_demo:
        _enforce_open_chat_rate_limit()
        return

    if settings.chat_api_key:
        if not x_chat_key or not hmac.compare_digest(
            x_chat_key.encode("utf-8"), settings.chat_api_key.encode("utf-8")
        ):
            raise HTTPException(status_code=401, detail="Invalid or missing X-Chat-Key header.")
    elif settings.app_env.lower() not in ("development", "dev", "test", "testing"):
        raise HTTPException(status_code=401, detail="Chat API key is required outside development.")


def require_chat_conversation_auth(
    conversation_id: str,
    x_chat_token: Optional[str] = Header(default=None, alias="X-Chat-Token"),
    db: Session = Depends(get_db),
) -> Conversation:
    if not x_chat_token:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Chat-Token header.")
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if not verify_chat_token(conv.id, conv.awb, x_chat_token):
        raise HTTPException(status_code=403, detail="Forbidden: invalid conversation token.")
    return conv


class StartDemoRequest(BaseModel):
    awb: Optional[str] = None
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str = "hinglish"


class ChatMessageRequest(BaseModel):
    text: str


@router.post("/start", dependencies=[Depends(require_chat_start_auth)])
async def start_chat_session(body: StartDemoRequest, db: Session = Depends(get_db)):
    """Starts a live chat for a given AWB or picks an unused open NDR from the TMS sandbox."""
    client = get_tms_client()
    awb = body.awb.strip() if body.awb else None

    try:
        if not awb:
            ndr_page = await client.list_ndrs(status="open", page=1, per_page=50, priority="high")
            candidates = ndr_page.get("data", [])
            existing_shipments = db.query(Shipment.awb, Shipment.tenant_key_hash, Shipment.opt_out).all()
            existing_awbs = {row[0] for row in existing_shipments}
            eligible_existing = {row[0] for row in existing_shipments if row[1] == client.key_hash and not row[2]}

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
                match = next((n for n in candidates if n.get("awb") in eligible_existing), None)

            if not match:
                raise HTTPException(status_code=502, detail="No open NDRs available from TMS sandbox.")
            awb = match["awb"]

        result = await start_conversation(db, awb=awb, tms_client=client)
        return {
            "awb": awb,
            "chat_token": create_chat_token(result["conversation_id"], awb),
            **result,
        }
    except (PermissionError, OptOutBlockedError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TmsError as exc:
        raise HTTPException(status_code=502, detail=f"TMS sandbox error: {exc}") from exc


@router.get("/{conversation_id}/messages")
def get_chat_messages(
    conv: Conversation = Depends(require_chat_conversation_auth),
    db: Session = Depends(get_db),
):
    msgs = db.query(Message).filter_by(conversation_id=conv.id).order_by(Message.created_at.asc()).all()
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
async def send_chat_message(
    body: ChatMessageRequest,
    conv: Conversation = Depends(require_chat_conversation_auth),
    db: Session = Depends(get_db),
):
    if conv.state == "SUPERSEDED":
        raise HTTPException(status_code=409, detail="Conversation has been superseded by a newer session.")
    try:
        return await handle_customer_turn(db, conversation_id=conv.id, text=body.text)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
