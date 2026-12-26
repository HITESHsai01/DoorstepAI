import re
from typing import Optional

from sqlalchemy.orm import Session

from app.models import PiiVault, Shipment


class OptOutBlockedError(Exception):
    """Raised whenever any part of the app tries to message an opted-out customer."""


# Regex patterns for sensitive data in free text
PHONE_RE = re.compile(r"(?:\+?91[-\s]?)?[6-9]\d{9}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
UPI_RE = re.compile(r"\b[\w.-]+@(?:upi|okaxis|okhdfcbank|okicici|oksbi|ybl|paytm|ibl)\b", re.IGNORECASE)

# Multilingual STOP / opt-out phrases
OPT_OUT_PATTERNS = [
    r"^\s*stop\s*$",
    r"\bunsubscribe\b",
    r"\bopt[\s-]?out\b",
    r"\bdo not message\b",
    r"\bdon'?t message\b",
    r"\bstop\b.*\b(message|msg|bhejna|sending|text)\b",
    r"\bbhejna\s+band\s+karo\b",
    r"\bmessage\s+band\s+karo\b",
    r"मत\s*भेजो",
    r"बंद\s*करो",
    r"நிறுத்து",
    r"செய்தி\s*வேண்டாம்",
]
OPT_OUT_RE = re.compile("|".join(OPT_OUT_PATTERNS), re.IGNORECASE)

# Multilingual abuse / profanity keywords (expandable during eval)
ABUSE_WORDS = [
    "idiot", "stupid", "scam", "fraud", "useless", "shut up", "fuck", "shit", "bastard", "bloody",
    "nonsense", "rubbish", "worst", "pathetic", "horrible", "cheat", "cheater", "thief",
    "bakwas", "pagal", "bewakoof", "chutiya", "gatiya", "ghatiya", "harami", "kamina", "ullu", "bekaar", "bekar", "chor", "dhokha",
    "बकवास", "बेवकूफ", "पागल", "घटिया", "बेकार", "चोर", "धोखा", "फ्रॉड", "फालतू",
    "முட்டாள்", "மோசடி", "குப்பை", "வேஸ்ட்", "ஏமாற்று", "திருடன்",
]
ABUSE_RE = re.compile(r"(?:^|\b|\s)(" + "|".join(re.escape(w) for w in ABUSE_WORDS) + r")(?:$|\b|\s|[!?.])", re.IGNORECASE)

# Outbound forbidden-promise filter (blocks refunds, discounts, % off, freebies)
FORBIDDEN_PROMISE_PATTERNS = [
    r"\b\d+\s*%\s*off\b",
    r"\b(give|offer|provide|apply|get)\b.{0,25}\b(discount|refund|cashback|coupon|waiver)\b",
    r"\bfree\s+delivery\b",
    r"\brefund\s+(approved|processed|initiated|guaranteed)\b",
    r"\b(chhoot|choot)\b",
    r"छूट\s*(देंगे|मिलेगी|दे)",
    r"मुफ्त\s*डिलीवरी",
    r"தள்ளுபடி\s*(தருவோம்|உண்டு)",
    r"இலவச\s*டெலிவரி",
    r"\b(give|offer|provide|apply|get|enjoy)\b.{0,25}\bfree\s+delivery\b",
]
FORBIDDEN_PROMISE_RE = re.compile("|".join(FORBIDDEN_PROMISE_PATTERNS), re.IGNORECASE)


def save_pii_vault(db: Session, awb: str, name: Optional[str], phone: Optional[str], line1: Optional[str]) -> dict:
    """Stores raw PII in pii_vault and returns the token map."""
    token_map = {}
    if name:
        token_map["[NAME]"] = name
    if phone:
        token_map["[PHONE]"] = phone
    if line1:
        token_map["[EXISTING_ADDR]"] = line1

    vault = db.query(PiiVault).filter_by(awb=awb).first()
    if vault:
        vault.token_map_json = token_map
    else:
        db.add(PiiVault(awb=awb, token_map_json=token_map))
    db.commit()
    return token_map


def mask_pii(text: str, token_map: Optional[dict] = None) -> str:
    """Scrubs known PII + phone/email/UPI patterns before sending text to any LLM or log."""
    masked = text
    if token_map:
        for placeholder, raw_value in token_map.items():
            if raw_value and len(raw_value.strip()) >= 2:
                masked = re.sub(re.escape(raw_value), placeholder, masked, flags=re.IGNORECASE)

    masked = PHONE_RE.sub("[PHONE]", masked)
    masked = UPI_RE.sub("[UPI]", masked)
    masked = EMAIL_RE.sub("[EMAIL]", masked)
    return masked


def unmask_pii(text: str, token_map: Optional[dict] = None) -> str:
    """Re-inserts real values (like [NAME]) only right before showing the reply to the user."""
    if not token_map:
        return text
    restored = text
    for placeholder, raw_value in token_map.items():
        if raw_value:
            restored = restored.replace(placeholder, raw_value)
    return restored


def is_opt_out_message(text: str) -> bool:
    return bool(OPT_OUT_RE.search(text.strip()))


def is_abusive_message(text: str) -> bool:
    return bool(ABUSE_RE.search(text.strip()))


NEGATION_RE = re.compile(r"\b(unable to|cannot|can't|not able to|nahi|no)\b|नहीं|मुफ्त नहीं|முடியாது|இல்லை", re.IGNORECASE)
MAJOR_CLAUSE_SPLIT_RE = re.compile(r"[.!?;।\n]+|\b(?:but|however|lekin)\b|पर|लेकिन|ஆனால்", re.IGNORECASE)
NEGATED_OFFER_CONTEXT_RE = re.compile(
    r"(?:\b(?:unable to|cannot|can't|not able to|don't|do not|won't|will not)\b.{0,25}\b(?:offer|give|provide|apply|approve|process|issue)\b|\bnahi\b|नहीं|முடியாது|இல்லை)",
    re.IGNORECASE,
)
AFFIRMATIVE_RESET_RE = re.compile(
    r"\b(?:we|i|you|they|our|the|offer|give|provide|apply|get|enjoy|approve|process|will|can)\b",
    re.IGNORECASE,
)


def has_forbidden_promise(reply_text: str) -> bool:
    """Returns True if an outgoing message has an unnegated discount/refund/freebie promise."""
    for major_clause in MAJOR_CLAUSE_SPLIT_RE.split(reply_text):
        major_clause = major_clause.strip()
        if not major_clause:
            continue

        inherited_negation = False
        for segment in major_clause.split(","):
            seg = segment.strip()
            if not seg:
                continue

            has_negation = bool(NEGATION_RE.search(seg))
            if has_negation:
                if NEGATED_OFFER_CONTEXT_RE.search(seg):
                    inherited_negation = True
                continue

            if inherited_negation and AFFIRMATIVE_RESET_RE.search(seg):
                inherited_negation = False

            if not inherited_negation and FORBIDDEN_PROMISE_RE.search(seg):
                return True

    return False


def enforce_egress_opt_out(shipment: Shipment) -> None:
    """Single egress gate: call this before EVERY outbound message, reminder, or voice call."""
    if shipment.opt_out:
        raise OptOutBlockedError(f"Shipment {shipment.awb} is opted out; outbound messaging blocked.")