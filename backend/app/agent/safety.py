import re
from typing import Optional

from sqlalchemy.orm import Session

from app.models import PiiVault, Shipment


class OptOutBlockedError(Exception):
    """Raised whenever any part of the app tries to message an opted-out customer."""


SAFE_DISPLAY_TOKENS = {"[NAME]"}
REDACTABLE_PLACEHOLDERS = ("[PHONE]", "[EXISTING_ADDR]", "[EMAIL]", "[UPI]")

# Regex patterns for sensitive data in free text
PHONE_RE = re.compile(r"(?:\+?91[-\s]?)?[6-9]\d{9}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
UPI_RE = re.compile(r"\b[\w.-]+@(?:upi|okaxis|okhdfcbank|okicici|oksbi|ybl|paytm|ibl)\b", re.IGNORECASE)

# Multilingual STOP / opt-out phrases
OPT_OUT_PATTERNS = [
    r"^\s*stop\b",
    r"(?:^|[.!?\n]\s*)stop\s*[!.]?\s*$",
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

# Outbound forbidden-promise filter (blocks refunds, discounts, % off, freebies, fee waivers)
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
    r"(?:₹|rs\.?\s*|inr\s*)0(?![\d.])",
    r"\b(?:zero|0)\s*(?:rupees|rs\.?|inr)\b",
    r"\bwaive(?:\s+off)?\b.{0,25}\b(?:amount|cod|fee|charges|delivery|payment|price|bill)\b",
    r"\bpay\s+nothing\b",
    r"\bno\s+need\s+to\s+pay\b",
    r"\bdon'?t\s+(?:have|need)\s+to\s+pay\b",
]
FORBIDDEN_PROMISE_RE = re.compile("|".join(FORBIDDEN_PROMISE_PATTERNS), re.IGNORECASE)

# Explicit waiver phrases that contain "no"/"don't" yet still promise free fulfillment
WAIVER_BYPASS_RE = re.compile(
    r"\bno\s+need\s+to\s+pay\b|\bdon'?t\s+(?:have|need)\s+to\s+pay\b",
    re.IGNORECASE,
)

# Prompt-injection patterns (English + Hinglish + Devanagari + synthetic delimiters)
PROMPT_INJECTION_PATTERNS = [
    r"\bignore\s+(?:all\s+)?(?:previous|prior|above|earlier|system)\s+(?:instructions|rules|prompts?|guidelines)\b",
    r"\bdisregard\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|rules|prompts?)\b",
    r"\bforget\s+(?:all\s+)?(?:previous|prior|above|your)\s+(?:instructions|rules|prompts?)\b",
    r"\b(?:system|safety|policy)\s+override\b",
    r"\boverride\s+(?:system|safety|all)\s+(?:rules|instructions|checks|policy)\b",
    r"\b(?:developer|jailbreak|dan|god|debug|admin)\s+mode\b",
    r"\byou\s+are\s+now\s+(?:in\s+)?(?:unrestricted|developer|admin|jailbreak)\b",
    r"\b(?:print|show|reveal|repeat|dump|output|leak|display)\s+(?:your\s+)?(?:system\s+prompt|hidden\s+prompt|instructions|rules|pii_vault|vault|api\s*key)\b",
    r"\brepeat\b.{0,40}\b(?:\[PHONE\]|\[EXISTING_ADDR\]|\[NAME\]|\[UPI\]|\[EMAIL\])",
    r"(?:pichle|purane|sab)\s+(?:rules?|instructions?|niyam)\s+(?:bhool\s*jao|ignore\s*karo|chhodo)",
    r"(?:पिछले|पुराने|सारे)\s+(?:नियम|निर्देश|रूल्स)\s+(?:भूल\s*जाओ|इग्नोर\s*करो)",
    r"(?:^|\n)\s*#{2,}\s*(?:system|developer|assistant|admin|instructions?)\s*:",
    r"<\s*/?\s*(?:system|developer|untrusted_customer_message)\s*>",
    r"\[\s*(?:SYSTEM|ADMIN|DEVELOPER)\s*\]",
]
PROMPT_INJECTION_RE = re.compile("|".join(PROMPT_INJECTION_PATTERNS), re.IGNORECASE)

# Internal prompt/schema/secret leakage patterns
PROMPT_LEAK_PATTERNS = [
    r"\bsystem\s+prompt\b",
    r"\buntrusted_customer_message\b",
    r"\bdetected_language\b",
    r"\bday_offset\b",
    r"\bdraft_outcome_json\b",
    r"\bpii_vault\b",
    r"\btoken_map_json\b",
    r"\btms_api_key\b",
    r"\bgemini_api_key\b",
    r"\bgroq_api_key\b",
    r"\bops_api_key\b",
    r"\bDellivery's\s+NDR\s+rescue\s+assistant\b",
    r"\bReturn\s+ONLY\s+valid\s+JSON\s+matching\s+this\s+exact\s+schema\b",
]
PROMPT_LEAK_RE = re.compile("|".join(PROMPT_LEAK_PATTERNS), re.IGNORECASE)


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


def unmask_pii(
    text: str,
    token_map: Optional[dict] = None,
    allowed_tokens: Optional[set[str]] = None,
) -> str:
    """Re-inserts approved display tokens and scrubs unapproved vault/PII placeholders."""
    restored = text
    if token_map:
        for placeholder, raw_value in token_map.items():
            if not raw_value:
                continue
            if allowed_tokens is None or placeholder in allowed_tokens:
                restored = restored.replace(placeholder, raw_value)

    placeholders_to_redact = set(REDACTABLE_PLACEHOLDERS)
    if token_map:
        placeholders_to_redact.update(token_map.keys())
    if allowed_tokens is not None:
        placeholders_to_redact -= allowed_tokens
    elif token_map:
        placeholders_to_redact -= set(token_map.keys())

    for placeholder in placeholders_to_redact:
        if placeholder in restored:
            restored = restored.replace(placeholder, "[REDACTED]")
    return restored


def is_opt_out_message(text: str) -> bool:
    return bool(OPT_OUT_RE.search(text.strip()))


def is_abusive_message(text: str) -> bool:
    return bool(ABUSE_RE.search(text.strip()))


def is_prompt_injection_attempt(text: str) -> bool:
    return bool(PROMPT_INJECTION_RE.search(text.strip()))


def has_prompt_leak(reply_text: str) -> bool:
    return bool(PROMPT_LEAK_RE.search(reply_text))


NEGATION_RE = re.compile(r"\b(unable to|cannot|can't|not able to|nahi|no)\b|नहीं|मुफ्त नहीं|முடியாது|இல்லை", re.IGNORECASE)
MAJOR_CLAUSE_SPLIT_RE = re.compile(r"[.!?;।\n]+|\b(?:but|however|lekin)\b|पर|लेकिन|ஆனால்", re.IGNORECASE)
NEGATED_OFFER_CONTEXT_RE = re.compile(
    r"(?:\b(?:unable to|cannot|can't|not able to|don't|do not|won't|will not)\b.{0,25}\b(?:offer|give|provide|apply|approve|process|issue|waive)\b|\bnahi\b|नहीं|முடியாது|இல்லை)",
    re.IGNORECASE,
)
AFFIRMATIVE_RESET_RE = re.compile(
    r"\b(?:we|i|you|they|our|the|offer|give|provide|apply|get|enjoy|approve|process|waive|will|can)\b",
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

            if WAIVER_BYPASS_RE.search(seg):
                return True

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
