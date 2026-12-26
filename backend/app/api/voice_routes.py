from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.agent.orchestrator import handle_customer_turn
from app.agent.safety import OptOutBlockedError, enforce_egress_opt_out
from app.api.chat_routes import require_chat_conversation_auth
from app.api.ops_routes import require_ops_auth
from app.db import get_db
from app.models import Conversation, Message, Shipment
from app.services.voice import VoiceSttError, synthesize_speech, transcribe_audio

router = APIRouter(prefix="/api/voice", tags=["voice"])

MAX_AUDIO_BYTES = 5 * 1024 * 1024


class ChatSpeakRequest(BaseModel):
    text: Optional[str] = None
    language: Optional[str] = None


class OpsSpeakRequest(BaseModel):
    text: str
    language: str = "en"


def _get_shipment_or_404(db: Session, awb: str) -> Shipment:
    shipment = db.query(Shipment).filter_by(awb=awb).first()
    if not shipment:
        raise HTTPException(status_code=404, detail="Shipment not found")
    return shipment


def _enforce_opt_out_http(shipment: Shipment) -> None:
    try:
        enforce_egress_opt_out(shipment)
    except OptOutBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


async def _extract_turn_inputs(request: Request) -> tuple[Optional[bytes], str, str, Optional[str], Optional[str]]:
    """Extracts optional audio bytes or transcript/language from multipart form or JSON body."""
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Invalid JSON payload.")
        transcript = str(payload.get("transcript") or "").strip() or None
        language = str(payload.get("language")).strip() if payload.get("language") is not None else None
        return None, "audio.webm", "audio/webm", transcript, language

    form = await request.form()
    audio_field = form.get("audio")
    transcript_raw = form.get("transcript")
    language_raw = form.get("language")
    transcript = str(transcript_raw).strip() if transcript_raw is not None else None
    language = str(language_raw).strip() if language_raw is not None else None

    if isinstance(audio_field, UploadFile):
        audio_bytes = await audio_field.read(MAX_AUDIO_BYTES + 1)
        if not audio_bytes:
            raise HTTPException(status_code=400, detail="Audio file is empty.")
        if len(audio_bytes) > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Audio file exceeds 5 MB limit.")
        return (
            audio_bytes,
            audio_field.filename or "audio.webm",
            audio_field.content_type or "audio/webm",
            transcript or None,
            language or None,
        )

    return None, "audio.webm", "audio/webm", transcript or None, language or None


async def _execute_voice_turn(
    db: Session,
    conv: Conversation,
    *,
    audio_bytes: Optional[bytes],
    filename: str,
    content_type: str,
    transcript_text: Optional[str],
    language: Optional[str],
    block_during_takeover: bool = False,
) -> dict:
    if conv.state == "SUPERSEDED":
        raise HTTPException(status_code=409, detail="Conversation has been superseded by a newer session.")

    shipment = _get_shipment_or_404(db, conv.awb)
    _enforce_opt_out_http(shipment)

    if block_during_takeover and (conv.mode == "human" or conv.state == "HUMAN_TAKEOVER"):
        raise HTTPException(
            status_code=409,
            detail="Conversation is in human takeover mode. Release to bot first.",
        )

    if audio_bytes is not None:
        try:
            transcript = await transcribe_audio(
                audio_bytes,
                filename,
                content_type,
                language=language or conv.language,
            )
        except VoiceSttError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
    elif transcript_text:
        transcript = transcript_text.strip()
    else:
        raise HTTPException(status_code=400, detail="Provide an audio file or transcript.")

    try:
        result = await handle_customer_turn(db, conversation_id=conv.id, text=transcript)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    db.refresh(conv)
    reply_text = " ".join(m["text"] for m in result.get("messages", []) if m.get("text")).strip()
    audio_payload = await synthesize_speech(reply_text, language or conv.language) if reply_text else None
    return {
        "transcript": transcript,
        "messages": result.get("messages", []),
        "audio": audio_payload,
        "state": conv.state,
        "mode": conv.mode,
    }


@router.post("/chat/{conversation_id}/turn")
async def voice_chat_turn(
    request: Request,
    conv: Conversation = Depends(require_chat_conversation_auth),
    db: Session = Depends(get_db),
):
    audio_bytes, filename, content_type, transcript_text, language = await _extract_turn_inputs(request)
    return await _execute_voice_turn(
        db,
        conv,
        audio_bytes=audio_bytes,
        filename=filename,
        content_type=content_type,
        transcript_text=transcript_text,
        language=language,
        block_during_takeover=False,
    )


@router.post("/ops/{conversation_id}/turn", dependencies=[Depends(require_ops_auth)])
async def voice_ops_turn(
    conversation_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    audio_bytes, filename, content_type, transcript_text, language = await _extract_turn_inputs(request)
    return await _execute_voice_turn(
        db,
        conv,
        audio_bytes=audio_bytes,
        filename=filename,
        content_type=content_type,
        transcript_text=transcript_text,
        language=language,
        block_during_takeover=True,
    )


@router.post("/chat/{conversation_id}/speak")
async def voice_chat_speak(
    body: ChatSpeakRequest,
    conv: Conversation = Depends(require_chat_conversation_auth),
    db: Session = Depends(get_db),
):
    shipment = _get_shipment_or_404(db, conv.awb)
    _enforce_opt_out_http(shipment)

    text = (body.text or "").strip()
    if not text:
        latest = (
            db.query(Message)
            .filter(Message.conversation_id == conv.id, Message.sender.in_(("bot", "human_ops")))
            .order_by(Message.id.desc())
            .first()
        )
        text = (latest.text or "").strip() if latest else ""

    if not text:
        raise HTTPException(status_code=400, detail="No text provided to synthesize.")

    tts = await synthesize_speech(text, body.language or conv.language)
    return {"audio": tts}


@router.post("/ops/{awb}/speak", dependencies=[Depends(require_ops_auth)])
async def voice_ops_speak(
    awb: str,
    body: OpsSpeakRequest,
    db: Session = Depends(get_db),
):
    shipment = _get_shipment_or_404(db, awb)
    _enforce_opt_out_http(shipment)

    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="No text provided to synthesize.")

    tts = await synthesize_speech(text, body.language)
    return {"audio": tts}
