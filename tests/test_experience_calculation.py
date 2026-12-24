from datetime import date

import pytest

from app.services.experience.date_parser import EmploymentDateParseError, parse_employment_date
from app.services.experience.experience_calculator import calculate_experience_summary, format_interval_duration
from app.services.experience.experience_validator import normalize_employment_period
from app.services.experience.interval_calculator import DateInterval, interval_gaps, merge_intervals


@pytest.mark.parametrize("value,expected,precision", [
    ("January 2020", date(2020, 1, 1), "month"),
    ("Jan 2020", date(2020, 1, 1), "month"),
    ("01/2020", date(2020, 1, 1), "month"),
    ("2020-01", date(2020, 1, 1), "month"),
    ("2020-01-15", date(2020, 1, 15), "day"),
])
def test_supported_employment_date_formats(value, expected, precision):
    parsed = parse_employment_date(value)
    assert parsed.value == expected
    assert parsed.precision == precision
    assert parsed.raw == value


@pytest.mark.parametrize("value", ["Present", "Current", "Currently Working", "Currently employed"])
def test_ongoing_date_terms(value):
    parsed = parse_employment_date(value)
    assert parsed.is_ongoing is True
    assert parsed.value is None


@pytest.mark.parametrize("value,reason", [("01/02/2020", "ambiguous_date"), ("2020", "ambiguous_date"), ("2020-13", "invalid_date"), ("not a date", "invalid_date")])
def test_ambiguous_and_invalid_formats_are_not_guessed(value, reason):
    with pytest.raises(EmploymentDateParseError) as exc:
        parse_employment_date(value)
    assert exc.value.reason == reason


def test_single_month_precision_job_uses_full_calendar_months_and_keeps_original_dates():
    period = normalize_employment_period("January 2021", "December 2021", date(2026, 12, 17), False)
    assert period.status == "included"
    assert period.start_date == date(2021, 1, 1)
    assert period.end_date == date(2021, 12, 31)
    assert period.duration_days == 365
    assert format_interval_duration(period.start_date, period.end_exclusive) == "1 year"


def test_overlapping_periods_are_unioned_without_double_counting():
    a = normalize_employment_period("January 2020", "December 2022", date(2026, 12, 17), False)
    b = normalize_employment_period("January 2022", "December 2024", date(2026, 12, 17), False)
    summary = calculate_experience_summary([DateInterval(a.start_date, a.end_exclusive), DateInterval(b.start_date, b.end_exclusive)])
    assert summary.total_days == 1827  # Inclusive employment dates; includes the 2020 leap day.
    assert summary.total_years == 5
    assert summary.remaining_months == 0
    assert summary.display == "5 years"
    assert summary.merged_periods == [{"start_date": "2020-01-01", "end_date": "2024-12-31"}]


def test_fully_overlapping_duplicate_and_nested_jobs_do_not_add_days():
    periods = [
        DateInterval(date(2020, 1, 1), date(2023, 1, 1)),
        DateInterval(date(2020, 1, 1), date(2023, 1, 1)),
        DateInterval(date(2021, 1, 1), date(2022, 1, 1)),
    ]
    merged = merge_intervals(periods)
    assert merged == [DateInterval(date(2020, 1, 1), date(2023, 1, 1))]
    assert sum((item.end_exclusive - item.start).days for item in merged) == 1096


def test_adjacent_intervals_merge_and_career_gap_is_not_invented():
    periods = [DateInterval(date(2020, 1, 1), date(2020, 7, 1)), DateInterval(date(2020, 7, 1), date(2021, 1, 1))]
    assert merge_intervals(periods) == [DateInterval(date(2020, 1, 1), date(2021, 1, 1))]
    assert interval_gaps(merge_intervals(periods)) == []


def test_career_gap_uses_days_between_employment_intervals():
    periods = [DateInterval(date(2020, 1, 1), date(2022, 1, 1)), DateInterval(date(2023, 1, 1), date(2025, 1, 1))]
    gaps = interval_gaps(merge_intervals(periods))
    assert gaps == [{"start_date": "2022-01-01", "end_date": "2022-12-31", "duration_days": 365, "calculation_status": "completed"}]


def test_current_employment_uses_explicit_as_of_date():
    period = normalize_employment_period("2021-06", "Present", date(2024, 2, 29))
    assert period.status == "included"
    assert period.end_date == date(2024, 2, 29)
    assert period.end_exclusive == date(2024, 3, 1)
    assert period.is_current is True


def test_is_current_without_end_date_uses_as_of_date_and_missing_start_stays_uncertain():
    ongoing = normalize_employment_period("Jan 2022", None, date(2024, 1, 31), True)
    missing_start = normalize_employment_period(None, "Present", date(2024, 1, 31), True)
    missing_end = normalize_employment_period("Jan 2022", None, date(2024, 1, 31), False)
    assert ongoing.status == "included" and ongoing.end_date == date(2024, 1, 31)
    assert missing_start.status == "uncertain" and missing_start.start_date is None
    assert missing_end.status == "uncertain"


@pytest.mark.parametrize("start,end,as_of,expected", [
    ("2024-02-29", "2024-02-29", date(2026, 1, 1), "included"),
    ("2024-05-01", "2024-04-30", date(2026, 1, 1), "invalid"),
    ("2027-01-01", "Present", date(2026, 12, 17), "invalid"),
    ("2024-01-01", "2027-01-01", date(2026, 12, 17), "invalid"),
])
def test_leap_year_invalid_order_and_future_dates(start, end, as_of, expected):
    assert normalize_employment_period(start, end, as_of, False).status == expected


def test_conflicting_current_flag_and_end_date_is_not_silently_corrected():
    result = normalize_employment_period("2020-01", "2022-12", date(2026, 12, 17), True)
    assert result.status == "uncertain"
    assert result.note == "current_employment_has_a_past_end_date"
