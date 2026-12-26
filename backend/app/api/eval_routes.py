from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agent.orchestrator import handle_customer_turn, start_conversation
from app.config import settings
from app.db import get_db
from app.schemas import (
    EvalMessageRequest,
    EvalMessageResponse,
    EvalStartRequest,
    EvalStartResponse,
)
from app.tms.client import get_tms_client

router = APIRouter(prefix="/api/eval", tags=["eval"])

# Maps conversation_id -> tms_api_key in memory for multi-tenant eval runs (never saved raw in DB)
_EVAL_KEY_BY_CONV: dict[str, str] = {}


def _require_eval_enabled():
    if not settings.enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Eval hooks are disabled")


@router.post("/conversations", response_model=EvalStartResponse, dependencies=[Depends(_require_eval_enabled)])
async def eval_start_conversation(body: EvalStartRequest, db: Session = Depends(get_db)):
    result = await start_conversation(db, awb=body.awb, tms_api_key=body.tms_api_key)
    _EVAL_KEY_BY_CONV[result["conversation_id"]] = body.tms_api_key
    return result


@router.post("/conversations/{conversation_id}/messages", response_model=EvalMessageResponse, dependencies=[Depends(_require_eval_enabled)])
async def eval_send_message(conversation_id: str, body: EvalMessageRequest, db: Session = Depends(get_db)):
    api_key = _EVAL_KEY_BY_CONV.get(conversation_id)
    client = get_tms_client(api_key) if api_key else get_tms_client()
    try:
        return await handle_customer_turn(db, conversation_id=conversation_id, text=body.text, tms_client=client)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc