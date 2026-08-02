"""Owner's per-campground site rankings (provided 2026-07-28).

Weighted for privacy, views, tree cover, level tent space, distance from
toilets/public trails, and repeated camper comments. ``order`` is the exact
booking priority: the first listed site is the one the system should surface
first when it opens. ``avoid`` sites are down-ranked and badged so a
cancellation there is never mistaken for a prize.

Matching is by normalized site token ("Site 001" == "#1" == "1"; a trailing
"RV" suffix on provider names like "107RV" still matches "107").
"""
from __future__ import annotations

import re
from typing import Any, Optional

_TOKEN_RE = re.compile(r"[^A-Z0-9]")


def _normalize(value: str) -> str:
    token = _TOKEN_RE.sub("", str(value or "").upper())
    token = re.sub(r"^SITE", "", token)
    token = token.lstrip("0") or "0"
    return token


def _variants(value: str) -> set[str]:
    token = _normalize(value)
    variants = {token}
    if token.endswith("RV") and len(token) > 2:
        variants.add(token[:-2])
    return variants


SITE_PREFERENCES: dict[tuple[str, str], dict[str, Any]] = {
    ("recreation_gov", "232491"): {  # Kirby Cove
        "order": ["1", "4", "5", "2", "3"],
        "avoid": [],
        "summary": (
            "Site 1 is the prize (best Golden Gate view + privacy; longer "
            "carry, cliff edge). Site 4 best in wind, Site 5 for beach access."
        ),
    },
    ("recreation_gov", "272229"): {  # Bicentennial
        "order": ["3", "1", "2"],
        "avoid": [],
        "summary": (
            "Site 3: best bridge view + cypress shade. Site 1 hidden from the "
            "road. Site 2 exposed — cool weather only."
        ),
    },
    ("recreation_gov", "10067346"): {  # Haypress
        "order": ["3", "5", "2"],
        "avoid": [],
        "summary": (
            "Site 3: strongest camper recommendation, spacious pad. Site 5 "
            "secluded (may lack picnic table). Site 1 least sought after."
        ),
    },
    ("recreation_gov", "258815"): {  # Hawk
        "order": ["1", "2", "3"],
        "avoid": [],
        "summary": (
            "Site 1 stands apart — best privacy. Sites 2+3 pair well for "
            "friends; 2 is nearest the toilet."
        ),
    },
    ("reserve_california", "rca:695"): {  # Portola Redwoods
        "order": ["42", "46"],
        "avoid": [],
        "summary": (
            "Site 42: end-of-spur, large and private (limited level ground — "
            "modest tent). Site 46 large + shaded, less isolated."
        ),
    },
    ("reserve_california", "rca:655"): {  # Henry Cowell
        "order": ["69", "78", "75"],
        "avoid": ["37", "38"],
        "summary": (
            "Former campground worker recommends 69 & 78 (+ far end of that "
            "loop). 75 large/private near bathroom. Avoid 37/38: awkward "
            "parking, traffic exposure."
        ),
    },
    ("reserve_california", "rca:685"): {  # New Brighton
        "order": ["73", "75", "76", "78", "79", "82", "87", "88", "81"],
        "avoid": ["90"],
        "summary": (
            "Site 73: bluff edge, top ocean view (beach trail passes by). "
            "Other bluff sites trade a little view for less foot traffic. 81 "
            "is the non-premium fallback. Don't pay premium for 90."
        ),
    },
    ("reserve_california", "rca:652"): {  # Half Moon Bay (Francis Beach)
        "order": ["22", "47", "38", "14", "17", "13", "8"],
        "avoid": ["29"],
        "summary": (
            "Site 22: direct beach access + electricity — strongest overall. "
            "47 best RV ocean view. 38 great tent spot near the beach. Avoid 29."
        ),
    },
    ("reserve_california", "rca:726"): {  # Sunset State Beach
        "order": ["25", "31", "56", "84", "74"],
        "avoid": ["88"],
        "summary": (
            "Site 25: one of the few with an ocean view. 31 roomy favorite; "
            "56/84 great space; 74 best Pine Hollow tree seclusion. Avoid 88 "
            "(unusually small)."
        ),
    },
    ("reserve_california", "rca:672"): {  # Manresa Uplands
        "order": ["10", "1"],
        "avoid": ["35"],
        "summary": (
            "Site 10: huge, private, nice view, off the busy path — clear "
            "winner. Site 1 usable but central/louder. Avoid 35 (crowded by "
            "32-34/37). Tents only; carry gear from parking."
        ),
    },
    ("reserve_america", "anthony_chabot"): {
        "order": [
            "69", "70", "71", "72", "73",
            "13", "14", "15", "16", "17", "18", "19", "20", "21", "22",
        ],
        "avoid": [],
        "summary": (
            "Site 69: best lake view (trailside, some foot traffic); 70-73 "
            "keep the position with more peace. Walk-ins 13-22 for woods, "
            "quiet, and car separation."
        ),
    },
    ("reserve_america", "del_valle"): {
        "order": ["38", "40", "52"],
        "avoid": [],
        "summary": (
            "38 & 40 are the guide-recommended numbers. 52 shadier but near a "
            "restroom. 137 has power but a poor quiet-camping position."
        ),
    },
    ("santa_clara", "uvas_canyon"): {
        "order": ["17", "18", "14", "15", "16", "26", "27"],
        "avoid": ["21"],
        "summary": (
            "17 & 18: tucked under trees at the better end. 14-16 also prime. "
            "26+27 pair well for two families. Avoid 21."
        ),
    },
    ("santa_clara", "coyote_lake"): {
        "order": ["34", "35", "43", "44", "45", "27"],
        "avoid": ["24"],
        "summary": (
            "34 & 35: best lake views. 43-45 for seclusion + tree cover. 27 "
            "good large lakeside site. Avoid 24 in warm weather (no shade)."
        ),
    },
    ("santa_clara", "joseph_d_grant"): {
        "order": ["19", "20", "17", "18", "36", "37"],
        "avoid": [],
        "summary": (
            "19 & 20: best solitude. 17+18 an excellent adjacent pair. Snell "
            "section: 36 & 37 most private."
        ),
    },
    ("santa_clara", "sanborn"): {
        "order": ["9", "30"],
        "avoid": [],
        "summary": (
            "Site 9: beautiful and separated — the clear single-group winner. "
            "30 also private but far uphill from parking. Groups: book 1-3, "
            "4-6, or 17-19 together."
        ),
    },
    ("santa_clara", "mount_madonna"): {
        "order": ["107", "414", "415", "407"],
        "avoid": ["106", "419"],
        "summary": (
            "107: large, flat, electric + water. 414/415 roomy tent choices, "
            "407 solid fallback. Avoid 106 (trailhead traffic) and 419 "
            "(people cut through)."
        ),
    },
    ("san_mateo", "azalea_flat"): {
        "order": [
            "C25", "C9", "C11", "C13", "C15", "C17", "C19", "C21", "C23",
            "C27", "17",
        ],
        "avoid": [],
        "summary": (
            "C Loop is the best section; C25 is the standout (large, set back "
            "from the road). Odd C9-C27 occupy the stronger side. Azalea 17 "
            "has a good family review and works in winter."
        ),
    },
    ("san_mateo", "sequoia_flat"): {
        "order": ["B11"],
        "avoid": [],
        "summary": (
            "B11: flat, multiple tent positions, fire ring, deep tree cover, "
            "clean facilities nearby. Otherwise pick an outer-loop site from "
            "the reservation photos. Seasonal (Memorial Day - Oct 31)."
        ),
    },
}

