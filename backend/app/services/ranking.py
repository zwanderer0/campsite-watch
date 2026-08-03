"""Rank openings against owner preferences (Mountain View defaults)."""
from __future__ import annotations

from datetime import date
from typing import Any


def rank_opening(
    *,
    start: date,
    end: date,
    nights: int,
    site_attributes: dict[str, Any],
    drive_minutes: int | None,
    prefs: dict[str, Any],
    campground_name: str | None = None,
    provider: str | None = None,
    campground_external_id: str | None = None,
    campsite_name: str | None = None,
    campsite_id: str | None = None,
) -> tuple[float, str]:
    """Higher score is better. Returns (score, human reason)."""
    score = 0.0
    reasons: list[str] = []

    # Owner's hand-ranked site list dominates within a campground: the
    # first-listed site is the one to grab, and "avoid" sites must never
    # outrank ordinary ones.
    if provider and campground_external_id:
        from backend.app.core.site_preferences import site_preference

        preference = site_preference(
            provider,
            campground_external_id,
            campsite_name or "",
            campsite_id or "",
        )
        rank = preference["rank"]
        if preference["avoid"]:
            score -= 60
            reasons.append("owner avoid-list (-60)")
        elif rank is not None:
            bonus = max(10.0, 60.0 - 4.0 * (rank - 1))
            score += bonus
            reasons.append(f"owner pick #{rank} (+{bonus:.0f})")
    if campground_name:
        site_attributes = {**(site_attributes or {}), "_campground_name": campground_name}

    # Longer stays win outright (owner can take Friday off, so a Thu-Sun
    # three-nighter is as good as any classic weekend of the same length).
    score += 12.0 * max(0, nights - 1)
    if nights > 1:
        reasons.append(f"{nights}-night stay (+{12 * (nights - 1)})")
    if nights >= 3 and any(
        (start + __import__("datetime").timedelta(days=i)).weekday() == 3
        for i in range(nights)
    ):
        reasons.append("long weekend from Thursday")

    # Saturday night strongly preferred
    saturday_nights = [
        start + __import__("datetime").timedelta(days=i)
        for i in range(nights)
        if (start + __import__("datetime").timedelta(days=i)).weekday() == 5
    ]
    if prefs.get("prefer_saturday_night", True) and saturday_nights:
        score += 40
        reasons.append("includes Saturday night (+40)")
    elif prefs.get("prefer_saturday_night", True):
        score -= 15
        reasons.append("no Saturday night (-15)")

    # Covering the weekend is what matters, not which day you arrive: a
    # Thu-Sun stay includes Fri+Sat just as a Fri-Sun does.
    stay_weekdays = {
        (start + __import__("datetime").timedelta(days=i)).weekday()
        for i in range(nights)
    }
    if prefs.get("prefer_fri_sun", True):
        if nights >= 2 and {4, 5} <= stay_weekdays:
            score += 25
            reasons.append("covers Fri+Sat (+25)")
        elif nights >= 2 and 5 in stay_weekdays:
            score += 15
            reasons.append("includes Sat night (+15)")
        elif nights == 1 and start.weekday() == 5:
            score += 10
            reasons.append("Sat only (+10)")

    # Longer usable stays
    if nights >= 3:
        score += 15
        reasons.append(f"{nights} nights (+15)")
    elif nights == 2:
        score += 10
        reasons.append("2 nights (+10)")
    else:
        score += 3
        reasons.append("1 night (+3)")

    # Drive time from 94041
    max_drive = int(prefs.get("max_drive_minutes", 90))
    if drive_minutes is not None:
        if drive_minutes <= max_drive:
            # closer is better
            proximity = max(0, max_drive - drive_minutes)
            bonus = proximity / max(max_drive, 1) * 20
            score += bonus
            reasons.append(f"drive {drive_minutes}m within {max_drive}m (+{bonus:.0f})")
        else:
            score -= 50
            reasons.append(f"drive {drive_minutes}m exceeds {max_drive}m (-50)")

    access = str(site_attributes.get("access") or "").lower()
    if prefs.get("prefer_drive_in", True):
        if "walk" in access:
            if prefs.get("walk_in_allowed", True):
                score -= 8
                reasons.append("walk-in allowed but lower (-8)")
            else:
                score -= 100
                reasons.append("walk-in excluded (-100)")
        elif "drive" in access or access == "":
            score += 8
            reasons.append("drive-in (+8)")

    if prefs.get("prefer_fire_ring", True):
        fr = site_attributes.get("has_fire_ring")
        if fr is True:
            score += 5
            reasons.append("fire ring (+5)")
        elif fr is False:
            score -= 2
            reasons.append("no fire ring (-2)")
        # missing data does not reject

    # Equipment / tent family site soft boost
    unit = str(site_attributes.get("unit_type") or site_attributes.get("campsite_type") or "").lower()
    name_blob = " ".join(
        str(v)
        for v in [
            site_attributes.get("name"),
            site_attributes.get("facility_name"),
            site_attributes.get("loop"),
            unit,
        ]
    ).lower()
    if "tent" in unit or "standard" in unit or unit == "":
        score += 5
        reasons.append("tent/standard-friendly (+5)")
    # Soft type preference only — group is allowed when exclude_group=False
    if any(x in unit for x in ("rv", "cabin", "yurt", "horse")):
        score -= 30
        reasons.append(f"less preferred type '{unit}' (-30)")
    elif "group" in unit and prefs.get("exclude_group", False):
        score -= 30
        reasons.append(f"less preferred type '{unit}' (-30)")
    elif "group" in unit:
        score -= 5  # still slightly prefer family tent sites
        reasons.append("group site mild soft (-5)")

    if prefs.get("prefer_redwoods", True) and any(
        x in name_blob for x in ("redwood", "sequoia", "grove")
    ):
        score += 18
        reasons.append("redwoods (+18)")
    if prefs.get("prefer_shaded", True) and any(
        x in name_blob for x in ("shade", "shaded", "canopy", "forest", "wooded", "tree")
    ):
        score += 10
        reasons.append("shaded/forest (+10)")

    # Expert cancel-monitor profile (Bay Area / CA 2024–2026 practice)
    try:
        from backend.app.core.expert_criteria import expert_rank_bonus

        camp_name = str(
            site_attributes.get("campground_name")
            or site_attributes.get("facility_name")
            or ""
        )
        # campground name is passed via site_attributes when available
        bonus, bonus_reasons = expert_rank_bonus(
            campground_name=camp_name or str(site_attributes.get("_campground_name") or ""),
            start=start,
            nights=nights,
            site_attributes=site_attributes,
        )
        score += bonus
        reasons.extend(bonus_reasons)
    except Exception:
        pass

    reason = "; ".join(reasons) if reasons else "baseline"
    return score, reason


def fingerprint(
    provider: str,
    campground_id: str,
    campsite_id: str,
    start: date,
    end: date,
) -> str:
    return f"{provider}|{campground_id}|{campsite_id}|{start.isoformat()}|{end.isoformat()}"
