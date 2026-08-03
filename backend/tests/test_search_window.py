from datetime import date

from backend.app.services.search_window import (
    combine_adjacent_nights,
    generate_weekend_windows,
)


def test_generates_at_least_12_weekends_and_two_months():
    windows = generate_weekend_windows(today=date(2026, 7, 27), weekend_count=12, horizon_days=70)
    assert len(windows) >= 12
    fridays = {w.start for w in windows if w.start.weekday() == 4}
    # roughly 12 distinct weekend fridays in range
    assert len(fridays) >= 10
    labels = {w.label for w in windows}
    assert "fri_sun" in labels or any(w.nights == 2 and w.start.weekday() == 4 for w in windows)
    assert any(w.nights == 1 for w in windows)
    last = max(w.end for w in windows)
    assert (last - date(2026, 7, 27)).days >= 55


def test_combine_adjacent_nights():
    merged = combine_adjacent_nights(
        {
            "A": {date(2026, 8, 7), date(2026, 8, 8), date(2026, 8, 10)},
            "B": {date(2026, 8, 7)},
        }
    )
    assert ("A", date(2026, 8, 7), date(2026, 8, 9)) in merged
    assert ("A", date(2026, 8, 10), date(2026, 8, 11)) in merged
    assert ("B", date(2026, 8, 7), date(2026, 8, 8)) in merged


def test_thursday_long_weekend_shapes_and_sunday_singles():
    """Owner takes Friday off: Thu-Sun and Thu-Fri must be actionable."""
    from datetime import date

    from backend.app.services.search_window import useful_stay_windows

    # Thu 2026-08-06 .. Sun 2026-08-09 all open for one site.
    nights = {
        "s1": {
            date(2026, 8, 6),  # Thu
            date(2026, 8, 7),  # Fri
            date(2026, 8, 8),  # Sat
            date(2026, 8, 9),  # Sun
        }
    }
    shapes = {
        (start.isoformat(), (end - start).days)
        for _site, start, end in useful_stay_windows(nights)
    }

    assert ("2026-08-06", 3) in shapes  # Thu+Fri+Sat, checkout Sunday
    assert ("2026-08-06", 2) in shapes  # Thu+Fri, checkout Saturday
    assert ("2026-08-07", 2) in shapes  # classic Fri+Sat still there
    assert ("2026-08-08", 1) in shapes  # Sat only still there
    assert ("2026-08-09", 1) in shapes  # Sunday single is browsable

    # A midweek single is still not a useful stay.
    midweek = useful_stay_windows({"s2": {date(2026, 8, 4)}})  # Tuesday
    assert midweek == []


def test_longer_stays_outrank_shorter_ones_regardless_of_start_day():
    from datetime import date

    from backend.app.services.ranking import rank_opening

    common = dict(
        site_attributes={},
        drive_minutes=40,
        prefs={},
        campground_name="Portola Redwoods",
    )
    thu_sun, reason = rank_opening(
        start=date(2026, 8, 6), end=date(2026, 8, 9), nights=3, **common
    )
    fri_sun, _ = rank_opening(
        start=date(2026, 8, 7), end=date(2026, 8, 9), nights=2, **common
    )
    assert thu_sun > fri_sun
    assert "3-night stay" in reason
