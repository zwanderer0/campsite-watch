"""Generate weekend search windows for the next ~2 months / 12 weekends."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable
from zoneinfo import ZoneInfo

# Explicit holiday Mondays near Mountain View camping season
KNOWN_HOLIDAY_MONDAYS: set[date] = {
    date(2026, 5, 25),
    date(2026, 7, 3),
    date(2026, 9, 7),
    date(2026, 10, 12),
    date(2026, 11, 11),
    date(2026, 11, 26),
    date(2027, 5, 31),
    date(2027, 7, 5),
    date(2027, 9, 6),
    date(2027, 10, 11),
    date(2027, 11, 11),
    date(2027, 11, 25),
}


@dataclass(frozen=True)
class StayWindow:
    """Inclusive check-in, exclusive check-out (nights = end - start)."""

    start: date
    end: date
    label: str

    @property
    def nights(self) -> int:
        return (self.end - self.start).days

    def night_dates(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range(self.nights)]


def datetime_today(tz_name: str = "America/Los_Angeles") -> date:
    return datetime.now(ZoneInfo(tz_name)).date()


def _next_friday(from_day: date) -> date:
    if from_day.weekday() == 4:
        return from_day
    if from_day.weekday() == 5:
        return from_day + timedelta(days=6)
    if from_day.weekday() == 6:
        return from_day + timedelta(days=5)
    return from_day + timedelta(days=(4 - from_day.weekday()))


def generate_weekend_windows(
    today: date | None = None,
    weekend_count: int = 12,
    horizon_days: int = 70,
    tz_name: str = "America/Los_Angeles",
    *,
    monitor_1_night: bool = True,
    monitor_2_night: bool = True,
    monitor_3_night: bool = True,
    monitor_anytime_booking: bool = True,
) -> list[StayWindow]:
    """Next ~12 weekends / two months.

    Always collects inventory nights across Fri/Sat for cancellation detection.
    Stay windows returned for ranking/alerts depend on 1/2/3-night toggles.
    """
    if today is None:
        today = datetime_today(tz_name)

    horizon_end = today + timedelta(days=horizon_days)
    windows: list[StayWindow] = []
    seen_ranges: set[tuple[date, date]] = set()

    friday = _next_friday(today)
    weekends = 0
    while weekends < weekend_count or friday <= horizon_end:
        if friday > horizon_end and weekends >= weekend_count:
            break

        thursday = friday - timedelta(days=1)
        saturday = friday + timedelta(days=1)
        sunday = friday + timedelta(days=2)
        monday = friday + timedelta(days=3)

        candidates: list[StayWindow] = []

        # Always probe inventory nights (for anytime cancellation detection).
        # Thursday and Sunday are probed too: the owner can start a long
        # weekend on Thursday evening, and Sunday nights are surfaced in
        # browse even though they never raise an alert.
        if monitor_anytime_booking or monitor_1_night:
            candidates.append(StayWindow(thursday, friday, "thu_only"))
            candidates.append(StayWindow(friday, friday + timedelta(days=1), "fri_only"))
            candidates.append(StayWindow(saturday, saturday + timedelta(days=1), "sat_only"))
            candidates.append(StayWindow(sunday, monday, "sun_only"))

        if monitor_1_night:
            candidates.append(StayWindow(saturday, sunday, "sat_sun"))
            candidates.append(StayWindow(friday, saturday, "fri_sat"))

        if monitor_2_night:
            candidates.append(StayWindow(friday, sunday, "fri_sun"))

        if monitor_3_night and (
            monday in KNOWN_HOLIDAY_MONDAYS
            or (monday.month, monday.day)
            in {(5, 25), (5, 31), (9, 6), (9, 7), (10, 11), (10, 12)}
        ):
            candidates.append(StayWindow(friday, monday, "fri_mon_holiday"))

        # Also offer Fri–Mon as optional 3-night when user wants 3n anytime weekends
        if monitor_3_night and monitor_anytime_booking:
            candidates.append(StayWindow(friday, monday, "fri_mon"))

        for w in candidates:
            if w.end <= today:
                continue
            if w.start > horizon_end + timedelta(days=3):
                continue
            key = (w.start, w.end)
            if key in seen_ranges:
                continue
            seen_ranges.add(key)
            windows.append(w)

        weekends += 1
        friday = friday + timedelta(days=7)
        if weekends > 20:
            break

    windows.sort(key=lambda w: (w.start, w.nights))
    return windows


def inventory_nights_from_windows(windows: Iterable[StayWindow]) -> list[date]:
    nights: set[date] = set()
    for w in windows:
        nights.update(w.night_dates())
    return sorted(nights)


def stay_length_allowed(nights: int, prefs: dict) -> bool:
    """Whether an opening of N nights matches UI 1/2/3-night toggles."""
    if nights <= 0:
        return False
    if nights == 1:
        return bool(prefs.get("monitor_1_night", True))
    if nights == 2:
        return bool(prefs.get("monitor_2_night", True))
    # 3+ nights
    return bool(prefs.get("monitor_3_night", True))


def combine_adjacent_nights(
    site_nights: dict[str, set[date]],
) -> list[tuple[str, date, date]]:
    """Merge adjacent available nights at the same campsite into multi-night stays."""
    merged: list[tuple[str, date, date]] = []
    for site_id, nights in site_nights.items():
        if not nights:
            continue
        ordered = sorted(nights)
        run_start = ordered[0]
        prev = ordered[0]
        for d in ordered[1:]:
            if d == prev + timedelta(days=1):
                prev = d
                continue
            merged.append((site_id, run_start, prev + timedelta(days=1)))
            run_start = d
            prev = d
        merged.append((site_id, run_start, prev + timedelta(days=1)))
    return merged


def useful_stay_windows(
    site_nights: dict[str, set[date]],
    *,
    allow_1_night: bool = True,
    allow_2_night: bool = True,
    allow_3_night: bool = True,
) -> list[tuple[str, date, date]]:
    """Expand contiguous inventory into every useful weekend sub-window.

    A maximal Fri-Sun run is not one decision: Friday alone, Saturday alone,
    Fri-Sun, and (on long weekends) Sat-Mon may each be actionable. Generate
    those alternatives from one per-night snapshot without repeating provider
    requests. Sunday-only and weekday-only singles are intentionally omitted.
    """
    out: set[tuple[str, date, date]] = set()
    allowed_lengths = {
        length
        for length, enabled in (
            (1, allow_1_night),
            (2, allow_2_night),
            (3, allow_3_night),
        )
        if enabled
    }
    if not allowed_lengths:
        return []

    for site_id, nights in site_nights.items():
        ordered = sorted(nights)
        if not ordered:
            continue
        night_set = set(ordered)
        for start in ordered:
            for length in sorted(allowed_lengths):
                stay_nights = [start + timedelta(days=i) for i in range(length)]
                if not all(d in night_set for d in stay_nights):
                    continue
                # Actionable shapes for an owner who can take Friday off:
                #  - 1 night: Fri or Sat (Sunday singles are added below as
                #    browse-only options; weekday singles stay out)
                #  - 2 nights: must include Sat (Fri-Sat, Sat-Sun) OR be the
                #    Thu+Fri pair, i.e. arrive Thursday evening, out Saturday
                #  - 3 nights: must include Sat, which covers Thu-Sun and
                #    Fri-Mon holiday blocks
                weekdays = {d.weekday() for d in stay_nights}
                if length == 1 and start.weekday() not in {4, 5, 6}:
                    continue
                if length == 2 and 5 not in weekdays and weekdays != {3, 4}:
                    continue
                if length == 3 and 5 not in weekdays:
                    continue
                out.add((site_id, start, start + timedelta(days=length)))
    return sorted(out, key=lambda row: (row[1], (row[2] - row[1]).days, row[0]))
