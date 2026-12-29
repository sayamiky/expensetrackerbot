"""Local-time date helpers: what "today", "this week" and "this month" mean."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MONTHS_ID = [
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]
MONTHS_ID_SHORT = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
DAYS_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def today_local(tz: ZoneInfo, now: datetime | None = None) -> date:
    """Today's date in the bot's time zone (WITA by default), not UTC's."""
    now = now or datetime.now(timezone.utc)
    return now.astimezone(tz).date()


def period_range(period: str, today: date) -> tuple[date, date, str]:
    """Inclusive (start, end) dates and an Indonesian label for a summary period."""
    if period == "week":
        return today - timedelta(days=6), today, "7 hari terakhir"
    if period == "month":
        return month_range(today) + (f"Bulan ini ({MONTHS_ID[today.month - 1]} {today.year})",)
    return today, today, "Hari ini"


# Month names /month and /export accept, Indonesian and English, full or short.
_MONTH_NAMES = {
    **{name.lower(): number for number, name in enumerate(MONTHS_ID, start=1)},
    **{name.lower(): number for number, name in enumerate(MONTHS_ID_SHORT, start=1)},
    "january": 1, "february": 2, "peb": 2, "march": 3, "may": 5, "june": 6, "july": 7,
    "august": 8, "aug": 8, "agt": 8, "october": 10, "oct": 10, "nop": 11, "december": 12, "dec": 12,
}
_PREVIOUS_MONTH_WORDS = {"last", "lalu", "kemarin", "prev"}


def parse_month(args: list[str], today: date) -> date | None:
    """The first day of the month named by a command's arguments.

    Accepts nothing (this month), "lalu"/"last" (previous month), "2026-10",
    or a month name with an optional year ("oktober", "okt 2025"). A name
    without a year means its most recent occurrence, never a future month.
    Returns None when the arguments are not a month.
    """
    words = [word.lower() for word in args]
    if not words:
        return today.replace(day=1)
    if words == ["bulan", "lalu"] or (len(words) == 1 and words[0] in _PREVIOUS_MONTH_WORDS):
        return previous_month(today)
    if len(words) == 1 and "-" in words[0]:
        try:
            return date.fromisoformat(f"{words[0]}-01")
        except ValueError:
            return None
    if len(words) in (1, 2) and words[0] in _MONTH_NAMES:
        month = _MONTH_NAMES[words[0]]
        if len(words) == 2:
            if not (words[1].isdigit() and len(words[1]) == 4):
                return None
            return date(int(words[1]), month, 1)
        year = today.year if month <= today.month else today.year - 1
        return date(year, month, 1)
    return None


def previous_month(today: date) -> date:
    """First day of the month before ``today``'s."""
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def parse_period(args: list[str], today: date) -> tuple[date, date, str] | None:
    """(start, end, label) for /top and /find: nothing means this month,
    "week"/"minggu" the last 7 days, otherwise anything parse_month takes."""
    words = [word.lower() for word in args]
    if words in (["week"], ["minggu"], ["minggu", "ini"]):
        return period_range("week", today)
    first_day = parse_month(args, today)
    if first_day is None:
        return None
    return month_range(first_day) + (month_label(first_day, today),)


def month_label(first_day: date, today: date) -> str:
    """"Bulan ini (Desember 2026)" for the current month, else "Oktober 2026"."""
    name = f"{MONTHS_ID[first_day.month - 1]} {first_day.year}"
    return f"Bulan ini ({name})" if (first_day.year, first_day.month) == (today.year, today.month) else name


def month_range(day: date) -> tuple[date, date]:
    """First and last day of ``day``'s calendar month."""
    start = day.replace(day=1)
    next_month = (start + timedelta(days=32)).replace(day=1)
    return start, next_month - timedelta(days=1)


def format_long_date(day: date) -> str:
    """e.g. "Senin, 2 Nov 2026"."""
    return f"{DAYS_ID[day.weekday()]}, {day.day} {MONTHS_ID_SHORT[day.month - 1]} {day.year}"
