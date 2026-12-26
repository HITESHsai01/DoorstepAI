from datetime import date, datetime, timedelta

from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')
VALID_SLOTS = ('morning','afternoon','evening')

def today_ist(now:datetime | None = None) -> date:
    if now:
        current = now.astimezone(IST)
    else:
        current = datetime.now(IST)
    return current.date()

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