# Precompute normalized lookups.
_RANKED: dict[tuple[str, str], dict[str, int]] = {}
_AVOID: dict[tuple[str, str], set[str]] = {}
for key, prefs in SITE_PREFERENCES.items():
    ranked: dict[str, int] = {}
    for position, site in enumerate(prefs["order"], start=1):
        for variant in _variants(site):
            ranked.setdefault(variant, position)
    _RANKED[key] = ranked
    avoid: set[str] = set()
    for site in prefs["avoid"]:
        avoid.update(_variants(site))
    _AVOID[key] = avoid


def site_preference(
    provider: str,
    campground_external_id: str,
    campsite_name: str = "",
    campsite_id: str = "",
) -> dict[str, Any]:
    """Return {rank, avoid} for one site; rank is None when unranked."""
    key = (provider, str(campground_external_id or ""))
    ranked = _RANKED.get(key)
    if ranked is None:
        return {"rank": None, "avoid": False}
    candidates: set[str] = set()
    for raw in (campsite_name, campsite_id):
        if raw:
            candidates.update(_variants(raw))
    rank: Optional[int] = None
    for candidate in candidates:
        position = ranked.get(candidate)
        if position is not None and (rank is None or position < rank):
            rank = position
    is_avoid = any(candidate in _AVOID.get(key, set()) for candidate in candidates)
    return {"rank": rank, "avoid": is_avoid}


def campground_pick_summary(
    provider: str, campground_external_id: str
) -> Optional[dict[str, Any]]:
    """Owner's pick order + note for one campground (None when absent)."""
    prefs = SITE_PREFERENCES.get((provider, str(campground_external_id or "")))
    if not prefs:
        return None
    return {
        "pick_order": list(prefs["order"]),
        "avoid": list(prefs["avoid"]),
        "summary": prefs["summary"],
    }
