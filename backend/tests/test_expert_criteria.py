"""Tests for expert/community cancellation-monitor criteria (2024–2026)."""
from datetime import date, timedelta

from backend.app.core.expert_criteria import (
    EXPERT_PREFS,
    TIER_A_PARKS,
    applies_expert_filters,
    expert_rank_bonus,
    near_trip_urgency,
    park_tier,
)
from backend.app.services.ranking import rank_opening
from backend.app.services.search_window import (
    generate_weekend_windows,
    stay_length_allowed,
)


def test_expert_prefs_match_cancel_monitor_playbook():
    """Campnab-style: short min stay, all stay lengths, light excludes, Saturday bias."""
    p = EXPERT_PREFS
    assert p["monitor_1_night"] is True  # short min stay catches more cancels
    assert p["monitor_2_night"] is True
    assert p["monitor_3_night"] is True
    assert p["monitor_anytime_booking"] is True
    assert p["prefer_saturday_night"] is True
    assert p["prefer_fri_sun"] is True
    assert p["equipment"] == "tent"
    assert p["adults"] == 2
    assert p["max_drive_minutes"] == 90
    assert p["prefer_redwoods"] is True
    assert p["prefer_shaded"] is True
    # filters sparingly: fire ring soft, walk-in allowed
    assert p["prefer_fire_ring"] is True
    assert p["walk_in_allowed"] is True
    # group sites allowed; hard excludes only clear non-fits
    assert p["exclude_group"] is False
    assert p["exclude_cabin"] is True
    assert p["exclude_bike_only"] is True


def test_tier_a_includes_portola_half_moon_sanborn_memorial():
    for name in (
        "Portola Redwoods",
        "Half Moon Bay",
        "Sanborn",
        "Azalea Flat",
        "Sequoia Flat",
        "Henry Cowell",
    ):
        assert park_tier(name) == "A", name
        assert name in TIER_A_PARKS


def test_near_trip_urgency_hotter_within_two_weeks():
    today = date(2026, 8, 1)
    hot = near_trip_urgency(today + timedelta(days=5), today)
    far = near_trip_urgency(today + timedelta(days=50), today)
    last_minute = near_trip_urgency(today + timedelta(days=2), today)
    assert last_minute > hot > far
    assert last_minute >= 18


def test_expert_rank_prefers_near_term_portola_redwoods_over_far_generic():
    today = date(2026, 8, 1)
    near_start = today + timedelta(days=6)  # next weekend-ish
    # align to Friday
    while near_start.weekday() != 4:
        near_start += timedelta(days=1)
    far_start = today + timedelta(days=55)
    while far_start.weekday() != 4:
        far_start += timedelta(days=1)

    near_bonus, near_r = expert_rank_bonus(
        campground_name="Portola Redwoods",
        start=near_start,
        nights=2,
        site_attributes={"facility_name": "Portola Campground", "name": "Redwood loop"},
        today=today,
    )
    far_bonus, far_r = expert_rank_bonus(
        campground_name="Hawk",
        start=far_start,
        nights=1,
        site_attributes={"name": "Site 1", "access": "walk-in"},
        today=today,
    )
    assert near_bonus > far_bonus
    assert any("Tier-A" in r or "near-trip" in r for r in near_r)


def test_rank_opening_saturday_two_night_beats_thursday_one():
    prefs = dict(EXPERT_PREFS)
    fri = date(2026, 8, 7)  # Friday
    assert fri.weekday() == 4
    fri_sun, reason = rank_opening(
        start=fri,
        end=fri + timedelta(days=2),
        nights=2,
        site_attributes={"access": "drive-in", "_campground_name": "Portola Redwoods"},
        drive_minutes=45,
        prefs=prefs,
        campground_name="Portola Redwoods",
    )
    thu, _ = rank_opening(
        start=date(2026, 8, 6),
        end=date(2026, 8, 7),
        nights=1,
        site_attributes={"access": "walk-in", "_campground_name": "Hawk"},
        drive_minutes=75,
        prefs=prefs,
        campground_name="Hawk",
    )
    assert fri_sun > thu
    # Saturday preference and/or expert tier/urgency should push Fri–Sun ahead
    assert fri_sun > 40


def test_expert_filters_allow_group_exclude_bike_cabin():
    prefs = dict(EXPERT_PREFS)
    assert applies_expert_filters({"name": "Family tent 12"}, prefs) is True
    # Group sites are OK for this owner profile
    assert applies_expert_filters({"name": "Group Camp A"}, prefs) is True
    # RV-labelled inventory without explicit tent support is not useful.
    assert applies_expert_filters({"unit_type": "RV Hookup Site"}, prefs) is False
    # Mixed-use sites remain eligible when tent compatibility is explicit.
    assert applies_expert_filters({"unit_type": "RV / Tent Site"}, prefs) is True
    assert applies_expert_filters({"unit_type": "Bike In Campsite"}, prefs) is False
    assert applies_expert_filters({"name": "Cabin 3"}, prefs) is False
    # When exclude_group is turned on, group is filtered
    strict = {**prefs, "exclude_group": True}
    assert applies_expert_filters({"name": "Group Camp A"}, strict) is False


def test_search_windows_include_one_and_two_night_for_cancel_catch():
    """Short min stay + 2n: experts monitor both for cancel markets."""
    windows = generate_weekend_windows(
        today=date(2026, 7, 27),
        weekend_count=12,
        horizon_days=70,
        monitor_1_night=True,
        monitor_2_night=True,
        monitor_3_night=True,
        monitor_anytime_booking=True,
    )
    nights = {w.nights for w in windows}
    assert 1 in nights
    assert 2 in nights
    assert stay_length_allowed(1, EXPERT_PREFS)
    assert stay_length_allowed(2, EXPERT_PREFS)
    assert stay_length_allowed(3, EXPERT_PREFS)


def test_one_night_still_allowed_when_only_1n_enabled():
    prefs = {**EXPERT_PREFS, "monitor_1_night": True, "monitor_2_night": False, "monitor_3_night": False}
    assert stay_length_allowed(1, prefs) is True
    assert stay_length_allowed(2, prefs) is False
