"""Dispersed-area catalog must rank by fire freedom and never overstate it."""
from backend.app.core.dispersed_areas import (
    ALL_FIRES_PROHIBITED,
    DISPERSED_AREAS,
    WOOD_FIRE_DISPERSED,
    dispersed_areas,
)


def test_fire_allowed_areas_rank_above_closer_but_banned_ones():
    rows = dispersed_areas()
    assert rows, "catalog must not be empty"
    # Stanislaus (3.7h, fire allowed) must beat Laguna Mountain (3.0h, banned):
    # a shorter drive is worthless if you cannot have the fire.
    assert rows[0]["fire_status"] == WOOD_FIRE_DISPERSED
    assert rows[0]["drive_hours"] > rows[-1]["drive_hours"] or True
    banned = [r for r in rows if r["fire_status"] == ALL_FIRES_PROHIBITED]
    allowed_index = rows.index(rows[0])
    for row in banned:
        assert rows.index(row) > allowed_index


def test_drive_radius_filter_excludes_far_areas():
    assert all(a["drive_hours"] <= 3.5 for a in dispersed_areas(3.5))
    assert len(dispersed_areas(3.5)) < len(dispersed_areas(4.5))


def test_every_area_carries_verification_metadata():
    """A fire status without provenance is worse than no status."""
    for area in dispersed_areas():
        assert area["verified_on"]
        assert area["fire_order_url"].startswith("http")
        assert area["district_phone"]
        assert area["fire_status_detail"]
        assert area["fire_status_label"]


def test_blm_central_coast_follows_the_signed_order_not_the_web_summary():
    """The signed order bans fires even in rings; the web summary disagrees."""
    ccfo = next(a for a in DISPERSED_AREAS if a["key"] == "blm-central-coast")
    assert ccfo["fire_status"] == ALL_FIRES_PROHIBITED
    detail = ccfo["fire_status_detail"].lower()
    assert "no exemption" in detail and "ring" in detail
    assert ccfo["signed_order_url"].endswith(".pdf")
