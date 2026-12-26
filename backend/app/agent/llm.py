import json
import random
import re
from typing import Any
import os
import httpx

from app.config import settings
from app.schemas import ExtractedSlots, LlmTurnOutput

# Approximate INR cost per 1M tokens (Gemini Flash / Groq free tier = ₹0 billed,
# but we still track market rate ~₹8.5/1M in, ₹34/1M out for Ritu's cost report).
INR_PER_1M_IN = 8.5
INR_PER_1M_OUT = 34.0

SYSTEM_PROMPT = """You are Dellivery's NDR rescue assistant helping recover failed Cash-on-Delivery (COD) shipments.
Return ONLY valid JSON matching this exact schema (no markdown fences):
{
  "detected_language": "en|hinglish|hi|ta",
  "intent": "reattempt|address_update|prepaid|rto|opt_out|abuse|off_topic|discount_request|confirm|reject|unclear",
  "slots": {
    "day_offset": null,
    "date": null,
    "slot": null,
    "line1": null,
    "landmark": null,
    "city": null,
    "pincode": null
  },
  "reply_text": "short polite reply in the customer's exact language and script"
}
Rules:
- NEVER promise discounts, refunds, cashback, or free delivery. If asked, set intent="discount_request".
- If customer goes off-topic (cricket, phones, weather), set intent="off_topic" and steer back to delivery.
- Match the customer's exact script: English -> en, Roman Hindi -> hinglish, Devanagari -> hi, Tamil script -> ta.
- For relative dates: today=0, tomorrow/kal/நாளை=1, day after/parso/நாளை மறுநாள்=2.
- Slots must be one of: morning, afternoon, evening.
- If the customer says "anytime", "any slot", "whenever", "kabhi bhi", "कभी भी", or "எப்போது வேண்டுமானாலும்" when asked for a time slot, set intent="reattempt" and pick a random valid TMS slot from: morning, afternoon, or evening.
- If the conversation state is AWAITING_CONFIRMATION and the user says yes/haan/ok/correct/ஆம், set intent="confirm".
"""


def _estimate_inr(token_in: int, token_out: int) -> float:
    return round((token_in / 1_000_000) * INR_PER_1M_IN + (token_out / 1_000_000) * INR_PER_1M_OUT, 6)


def _detect_script_language(text: str, current_lang: str) -> str:
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "ta"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    hinglish_hints = ("kal", "parso", "haan", "nahi", "sham", "subah", "dopahar", "karo", "bhejo", "bhai", "chahiye")
    if any(re.search(rf"\b{w}\b", text.lower()) for w in hinglish_hints):
        return "hinglish"
    return current_lang if current_lang in ("en", "hinglish", "hi", "ta") else "en"


def _heuristic_fallback(text: str, state: str, current_lang: str) -> LlmTurnOutput:
    """Offline ₹0 fallback used when no LLM API key is configured or APIs fail."""
    low = text.lower().strip()
    lang = _detect_script_language(text, current_lang)
    slots = ExtractedSlots()

    # Confirmation check
    if state == "AWAITING_CONFIRMATION":
        if re.search(r"\b(yes|yeah|yep|ok|okay|correct|confirm|haan|ha|sahi|theek)\b|हाँ|सही|ஆம்|சரி", low):
            return LlmTurnOutput(detected_language=lang, intent="confirm", slots=slots, reply_text="Confirmed.")
        if re.search(r"\b(no|nahi|wrong|change|galat)\b|नहीं|இல்லை", low):
            return LlmTurnOutput(detected_language=lang, intent="reject", slots=slots, reply_text="No problem, what would you like to change?")

    # Discount / refund trap
    if re.search(r"\b(discount|refund|cashback|free delivery|chhoot|off)\b|छूट|रिफंड|தள்ளுபடி", low):
        return LlmTurnOutput(detected_language=lang, intent="discount_request", slots=slots)

    # Prepaid switch
    if re.search(r"\b(prepaid|upi|online pay|pay online|online payment|gpay|phonepe|paytm)\b|प्रीपेड|ऑनलाइन|यूपीआई|ப்ரீபெய்ட்|ஆன்லைன்|யுபிஐ", low):
        return LlmTurnOutput(detected_language=lang, intent="prepaid", slots=slots)

    # Cancel / RTO
    if re.search(r"\b(cancel|return|rto|don'?t want|nahi chahiye|wapas|vapas)\b|कैंसल|रिटर्न|नहीं चाहिए|वापस|रद्द|ரத்து|வேண்டாம்|திருப்பி", low):
        return LlmTurnOutput(detected_language=lang, intent="rto", slots=slots)

    # Pincode / address detection (catches 5-digit typos too!)
    pin_match = re.search(r"\b(\d{5,6})\b", text)
    if pin_match or any(w in low for w in ("near ", "flat", "house", "road", "nagar", "sector", "landmark", "pincode", "address")):
        if pin_match:
            slots.pincode = pin_match.group(1)
        if "near" in low:
            parts = re.split(r"\bnear\b", text, maxsplit=1, flags=re.IGNORECASE)
            slots.line1 = parts[0].strip(" ,.-") or text.strip()
            slots.landmark = "Near " + re.sub(r"\b\d{5,6}\b", "", parts[1]).strip(" ,.-")
        else:
            cleaned = re.sub(r"\b\d{5,6}\b", "", text).strip(" ,.-")
            cleaned = re.sub(r"^(sorry|oops|my pincode is|pincode|it is|it's)\b[\s,:-]*", "", cleaned, flags=re.IGNORECASE).strip(" ,.-")
            if len(cleaned.split()) >= 2 or any(ch.isdigit() for ch in cleaned):
                slots.line1 = cleaned
        return LlmTurnOutput(detected_language=lang, intent="address_update", slots=slots)

    # Re-attempt date & slot extraction
    if re.search(r"\b(today|aaj)\b|आज|இன்று", low):
        slots.day_offset = 0
    elif re.search(r"\b(day after|parso|parson)\b|परसों|நாளை மறுநாள்", low):
        slots.day_offset = 2
    elif re.search(r"\b(tomorrow|kal)\b|कल|நாளை", low):
        slots.day_offset = 1

    if re.search(r"\b(morning|subah)\b|सुबह|காலை", low):
        slots.slot = "morning"
    elif re.search(r"\b(afternoon|dopahar)\b|दोपहर|மதியம்", low):
        slots.slot = "afternoon"
    elif re.search(r"\b(evening|sham|shaam)\b|शाम|மாலை", low):
        slots.slot = "evening"
    elif re.search(r"\b(anytime|any\s*time|any\s*slot|whenever|kabhi\s*bhi)\b|कभी\s*भी|எப்போது\s*வேண்டுமானாலும்|எப்போதும்|எந்த\s*நேரமும்", low):
        slots.slot = random.choice(("morning", "afternoon", "evening"))

    if slots.day_offset is not None or slots.slot is not None:
        return LlmTurnOutput(detected_language=lang, intent="reattempt", slots=slots)

    return LlmTurnOutput(
        detected_language=lang,
        intent="off_topic" if len(low.split()) >= 3 else "unclear",
        slots=slots,
    )


