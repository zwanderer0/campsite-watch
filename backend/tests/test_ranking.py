from datetime import date

from backend.app.services.ranking import fingerprint, rank_opening


def test_saturday_preferred():
    prefs = {
        "prefer_saturday_night": True,
        "prefer_fri_sun": True,
        "prefer_drive_in": True,
        "walk_in_allowed": True,
        "prefer_fire_ring": True,
        "max_drive_minutes": 90,
    }
    fri_sun, _ = rank_opening(
        start=date(2026, 8, 7),  # Friday
        end=date(2026, 8, 9),
        nights=2,
        site_attributes={"access": "drive-in"},
        drive_minutes=40,
        prefs=prefs,
    )
    thu_only, _ = rank_opening(
        start=date(2026, 8, 6),
        end=date(2026, 8, 7),
        nights=1,
        site_attributes={"access": "walk-in"},
        drive_minutes=40,
        prefs=prefs,
    )
    assert fri_sun > thu_only


def test_fingerprint_stable():
    fp = fingerprint("recreation_gov", "232447", "1", date(2026, 8, 1), date(2026, 8, 3))
    assert fp == "recreation_gov|232447|1|2026-08-01|2026-08-03"
