from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.experience.interval_calculator import DateInterval, interval_gaps, merge_intervals

def default_as_of_date() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


@dataclass(frozen=True)
class ExperienceSummary:
    total_days: int
    total_years: int
    remaining_months: int
    total_calendar_months: int
    remainder_days: int
    display: str
    merged_periods: list[dict]
    career_gaps: list[dict]


def calculate_experience_summary(intervals: list[DateInterval]) -> ExperienceSummary:
    merged = merge_intervals(intervals)
    total_days = sum((interval.end_exclusive - interval.start).days for interval in merged)
    parts = [calendar_duration(interval.start, interval.end_exclusive) for interval in merged]
    calendar_months = sum(months for months, _days in parts)
    remainder_days = sum(days for _months, days in parts)
    years, months = divmod(calendar_months, 12)
    display = _format_parts(years, months, remainder_days, total_days)

    merged_payload = [
        {"start_date": interval.start.isoformat(), "end_date": date.fromordinal(interval.end_exclusive.toordinal() - 1).isoformat()}
        for interval in merged
    ]
    gaps = interval_gaps(merged)
    for gap in gaps:
        gap_start = date.fromisoformat(gap["start_date"])
        gap_end_exclusive = date.fromisoformat(gap["end_date"]) + timedelta(days=1)
        gap_months, gap_days = calendar_duration(gap_start, gap_end_exclusive)
        gap["duration_months"] = gap_months
        gap["display_duration"] = _format_parts(gap_months // 12, gap_months % 12, gap_days, gap["duration_days"])
    return ExperienceSummary(total_days, years, months, calendar_months, remainder_days, display, merged_payload, gaps)


def format_interval_duration(start: date, end_exclusive: date) -> str:
    months, remainder = calendar_duration(start, end_exclusive)
    return _format_parts(months // 12, months % 12, remainder, (end_exclusive - start).days)


def calendar_duration(start: date, end_exclusive: date) -> tuple[int, int]:
    """Return complete calendar months and remaining days for [start, end)."""
    if end_exclusive <= start:
        return 0, 0
    months = (end_exclusive.year - start.year) * 12 + end_exclusive.month - start.month
    candidate = _add_months(start, months)
    if candidate > end_exclusive:
        months -= 1
        candidate = _add_months(start, months)
    return months, (end_exclusive - candidate).days


def _add_months(value: date, months: int) -> date:
    absolute = value.year * 12 + value.month - 1 + months
    year, month_zero = divmod(absolute, 12)
    month = month_zero + 1
    return date(year, month, min(value.day, monthrange(year, month)[1]))


def _format_parts(years: int, months: int, days: int, total_days: int) -> str:
    parts = []
    if years:
        parts.append(f"{years} {'year' if years == 1 else 'years'}")
    if months:
        parts.append(f"{months} {'month' if months == 1 else 'months'}")
    if days:
        parts.append(f"{days} {'day' if days == 1 else 'days'}")
    return " ".join(parts) if parts else (f"{total_days} days" if total_days else "0 days")
