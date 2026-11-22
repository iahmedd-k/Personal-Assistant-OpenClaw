import re
from datetime import date, timedelta
from typing import Optional


_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def parse_natural_date(value: str, today: Optional[date] = None) -> Optional[date]:
    text = value.strip().casefold()
    if not text:
        return None

    reference = today or date.today()
    text = re.sub(r"^(?:by|before|due(?:\s+on)?|on)\s+", "", text)

    if text in {"today", "tonight"}:
        return reference
    if text == "yesterday":
        return reference - timedelta(days=1)
    if text == "tomorrow":
        return reference + timedelta(days=1)

    weekday_match = re.search(
        r"\b(?:(next)\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        text,
    )
    if weekday_match:
        weekday = _WEEKDAYS[weekday_match.group(2)]
        days_ahead = (weekday - reference.weekday()) % 7
        if weekday_match.group(1) or days_ahead == 0:
            days_ahead += 7
        return reference + timedelta(days=days_ahead)

    iso_match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if iso_match:
        candidate = date(*(int(part) for part in iso_match.groups()))
        if candidate < reference:
            raise ValueError("That due date has already passed; please confirm the year.")
        return candidate

    date_match = re.search(
        r"\b(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+"
        r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
        r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)"
        r"(?:\s+(?P<year>\d{4}))?\b",
        text,
    )
    if not date_match:
        date_match = re.search(
            r"\b(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
            r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
            r"nov(?:ember)?|dec(?:ember)?)\s+"
            r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
            r"(?:\s+(?P<year>\d{4}))?\b",
            text,
        )
    if not date_match:
        return None

    month_text = date_match.group("month")[:3]
    year = int(date_match.group("year") or reference.year)
    try:
        candidate = date(year, _MONTHS[month_text], int(date_match.group("day")))
    except ValueError as exc:
        raise ValueError("That due date is not a valid calendar date.") from exc
    if not date_match.group("year") and candidate < reference:
        raise ValueError("That due date has already passed; please confirm the year.")
    if candidate < reference:
        raise ValueError("That due date has already passed.")
    return candidate


def ordinal(day: int) -> str:
    if 11 <= day % 100 <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"
