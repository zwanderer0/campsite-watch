"""Expert / community-derived search + cancellation-monitoring criteria (2024–2026).

Sources synthesized (not paywalled tools):
- Campnab / ReserveCalifornia cancelation guidance: many campgrounds, all sites,
  short minimum stay, wide date range, start early, urgency rises near arrival;
  some CA cancels are site-locked until ~08:00 PT next day.
- CA State Parks booking: opens ~6 months out at 08:00 PT; cancellations re-list
  for others; late cancel / no-show rules encourage release.
- Bay Area / NorCal camper practice: Saturday night is scarcest; Fri–Sun preferred;
  tent standard sites; redwoods/shade for Portola/Henry Cowell; coastal parks
  separate; keep filters light so cancellations are not missed.

This module is the single source of truth for "expert profile" defaults used by
prefs seeding, ranking boosts, and pytest.
"""
from __future__ import annotations

from datetime import date, timedelta
import re
from typing import Any

# --- Search / filter defaults (Mountain View, two adults, tent) ---
EXPERT_PREFS: dict[str, Any] = {
    "adults": 2,
    "vehicles": 1,
    "equipment": "tent",
    "site_type": "standard_family",
    "max_drive_minutes": 90,
    # Stay lengths: experts monitor 1n aggressively for cancels; rank 2n higher
    "monitor_1_night": True,  # catches most single-night cancels
    "monitor_2_night": True,  # Fri–Sun preferred product
    "monitor_3_night": True,  # holiday long weekends
    "monitor_anytime_booking": True,  # merge adjacent nights into usable stays
    "prefer_saturday_night": True,  # hardest night to get
    "prefer_fri_sun": True,
    "prefer_drive_in": True,
    "walk_in_allowed": True,  # don't hard-exclude; rank lower
    "prefer_fire_ring": True,  # soft prefer; never reject missing data
    "prefer_redwoods": True,  # Portola / Cowell style
    "prefer_shaded": True,
    "exclude_group": False,  # owner OK with group sites
    "exclude_horse": True,
    "exclude_bike_only": True,
    "exclude_rv_only": True,
    "exclude_accessible_only": False,  # experts: filters sparingly — ADA-only rare
    "exclude_cabin": True,
    "exclude_yurt": True,
    "alert_on_new_opening": True,
    "alert_on_connection_break": True,
    "origin_zip": "94041",
    "origin_label": "Mountain View, CA",
}

# Parks in our catalog prioritized for Bay Area cancel hunting (drive-time tiers)
# Tier A: highest local demand / cancel value within ~60 min
TIER_A_PARKS = {
    "Portola Redwoods",
    "Half Moon Bay",
    "Henry Cowell",
    "Sanborn",
    "Joseph D. Grant",
    "Azalea Flat",
    "Sequoia Flat",
}
# Tier B: coastal / slightly farther still high demand
TIER_B_PARKS = {
    "New Brighton",
    "Sunset",
    "Manresa Uplands",
    "Mount Madonna",
    "Uvas Canyon",
    "Coyote Lake",
    "Dumbarton Quarry",
}
# Tier C: GGNRA hike-in / longer drive — still watch, lower default rank
TIER_C_PARKS = {
    "Kirby Cove",
    "Bicentennial",
    "Haypress",
    "Hawk",
    "Anthony Chabot",
    "Del Valle",
}

# Monitoring cadence guidance (seconds) — applied as soft schedule hints
# Continuous base poll; experts note higher value near booking open (08:00 PT)
# and in the final 14 days before arrival (most cancels).
BASE_SCAN_INTERVAL_SECONDS = 180  # 3 min — polite continuous
NEAR_TRIP_DAYS = 14  # urgency window for ranking / alert priority
RELEASE_HOUR_PT = 8  # RCA daily unlock / booking window hour


