from sqlalchemy.orm import Session

from app.agent.safety import enforce_egress_opt_out
from app.models import Conversation, Shipment
from app.tms.outbox import log_timeline

VOICE_SCRIPTS = {
    "en": "Hello, this is an automated delivery call from Dellivery regarding your {brand} COD order worth rupees {amt}. Press 1 to reschedule delivery, press 2 to switch to prepaid, or press 9 to speak with our support desk.",
    "hinglish": "Namaste, yeh Dellivery ki taraf se aapke {brand} COD order (₹{amt}) ke liye automated call hai. Delivery reschedule karne ke liye 1 dabayein, prepaid ke liye 2 dabayein, ya agent se baat karne ke liye 9 dabayein.",
    "hi": "नमस्ते, यह Dellivery की ओर से आपके {brand} COD ऑर्डर (₹{amt}) के लिए ऑटोमेटेड कॉल है। डिलीवरी रीशेड्यूल करने के लिए 1 दबाएं, प्रीपेड के लिए 2 दबाएं, या सहायता के लिए 9 दबाएं।",
    "ta": "வணக்கம், இது Dellivery-இன் தானியங்கி அழைப்பு. உங்கள் {brand} COD ஆர்டர் (₹{amt}) மறுமுயற்சிக்கு 1 அழுத்தவும், ப்ரீபெய்டுக்கு 2 அழுத்தவும், உதவியாளருடன் பேச 9 அழுத்தவும்.",
}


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