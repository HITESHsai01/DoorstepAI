from datetime import date, datetime, timedelta
import re

from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')
VALID_SLOTS = ('morning', 'afternoon', 'evening')

_WEEKDAY_PATTERNS: list[tuple[int, str]] = [
    (0, r"\b(?:monday|mon|somwar|somvar|somvaar)\b|सोमवार|सोम|திங்கட்கிழமை|திங்கள்கிழமை|திங்கள்"),
    (1, r"\b(?:tuesday|tues?|mangalwar|mangalvar|mangalvaar)\b|मंगलवार|मंगल|செவ்வாய்க்கிழமை|செவ்வாய்|மங்களவார"),
    (2, r"\b(?:wednesday|wed|budhwar|budhvar|budhvaar)\b|बुधवार|बुध|புதன்கிழமை|புதன்"),
    (3, r"\b(?:thursday|thurs?|thu|guruwar|guruvar|guruvaar|brihaspatiwar|veerwar)\b|गुरुवार|बृहस्पतिवार|वीरवार|வியாழக்கிழமை|வியாழன்"),
    (4, r"\b(?:friday|fri|shukrawar|shukravar|shukravaar|shukwar)\b|शुक्रवार|शुक्र|வெள்ளிக்கிழமை|வெள்ளி"),
    (5, r"\b(?:saturday|sat|shaniwar|shanivar|shanivaar)\b|शनिवार|शनि|சனிக்கிழமை|சனி"),
    (6, r"\b(?:sunday|sun|raviwar|ravivar|ravivaar|itwar|itvaar)\b|रविवार|इतवार|ஞாயிற்றுக்கிழமை|ஞாயிறு"),
]
_WEEKDAY_REGEXES = [(wd, re.compile(pat, re.IGNORECASE)) for wd, pat in _WEEKDAY_PATTERNS]
_COMING_NEXT_RE = re.compile(r"\b(?:coming|next|agle|agla)\b|अगले|வரும்|அடுத்த", re.IGNORECASE)


def today_ist(now: datetime | None = None) -> date:
    if now:
        current = now.astimezone(IST)
    else:
        current = datetime.now(IST)
    return current.date()


def format_ist_calendar_context(*, now: datetime | None = None) -> str:
    """Formats today's IST date and the 0..3 offset calendar mapping for LLM prompts."""
    base = today_ist(now)
    parts = []
    for offset in range(4):
        d = base + timedelta(days=offset)
        label = f"{offset}={d.strftime('%a')} {d.isoformat()}"
        if d.weekday() == 6:
            label += " (Sunday not allowed)"
        parts.append(label)
    return f"Today (IST): {base.strftime('%A')}, {base.isoformat()}. Valid offsets: {', '.join(parts)}."


def extract_explicit_weekday(text: str, *, now: datetime | None = None) -> dict | None:
    """Detects an explicit weekday name (EN/Hinglish/HI/TA) and validates it via resolve_reattempt_date."""
    if not text or not text.strip():
        return None

    target_wd: int | None = None
    for wd, regex in _WEEKDAY_REGEXES:
        if regex.search(text):
            target_wd = wd
            break

    if target_wd is None:
        return None

    base = today_ist(now)
    days_ahead = (target_wd - base.weekday()) % 7
    if days_ahead == 0 and _COMING_NEXT_RE.search(text):
        days_ahead = 7

    target = base + timedelta(days=days_ahead)
    return resolve_reattempt_date(requested_date=target.isoformat(), now=now)


def resolve_reattempt_date(
    day_offset: int | None = None,
    requested_date: str | None = None,
    *,
    now: datetime | None = None,
) -> dict:
    """
    Validates a requested delivery date against IST [today, today+3] and no Sundays.
    Returns: {"valid": bool, "date": "YYYY-MM-DD", "weekday": str, "reason": str | None, "suggested_date": str | None}
    """
    base = today_ist(now)
    min_date = base
    max_date = base + timedelta(days=3)

    if requested_date:
        try:
            target = date.fromisoformat(requested_date)
        except ValueError:
            return {"valid": False, "date": None, "weekday": None, "reason": "invalid_format", "suggested_date": _next_valid_date(base).isoformat()}
    elif day_offset is not None:
        target = base + timedelta(days=day_offset)
    else:
        return {"valid": False, "date": None, "weekday": None, "reason": "missing_date", "suggested_date": _next_valid_date(base + timedelta(days=1)).isoformat()}

    # Rule 1: Must be within [today, today + 3 days]
    if target < min_date or target > max_date:
        return {
            "valid": False,
            "date": target.isoformat(),
            "weekday": target.strftime("%A"),
            "reason": "out_of_window",
            "suggested_date": _next_valid_date(min(max(target, min_date), max_date)).isoformat(),
        }

    # Rule 2: No Sundays (weekday() == 6 is Sunday in Python)
    if target.weekday() == 6:
        next_day = target + timedelta(days=1)
        suggested = next_day if next_day <= max_date else (target - timedelta(days=1))
        return {
            "valid": False,
            "date": target.isoformat(),
            "weekday": "Sunday",
            "reason": "sunday_not_allowed",
            "suggested_date": suggested.isoformat(),
        }

    return {
        "valid": True,
        "date": target.isoformat(),
        "weekday": target.strftime("%A"),
        "reason": None,
        "suggested_date": None,
    }


def _next_valid_date(d: date) -> date:
    """If d is Sunday, bump it to Monday."""
    return d + timedelta(days=1) if d.weekday() == 6 else d
