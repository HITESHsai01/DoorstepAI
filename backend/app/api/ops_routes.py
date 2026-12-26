from datetime import datetime, timezone
import hmac
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agent.orchestrator import get_conversation_lock
from app.agent.safety import OptOutBlockedError, enforce_egress_opt_out, has_forbidden_promise, mask_pii
from app.config import settings
from app.db import get_db
from app.models import BrandConfig, Conversation, Message, PiiVault, Shipment, TimelineEvent, WriteOutbox
from app.services.voice import trigger_voice_fallback
from app.tms.outbox import log_timeline


def require_ops_auth(x_ops_key: Optional[str] = Header(default=None, alias="X-Ops-Key")) -> None:
    if settings.ops_api_key:
        if not x_ops_key or not hmac.compare_digest(
            x_ops_key.encode("utf-8"), settings.ops_api_key.encode("utf-8")
        ):
            raise HTTPException(status_code=401, detail="Invalid or missing X-Ops-Key header.")
        return

    if (
        settings.app_env.lower() in ("development", "local", "test")
        or settings.allow_open_ops_demo
        or settings.allow_unauthenticated_ops
    ):
        return

    raise HTTPException(
        status_code=503,
        detail="Operations API is misconfigured: OPS_API_KEY is required.",
    )


router = APIRouter(prefix="/api/ops", tags=["ops"], dependencies=[Depends(require_ops_auth)])


class OpsReplyRequest(BaseModel):
    text: str
    agent_name: str = "Gurugram Ops"


class TakeoverRequest(BaseModel):
    agent_name: str = "Gurugram Ops"


@router.get("/kpis")
def get_kpis(db: Session = Depends(get_db)):
    convs = db.query(Conversation).order_by(Conversation.created_at.asc(), Conversation.id.asc()).all()
    latest_by_awb: dict[str, Conversation] = {}
    for c in convs:
        latest_by_awb[c.awb] = c

    latest_convs = list(latest_by_awb.values())
    total = len(latest_convs)
    rescued = sum(1 for c in latest_convs if c.final_action in ("reattempt", "address_update", "prepaid"))
    rto_count = sum(1 for c in latest_convs if c.final_action == "rto")
    escalated = sum(1 for c in latest_convs if c.state in ("ESCALATED_HUMAN", "HUMAN_TAKEOVER", "CLOSED_POLITELY"))
    opted_out = sum(1 for c in latest_convs if c.state == "OPTED_OUT")
    total_cost_inr = sum(float(c.llm_cost_inr or 0.0) for c in convs)

    def _as_utc(dt: datetime) -> datetime:
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

    resolve_minutes = [
        max(0.0, (_as_utc(c.resolved_at) - _as_utc(c.created_at)).total_seconds() / 60.0)
        for c in latest_convs
        if c.state == "RESOLVED" and c.created_at is not None and c.resolved_at is not None
    ]
    avg_resolve_minutes = round(sum(resolve_minutes) / len(resolve_minutes), 1) if resolve_minutes else None

    return {
        "total_contacted": total,
        "rescued_count": rescued,
        "rescue_rate_pct": round((rescued / total * 100), 1) if total else 0.0,
        "rto_count": rto_count,
        "escalated_count": escalated,
        "opted_out_count": opted_out,
        "est_freight_saved_inr": rescued * 175,  # avg ₹150-₹200 RTO freight saved
        "cost_per_rescued_inr": round((total_cost_inr / rescued), 4) if rescued else 0.0,
        "avg_resolve_minutes": avg_resolve_minutes,
    }


@router.get("/shipments")
def list_shipments(
    status: Optional[str] = None,
    brand: Optional[str] = None,
    reason_code: Optional[str] = None,
    db: Session = Depends(get_db),
):
    q = db.query(Shipment)
    if status:
        q = q.filter(Shipment.status == status)
    if brand:
        q = q.filter(Shipment.brand == brand)
    if reason_code:
        q = q.filter(Shipment.reason_code == reason_code)

    shipments = q.order_by(Shipment.updated_at.desc()).limit(100).all()
    result = []
    for s in shipments:
        conv = db.query(Conversation).filter_by(awb=s.awb).order_by(Conversation.created_at.desc()).first()
        result.append({
            "awb": s.awb,
            "ndr_id": s.ndr_id,
            "brand": s.brand,
            "reason_code": s.reason_code,
            "cod_amount": s.cod_amount,
            "city": s.city,
            "pincode": s.pincode,
            "status": s.status,
            "opt_out": s.opt_out,
            "conversation_id": conv.id if conv else None,
            "conv_state": conv.state if conv else "OPEN",
            "language": conv.language if conv else (s.preferred_language or "en"),
            "mode": conv.mode if conv else "bot",
            "final_action": conv.final_action if conv else None,
            "llm_cost_inr": conv.llm_cost_inr if conv else 0.0,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
        })
    return {"items": result}


