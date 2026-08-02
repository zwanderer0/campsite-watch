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
