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