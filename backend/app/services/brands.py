from sqlalchemy.orm import Session

from app.models import BrandConfig

PILOT_BRANDS = [
    {"brand_id": "boAt", "display_name": "boAt", "tone": "warm", "default_language": "hinglish"},
    {"brand_id": "Wakefit", "display_name": "Wakefit", "tone": "formal", "default_language": "en"},
    {"brand_id": "Plum", "display_name": "Plum", "tone": "warm", "default_language": "en"},
    {"brand_id": "Mamaearth", "display_name": "Mamaearth", "tone": "warm", "default_language": "hinglish"},
    {"brand_id": "The Souled Store", "display_name": "The Souled Store", "tone": "warm", "default_language": "en"},
    {"brand_id": "Bombay Shaving Co", "display_name": "Bombay Shaving Co", "tone": "concise", "default_language": "en"},
    {"brand_id": "Lenskart Lite", "display_name": "Lenskart Lite", "tone": "formal", "default_language": "en"},
    {"brand_id": "Sugar Cosmetics", "display_name": "Sugar Cosmetics", "tone": "warm", "default_language": "en"},
    {"brand_id": "Snitch", "display_name": "Snitch", "tone": "concise", "default_language": "hinglish"},
    {"brand_id": "Bewakoof", "display_name": "Bewakoof", "tone": "warm", "default_language": "hinglish"},
]

DEFAULT_BRAND_CONFIG = {
    "brand_id": "_default",
    "display_name": "Dellivery Partner Brand",
    "tone": "warm",
    "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
    "default_language": "en",
    "supported_languages": ["en", "hinglish", "hi", "ta"],
    "escalation_contact": "support@dellivery-ops.in",
}


def seed_brand_configs(db: Session) -> None:
    """Seeds the 10 pilot brands into brand_configs on startup if missing."""
    for b in PILOT_BRANDS:
        if not db.query(BrandConfig).filter_by(brand_id=b["brand_id"]).first():
            db.add(
                BrandConfig(
                    brand_id=b["brand_id"],
                    display_name=b["display_name"],
                    tone=b["tone"],
                    default_language=b["default_language"],
                )
            )
    db.commit()


def get_brand_config(db: Session, brand_name: str) -> dict:
    """Returns a brand's config, falling back cleanly to DEFAULT_BRAND_CONFIG for any unknown brand."""
    row = db.query(BrandConfig).filter_by(brand_id=brand_name).first()
    if not row:
        return {**DEFAULT_BRAND_CONFIG, "brand_id": brand_name, "display_name": brand_name}
    return {
        "brand_id": row.brand_id,
        "display_name": row.display_name,
        "tone": row.tone,
        "allowed_actions": row.allowed_actions_json or DEFAULT_BRAND_CONFIG["allowed_actions"],
        "default_language": row.default_language,
        "supported_languages": row.supported_languages_json or DEFAULT_BRAND_CONFIG["supported_languages"],
        "escalation_contact": row.escalation_contact,
    }