def looks_rv_only(text: str) -> bool:
    """Return true when a listing is RV-focused without tent compatibility.

    Providers use several labels for the same unsuitable inventory (for
    example ``RV Hookup Site`` rather than the literal ``RV only``).  Fail
    closed for those labels, while preserving mixed RV/tent sites and text
    that explicitly says RVs are not allowed.
    """
    normalized = " ".join(str(text or "").lower().replace("_", " ").split())
    if not normalized:
        return False
    if re.search(r"\btents?\b", normalized):
        return False
    if any(
        marker in normalized
        for marker in (
            "no rv",
            "rv not allowed",
            "rv not permitted",
            "rvs not allowed",
            "rvs not permitted",
        )
    ):
        return False
    return bool(
        re.search(r"\brv(?:s)?\b", normalized)
        or re.search(r"\bmotorhome(?:s)?\b", normalized)
        or re.search(r"\btrailer(?:s)?\s+only\b", normalized)
    )


def park_tier(campground_name: str) -> str:
    if campground_name in TIER_A_PARKS:
        return "A"
    if campground_name in TIER_B_PARKS:
        return "B"
    if campground_name in TIER_C_PARKS:
        return "C"
    return "B"


def near_trip_urgency(start: date, today: date | None = None) -> float:
    """Higher score for openings closer to today (cancel market is hottest then)."""
    today = today or date.today()
    days_out = (start - today).days
    if days_out < 0:
        return -20.0
    if days_out <= 3:
        return 25.0  # last-minute gold
    if days_out <= 7:
        return 18.0
    if days_out <= NEAR_TRIP_DAYS:
        return 12.0
    if days_out <= 30:
        return 5.0
    if days_out <= 60:
        return 2.0
    return 0.0  # far-out still watch for release-day inventory


def expert_rank_bonus(
    *,
    campground_name: str,
    start: date,
    nights: int,
    site_attributes: dict[str, Any],
    today: date | None = None,
) -> tuple[float, list[str]]:
    """Extra ranking from expert cancel-monitor strategy."""
    score = 0.0
    reasons: list[str] = []
    tier = park_tier(campground_name)
    if tier == "A":
        score += 12
        reasons.append("Tier-A Bay Area demand (+12)")
    elif tier == "B":
        score += 6
        reasons.append("Tier-B regional (+6)")
    else:
        score += 2
        reasons.append("Tier-C watchlist (+2)")

    urg = near_trip_urgency(start, today)
    if urg:
        score += urg
        reasons.append(f"near-trip urgency {urg:+.0f}")

    # Experts: short min stay surfaces more cancels; still prefer 2n product
    if nights == 1:
        score += 4
        reasons.append("1n cancel-catch (+4)")
    elif nights == 2:
        score += 8
        reasons.append("2n usable weekend (+8)")
    elif nights >= 3:
        score += 6
        reasons.append(f"{nights}n long weekend (+6)")

    blob = " ".join(str(v) for v in (site_attributes or {}).values()).lower()
    if any(x in blob for x in ("redwood", "sequoia", "grove")):
        score += 8
        reasons.append("redwoods site (+8)")
    if any(x in blob for x in ("shade", "canopy", "forest", "wooded")):
        score += 5
        reasons.append("shaded/forest (+5)")

    return score, reasons


def applies_expert_filters(site_attributes: dict[str, Any], prefs: dict[str, Any]) -> bool:
    """Hard filters: experts say apply sparingly — only clear excludes."""
    blob = " ".join(str(v) for v in (site_attributes or {}).values()).lower()
    name = str(site_attributes.get("name") or "").lower()
    text = blob + " " + name
    if prefs.get("exclude_group", False) and "group" in text:
        return False
    if prefs.get("exclude_cabin", True) and "cabin" in text:
        return False
    if prefs.get("exclude_yurt", True) and "yurt" in text:
        return False
    if prefs.get("exclude_horse", True) and ("horse" in text or "equestrian" in text):
        return False
    if prefs.get("exclude_bike_only", True) and (
        "bike only" in text or "bike-only" in text or "bike in" in text
    ):
        return False
    if prefs.get("exclude_rv_only", True) and looks_rv_only(text):
        return False
    return True
