from calendar import monthrange
from dataclasses import dataclass
from datetime import date
import re


ONGOING_RE = re.compile(r"\b(present|current|currently\s+working|currently\s+employed|ongoing|to\s+date)\b", re.IGNORECASE)
MONTH_NAMES = {
    name.casefold(): number
    for number, names in enumerate(
        (("January", "Jan"), ("February", "Feb"), ("March", "Mar"), ("April", "Apr"),
         ("May",), ("June", "Jun"), ("July", "Jul"), ("August", "Aug"),
         ("September", "Sep", "Sept"), ("October", "Oct"), ("November", "Nov"), ("December", "Dec")),
        start=1,
    )
    for name in names
}


class EmploymentDateParseError(ValueError):
    def __init__(self, message: str, *, reason: str = "invalid_date"):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class ParsedEmploymentDate:
    raw: str
    value: date | None
    precision: str
    is_ongoing: bool = False


def parse_employment_date(value: str | date | None) -> ParsedEmploymentDate | None:
    """Parse supported resume date forms without guessing ambiguous locale formats."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, date):
        return ParsedEmploymentDate(value.isoformat(), value, "day")
    if not isinstance(value, str):
        raise EmploymentDateParseError("employment date must be text or a date")
    raw = value
    text = value.strip().strip(".,; ")
    if ONGOING_RE.search(text):
        return ParsedEmploymentDate(raw, None, "ongoing", True)

    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return ParsedEmploymentDate(raw, date(*(int(part) for part in match.groups())), "day")
        except ValueError as exc:
            raise EmploymentDateParseError("invalid ISO employment date") from exc

    match = re.fullmatch(r"(\d{4})-(\d{1,2})", text)
    if match:
        year, month = map(int, match.groups())
        return _month_date(raw, year, month)

    match = re.fullmatch(r"(\d{1,2})/(\d{4})", text)
    if match:
        month, year = map(int, match.groups())
        return _month_date(raw, year, month)

    match = re.fullmatch(r"([A-Za-z]+)\s+(\d{4})", text)
    if match:
        month_name, year_text = match.groups()
        month = MONTH_NAMES.get(month_name.casefold())
        if month is None:
            raise EmploymentDateParseError("unrecognized month name")
        return _month_date(raw, int(year_text), month)

    if re.fullmatch(r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}", text):
        raise EmploymentDateParseError("ambiguous numeric date; use an unambiguous ISO date", reason="ambiguous_date")
    if re.fullmatch(r"\d{4}", text):
        raise EmploymentDateParseError("year-only employment date is ambiguous", reason="ambiguous_date")
    raise EmploymentDateParseError("unsupported employment date format")


def _month_date(raw: str, year: int, month: int) -> ParsedEmploymentDate:
    if year < 1 or month < 1 or month > 12:
        raise EmploymentDateParseError("month or year is outside the valid range")
    return ParsedEmploymentDate(raw, date(year, month, 1), "month")


def month_end(value: date) -> date:
    return date(value.year, value.month, monthrange(value.year, value.month)[1])
