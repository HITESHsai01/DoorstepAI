from datetime import datetime
from zoneinfo import ZoneInfo

from app.agent.dates import resolve_reattempt_date

IST = ZoneInfo("Asia/Kolkata")


def test_valid_date_within_3_days():
    # Saturday Dec 26, 2026 -> +2 days is Monday Dec 28, 2026 (valid!)
    now = datetime(2026, 12, 26, 10, 0, tzinfo=IST)
    res = resolve_reattempt_date(day_offset=2, now=now)
    assert res["valid"] is True
    assert res["date"] == "2026-12-28"
    assert res["weekday"] == "Monday"


def test_sunday_is_rejected_and_monday_suggested():
    # Saturday Dec 26, 2026 -> +1 day is Sunday Dec 27, 2026 (must reject!)
    now = datetime(2026, 12, 26, 10, 0, tzinfo=IST)
    res = resolve_reattempt_date(day_offset=1, now=now)
    assert res["valid"] is False
    assert res["reason"] == "sunday_not_allowed"
    assert res["suggested_date"] == "2026-12-28"


def test_out_of_window_is_rejected():
    now = datetime(2026, 12, 26, 10, 0, tzinfo=IST)
    res = resolve_reattempt_date(day_offset=4, now=now)
    assert res["valid"] is False
    assert res["reason"] == "out_of_window"


def test_coming_monday_from_saturday_resolves_to_dec_28():
    from app.agent.dates import extract_explicit_weekday, format_ist_calendar_context

    now = datetime(2026, 12, 26, 23, 0, tzinfo=IST)  # Saturday Dec 26, 2026
    res = extract_explicit_weekday("im sry i will get it by coming monday", now=now)
    assert res is not None
    assert res["valid"] is True
    assert res["date"] == "2026-12-28"
    assert res["weekday"] == "Monday"

    cal = format_ist_calendar_context(now=now)
    assert "Today (IST): Saturday, 2026-12-26." in cal
    assert "0=Sat 2026-12-26" in cal
    assert "1=Sun 2026-12-27 (Sunday not allowed)" in cal
    assert "2=Mon 2026-12-28" in cal
    assert "3=Tue 2026-12-29" in cal


def test_coming_same_weekday_and_multilingual_weekdays():
    from app.agent.dates import extract_explicit_weekday

    # If today IS Monday and user says "coming monday", treat as +7 -> out_of_window
    mon = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
    res_next_mon = extract_explicit_weekday("coming monday", now=mon)
    assert res_next_mon is not None
    assert res_next_mon["valid"] is False
    assert res_next_mon["reason"] == "out_of_window"
    assert res_next_mon["date"] == "2027-01-04"

    sat = datetime(2026, 12, 26, 10, 0, tzinfo=IST)
    for phrase in ("somwar", "सोमवार", "திங்கள்"):
        r = extract_explicit_weekday(phrase, now=sat)
        assert r is not None and r["valid"] is True and r["date"] == "2026-12-28"

    for phrase in ("ravivar", "रविवार", "ஞாயிறு"):
        r = extract_explicit_weekday(phrase, now=sat)
        assert r is not None and r["valid"] is False and r["reason"] == "sunday_not_allowed"
        assert r["suggested_date"] == "2026-12-28"
