import base64
import io
import os
import re
import wave
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from app.agent.safety import enforce_egress_opt_out
from app.config import settings
from app.models import Conversation, Shipment
from app.tms.outbox import log_timeline

VOICE_SCRIPTS = {
    "en": "Hello, this is an automated delivery call from Dellivery regarding your {brand} COD order worth rupees {amt}. Press 1 to reschedule delivery, press 2 to switch to prepaid, or press 9 to speak with our support desk.",
    "hinglish": "Namaste, yeh Dellivery ki taraf se aapke {brand} COD order (₹{amt}) ke liye automated call hai. Delivery reschedule karne ke liye 1 dabayein, prepaid ke liye 2 dabayein, ya agent se baat karne ke liye 9 dabayein.",
    "hi": "नमस्ते, यह Dellivery की ओर से आपके {brand} COD ऑर्डर (₹{amt}) के लिए ऑटोमेटेड कॉल है। डिलीवरी रीशेड्यूल करने के लिए 1 दबाएं, प्रीपेड के लिए 2 दबाएं, या सहायता के लिए 9 दबाएं।",
    "ta": "வணக்கம், இது Dellivery-இன் தானியங்கி அழைப்பு. உங்கள் {brand} COD ஆர்டர் (₹{amt}) மறுமுயற்சிக்கு 1 அழுத்தவும், ப்ரீபெய்டுக்கு 2 அழுத்தவும், உதவியாளருடன் பேச 9 அழுத்தவும்.",
}

_WHISPER_LANG_MAP = {
    "en": "en",
    "en-in": "en",
    "hi": "hi",
    "hi-in": "hi",
    "ta": "ta",
    "ta-in": "ta",
}


class VoiceSttError(Exception):
    """Raised when server-side Whisper transcription cannot complete."""


def _pcm_to_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    """Wraps raw 16-bit mono PCM audio frames in a standard WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


async def transcribe_audio(
    audio_bytes: bytes,
    filename: str,
    content_type: str,
    language: Optional[str] = None,
) -> str:
    """Transcribes speech via Groq Whisper large-v3-turbo; raises VoiceSttError on failure."""
    if not settings.groq_api_key:
        raise VoiceSttError("GROQ_API_KEY is not configured.")
    if not audio_bytes:
        raise VoiceSttError("Audio payload is empty.")

    iso_lang = _WHISPER_LANG_MAP.get((language or "").strip().lower())
    data: dict[str, Any] = {"model": "whisper-large-v3-turbo"}
    if iso_lang:
        data["language"] = iso_lang

    url = "https://api.groq.com/openai/v1/audio/transcriptions"
    headers = {"Authorization": f"Bearer {settings.groq_api_key}"}
    files = {
        "file": (
            filename or "speech.webm",
            audio_bytes,
            content_type or "audio/webm",
        )
    }

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(url, headers=headers, data=data, files=files)
        if resp.status_code != 200:
            raise VoiceSttError(f"Groq Whisper {resp.status_code}: {resp.text[:200]}")
        transcript = (resp.json().get("text") or "").strip()
    except VoiceSttError:
        raise
    except Exception as exc:
        raise VoiceSttError(f"Groq Whisper request failed: {exc}") from exc

    if not transcript:
        raise VoiceSttError("Empty transcription returned by Groq Whisper.")
    return transcript


async def synthesize_speech(text: str, language: str) -> Optional[dict[str, str]]:
    """Synthesizes speech via Gemini 2.5 Flash TTS; returns None cleanly on any failure."""
    if not text or not text.strip() or not settings.gemini_api_key:
        return None

    model = os.getenv("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"x-goog-api-key": settings.gemini_api_key}
    payload = {
        "contents": [{"role": "user", "parts": [{"text": text.strip()}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": "Kore"},
                }
            },
        },
    }

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code != 200:
            return None

        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = (candidates[0].get("content") or {}).get("parts") or []
        inline = next((p.get("inlineData") or p.get("inline_data") for p in parts if isinstance(p, dict) and (p.get("inlineData") or p.get("inline_data"))), None)
        if not inline:
            return None

        b64_data = inline.get("data")
        if not b64_data:
            return None
        mime_type = str(inline.get("mimeType") or inline.get("mime_type") or "audio/pcm")
        lower_mime = mime_type.lower()

        if "audio/l16" in lower_mime or "audio/pcm" in lower_mime:
            rate_match = re.search(r"rate=(\d+)", lower_mime)
            sample_rate = int(rate_match.group(1)) if rate_match else 24000
            raw_pcm = base64.b64decode(b64_data)
            wav_bytes = _pcm_to_wav(raw_pcm, sample_rate=sample_rate)
            return {
                "audio_base64": base64.b64encode(wav_bytes).decode("ascii"),
                "mime_type": "audio/wav",
                "provider": "gemini_tts",
            }

        return {
            "audio_base64": b64_data,
            "mime_type": mime_type.split(";")[0].strip(),
            "provider": "gemini_tts",
        }
    except Exception:
        return None


def trigger_voice_fallback(db: Session, awb: str, conversation_id: str | None = None) -> dict:
    """Dry-run voice fallback adapter (Twilio/Exotel-ready) with hard opt-out enforcement."""
    shipment = db.query(Shipment).filter_by(awb=awb).first()
    if not shipment:
        raise ValueError(f"Shipment {awb} not found")

    # Single egress opt-out check: never call an opted-out customer
    enforce_egress_opt_out(shipment)

    conv = (
        db.query(Conversation).filter_by(id=conversation_id).first()
        if conversation_id
        else db.query(Conversation).filter_by(awb=awb).order_by(Conversation.created_at.desc()).first()
    )
    lang = conv.language if conv else (shipment.preferred_language or "en")
    script = VOICE_SCRIPTS.get(lang, VOICE_SCRIPTS["en"]).format(
        brand=shipment.brand,
        amt=int(shipment.cod_amount or 0),
    )

    log_timeline(
        db,
        awb,
        "voice_triggered",
        {"channel": "voice_simulator", "language": lang, "script_preview": script[:160]},
        conv.id if conv else None,
    )
    db.commit()

    return {
        "status": "simulated_call_placed",
        "awb": awb,
        "language": lang,
        "script": script,
    }