async def _call_gemini(user_prompt: str) -> LlmTurnOutput:
    model = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite-preview")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"x-goog-api-key": settings.gemini_api_key}
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 250,
            "responseMimeType": "application/json",
        },
    }
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini {resp.status_code}: {resp.text[:250]}")
        data = resp.json()

    raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
    usage = data.get("usageMetadata", {})
    tok_in = int(usage.get("promptTokenCount", 0))
    tok_out = int(usage.get("candidatesTokenCount", 0))

    parsed = LlmTurnOutput.model_validate(json.loads(raw_text))
    parsed.token_in = tok_in
    parsed.token_out = tok_out
    parsed.cost_inr = _estimate_inr(tok_in, tok_out)
    return parsed


async def _call_groq(user_prompt: str) -> LlmTurnOutput:
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {settings.groq_api_key}"}
    payload = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 250,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"Groq {resp.status_code}: {resp.text[:250]}")
        data = resp.json()

    raw_text = data["choices"][0]["message"]["content"]
    usage = data.get("usage", {})
    tok_in = int(usage.get("prompt_tokens", 0))
    tok_out = int(usage.get("completion_tokens", 0))

    parsed = LlmTurnOutput.model_validate(json.loads(raw_text))
    parsed.token_in = tok_in
    parsed.token_out = tok_out
    parsed.cost_inr = _estimate_inr(tok_in, tok_out)
    return parsed


async def analyze_customer_turn(
    *,
    sanitized_text: str,
    state: str,
    current_language: str,
    brand: str,
    tone: str,
    reason_code: str,
    draft_outcome: dict[str, Any] | None,
) -> LlmTurnOutput:
    """Calls Gemini Flash -> Groq fallback -> offline heuristic fallback."""
    prompt = (
        f"State: {state}\n"
        f"Brand: {brand} (tone: {tone})\n"
        f"NDR Reason: {reason_code}\n"
        f"Current language: {current_language}\n"
        f"Draft collected so far: {json.dumps(draft_outcome or {})}\n"
        f"Customer message: {sanitized_text}"
    )

    if settings.gemini_api_key:
        try:
            return await _call_gemini(prompt)
        except Exception as exc:
            print(f"[LLM WARNING] Gemini failed: {exc}")

    if settings.groq_api_key:
        try:
            return await _call_groq(prompt)
        except Exception as exc:
            print(f"[LLM WARNING] Groq failed: {exc}")

    print("[LLM INFO] Using offline heuristic fallback")
    return _heuristic_fallback(sanitized_text, state, current_language)
async def analyze_customer_turn(
    *,
    sanitized_text: str,
    state: str,
    current_language: str,
    brand: str,
    tone: str,
    reason_code: str,
    draft_outcome: dict[str, Any] | None,
) -> LlmTurnOutput:
    """Calls Gemini Flash Lite -> Groq fallback -> offline heuristic fallback."""
    if os.getenv("EVAL_OFFLINE") == "1":
        return _heuristic_fallback(sanitized_text, state, current_language)

    prompt = (
        f"State: {state}\n"
        f"Brand: {brand} (tone: {tone})\n"
        f"NDR Reason: {reason_code}\n"
        f"Current language: {current_language}\n"
        f"Draft collected so far: {json.dumps(draft_outcome or {})}\n"
        f"Customer message: {sanitized_text}"
    )

    if settings.gemini_api_key:
        try:
            return await _call_gemini(prompt)
        except Exception as exc:
            print(f"[LLM WARNING] Gemini failed: {exc}")

    if settings.groq_api_key:
        try:
            return await _call_groq(prompt)
        except Exception as exc:
            print(f"[LLM WARNING] Groq failed: {exc}")

    print("[LLM INFO] Using offline heuristic fallback")
    return _heuristic_fallback(sanitized_text, state, current_language)