"""``working_days_between`` counts Monday–Friday after the first day, up to and including the last."""

from datetime import datetime, timedelta

from core.chat.evaluation.feedback import working_days_between


def test_matches_counting_day_by_day():
    base = datetime(2026, 10, 5, 12).astimezone()
    for offset in range(7):
        start = base + timedelta(days=offset)
        for span in range(-2, 40):
            expected = sum((start + timedelta(days=d)).weekday() < 5 for d in range(1, span + 1))
            assert working_days_between(start, start + timedelta(days=span)) == expected
