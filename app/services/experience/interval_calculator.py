from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class DateInterval:
    start: date
    end_exclusive: date


def merge_intervals(intervals: list[DateInterval]) -> list[DateInterval]:
    """Merge overlapping and adjacent half-open intervals; return sorted union."""
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda item: (item.start, item.end_exclusive))
    merged = [ordered[0]]
    for interval in ordered[1:]:
        last = merged[-1]
        if interval.start <= last.end_exclusive:
            if interval.end_exclusive > last.end_exclusive:
                merged[-1] = DateInterval(last.start, interval.end_exclusive)
        else:
            merged.append(interval)
    return merged


def interval_gaps(intervals: list[DateInterval]) -> list[dict]:
    gaps = []
    for previous, following in zip(intervals, intervals[1:]):
        if following.start > previous.end_exclusive:
            gap_start = previous.end_exclusive
            gap_end = date.fromordinal(following.start.toordinal() - 1)
            gaps.append({"start_date": gap_start.isoformat(), "end_date": gap_end.isoformat(),
                         "duration_days": (following.start - gap_start).days, "calculation_status": "completed"})
    return gaps