@router.get("/shipments/{awb}")
def get_shipment_detail(awb: str, db: Session = Depends(get_db)):
    s = db.query(Shipment).filter_by(awb=awb).first()
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")

    conv = db.query(Conversation).filter_by(awb=awb).order_by(Conversation.created_at.desc()).first()
    messages = (
        db.query(Message).filter_by(conversation_id=conv.id).order_by(Message.created_at.asc()).all()
        if conv
        else []
    )
    timeline = db.query(TimelineEvent).filter_by(awb=awb).order_by(TimelineEvent.created_at.asc()).all()
    outbox = db.query(WriteOutbox).filter_by(awb=awb).order_by(WriteOutbox.created_at.asc()).all()

    return {
        "shipment": {
            "awb": s.awb,
            "ndr_id": s.ndr_id,
            "brand": s.brand,
            "reason_code": s.reason_code,
            "courier_remark": s.courier_remark,
            "cod_amount": s.cod_amount,
            "city": s.city,
            "pincode": s.pincode,
            "status": s.status,
            "opt_out": s.opt_out,
        },
        "conversation": {
            "id": conv.id,
            "state": conv.state,
            "language": conv.language,
            "mode": conv.mode,
            "assigned_agent": conv.assigned_agent,
            "final_action": conv.final_action,
            "draft_outcome": conv.draft_outcome_json,
            "llm_cost_inr": conv.llm_cost_inr,
        } if conv else None,
        "messages": [
            {"id": m.id, "sender": m.sender, "text": m.text, "created_at": m.created_at.isoformat()}
            for m in messages
        ],
        "timeline": [
            {"id": e.id, "event_type": e.event_type, "metadata": e.metadata_json, "created_at": e.created_at.isoformat()}
            for e in timeline
        ],
        "outbox": [
            {"id": o.id, "action_type": o.action_type, "status": o.status, "attempts": o.attempts, "idempotency_key": o.idempotency_key}
            for o in outbox
        ],
    }


@router.post("/conversations/{conversation_id}/takeover")
async def takeover_conversation(conversation_id: str, body: TakeoverRequest, db: Session = Depends(get_db)):
    async with get_conversation_lock(conversation_id):
        conv = db.query(Conversation).filter_by(id=conversation_id).first()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if conv.state == "SUPERSEDED":
            raise HTTPException(status_code=409, detail="Conversation has been superseded by a newer session.")

        draft = dict(conv.draft_outcome_json or {})
        if conv.state != "HUMAN_TAKEOVER":
            draft["_pre_takeover_state"] = conv.state
        conv.draft_outcome_json = draft
        conv.mode = "human"
        conv.assigned_agent = body.agent_name
        conv.state = "HUMAN_TAKEOVER"
        log_timeline(db, conv.awb, "human_takeover", {"agent": body.agent_name}, conv.id)
        db.commit()
        return {"status": "ok", "mode": conv.mode, "assigned_agent": conv.assigned_agent}


@router.post("/conversations/{conversation_id}/release")
async def release_conversation(conversation_id: str, db: Session = Depends(get_db)):
    async with get_conversation_lock(conversation_id):
        conv = db.query(Conversation).filter_by(id=conversation_id).first()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if conv.state == "SUPERSEDED":
            raise HTTPException(status_code=409, detail="Conversation has been superseded by a newer session.")

        draft = dict(conv.draft_outcome_json or {})
        saved_state = draft.pop("_pre_takeover_state", None)
        conv.draft_outcome_json = draft if draft else None
        conv.mode = "bot"
        conv.assigned_agent = None
        if conv.state == "HUMAN_TAKEOVER":
            conv.state = saved_state or "COLLECTING"
        log_timeline(db, conv.awb, "released_to_bot", {"restored_state": conv.state}, conv.id)
        db.commit()
        return {"status": "ok", "mode": conv.mode}


@router.post("/conversations/{conversation_id}/reply")
def ops_manual_reply(conversation_id: str, body: OpsReplyRequest, db: Session = Depends(get_db)):
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.state == "SUPERSEDED":
        raise HTTPException(status_code=409, detail="Conversation has been superseded by a newer session.")
    shipment = db.query(Shipment).filter_by(awb=conv.awb).first()

    try:
        enforce_egress_opt_out(shipment)
    except OptOutBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if has_forbidden_promise(body.text):
        raise HTTPException(
            status_code=400,
            detail="Manual reply blocked: cannot promise refunds, discounts, or free delivery.",
        )

    vault = db.query(PiiVault).filter_by(awb=shipment.awb).first()
    sanitized = mask_pii(body.text, vault.token_map_json if vault else {})
    db.add(Message(conversation_id=conv.id, sender="human_ops", text=body.text, sanitized_text=sanitized))
    log_timeline(db, shipment.awb, "ops_replied", {"agent": body.agent_name}, conv.id)
    db.commit()
    return {"status": "sent", "text": body.text}


@router.post("/shipments/{awb}/voice-fallback")
def ops_trigger_voice(awb: str, db: Session = Depends(get_db)):
    try:
        return trigger_voice_fallback(db, awb=awb)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OptOutBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/brands")
def list_brands(db: Session = Depends(get_db)):
    rows = db.query(BrandConfig).order_by(BrandConfig.brand_id.asc()).all()
    return {
        "brands": [
            {
                "brand_id": b.brand_id,
                "display_name": b.display_name,
                "tone": b.tone,
                "default_language": b.default_language,
                "allowed_actions": b.allowed_actions_json,
                "escalation_contact": b.escalation_contact,
            }
            for b in rows
        ]
    }