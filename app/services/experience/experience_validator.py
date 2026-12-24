from dataclasses import dataclass
from datetime import date, timedelta

from app.services.experience.date_parser import EmploymentDateParseError, ParsedEmploymentDate, month_end, parse_employment_date


@dataclass(frozen=True)
class ValidatedEmploymentPeriod:
    status: str
    start_date: date | None
    end_date: date | None
    end_exclusive: date | None
    duration_days: int | None
    is_current: bool | None
    note: str | None = None


def normalize_employment_period(
    start_date: str | date | None,
    end_date: str | date | None,
    as_of_date: date,
    is_current: bool | None = None,
) -> ValidatedEmploymentPeriod:
    """Return an inclusive employment interval as [start, end_exclusive)."""
    try:
        parsed_start = parse_employment_date(start_date)
        parsed_end = parse_employment_date(end_date)
    except EmploymentDateParseError as exc:
        return _result("invalid", is_current, f"{exc.reason}: {exc}")

    if parsed_start is None:
        return _result("uncertain", is_current, "missing_start_date")
    if parsed_start.is_ongoing or parsed_start.value is None:
        return _result("invalid", is_current, "start_date_cannot_be_ongoing")

    start = parsed_start.value  # Month-only dates use the first of the month.
    if start > as_of_date:
        return _result("invalid", is_current, "start_date_is_in_the_future")

    ongoing_from_text = bool(parsed_end and parsed_end.is_ongoing)
    ongoing = ongoing_from_text or is_current is True
    if ongoing_from_text and is_current is False:
        return _result("uncertain", False, "current_employment_fields_conflict")

    if ongoing:
        end_exclusive = as_of_date + timedelta(days=1)
        end = as_of_date
        if parsed_end is not None and not parsed_end.is_ongoing:
            return _result("uncertain", True, "current_employment_has_a_past_end_date")
    elif parsed_end is None:
        return _result("uncertain", is_current, "missing_end_date_and_current_status")
    else:
        if parsed_end.value is None:
            return _result("invalid", is_current, "end_date_is_not_a_calendar_date")
        end = month_end(parsed_end.value) if parsed_end.precision == "month" else parsed_end.value
        if end > as_of_date:
            return _result("invalid", is_current, "end_date_is_in_the_future")
        end_exclusive = end + timedelta(days=1)

    if end < start:
        return _result("invalid", is_current, "end_date_is_before_start_date")
    return ValidatedEmploymentPeriod("included", start, end, end_exclusive, (end_exclusive - start).days, ongoing)


def _result(status: str, is_current: bool | None, note: str) -> ValidatedEmploymentPeriod:
    return ValidatedEmploymentPeriod(status, None, None, None, None, is_current, note)
