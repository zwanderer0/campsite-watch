"""California dispersed / primitive camping areas within ~4.5h of Mountain View.

This catalog answers a different question from the reservation monitor: these
places are first-come or true dispersed, so there is no availability to watch.
What changes — and what decides whether the trip is worth taking — is the
CAMPFIRE RESTRICTION status published by each land manager.

Sourced from multi-agent research completed 2026-08-02 (raw findings in
RESEARCH_DISPERSED_CA.json).

IMPORTANT — the signed order governs. Agency web summaries have been observed
contradicting their own signed orders (BLM Central Coast: the summary says
fires are fine in agency rings, the signed order CAC09000-26-05 prohibits
campfires and open flame of any kind with no developed-campground carve-out).
Where they disagree this catalog follows the signed order, and the UI must
present every status as "verified <date>, confirm with the district before
lighting anything" — never as authorization.
"""
from __future__ import annotations

from typing import Any

# Status vocabulary, strictest first.
ALL_FIRES_PROHIBITED = "all_fires_prohibited"
RING_ONLY = "ring_only_developed_sites"
WOOD_FIRE_DISPERSED = "wood_fire_allowed_dispersed"
CONDITIONAL = "conditional"
UNKNOWN = "unknown"

STATUS_LABELS = {
    ALL_FIRES_PROHIBITED: "No fires at all",
    RING_ONLY: "Only in provided rings",
    WOOD_FIRE_DISPERSED: "Wood fire allowed (dispersed)",
    CONDITIONAL: "Conditional — check exact spot",
    UNKNOWN: "Unverified",
}

DISPERSED_AREAS: list[dict[str, Any]] = [
    {
        "key": "blm-central-coast",
        "display_name": "Laguna Mountain, Upper Sweetwater, Condon Peak, Williams Hill",
        "agency": "BLM Central Coast Field Office",
        "drive_hours": 3.0,
        "latitude": 36.366659,
        "longitude": -120.829371,
        "fire_status": ALL_FIRES_PROHIBITED,
        "fire_status_detail": (
            "Signed order CAC09000-26-05 (15 May 2026, in force until "
            "rescinded) prohibits building, maintaining, attending or using a "
            "campfire or open flame of any kind. There is NO exemption for "
            "agency fire rings or developed campgrounds — BLM's own web "
            "summary says otherwise and is wrong. Gas/pressurised stoves with "
            "a shut-off valve are still allowed with a California Campfire "
            "Permit; charcoal is not. Recreational target shooting is also "
            "prohibited under the same order."
        ),
        "expected_lift": "Typically mid-to-late November (2024 easing took effect 19 Nov)",
        "fire_order_url": (
            "https://www.blm.gov/programs/public-safety-and-fire/fire-and-aviation/"
            "regional-info/california/fire-restrictions"
        ),
        "signed_order_url": (
            "https://www.blm.gov/sites/default/files/docs/2026-05/"
            "CCFO_Fire_Restriction_Order_2026_508.pdf"
        ),
        "feed": "https://www.blm.gov/press-release/california/rss",
        "district_phone": "831-582-2200",
        "detection_keywords": [
            "campfire or open flame of any kind is prohibited",
            "CAC09000-26-05",
            "lifts seasonal fire restrictions",
            "eases seasonal fire restrictions",
        ],
        "top_sites": [
            {
                "name": "Upper Sweetwater Campground",
                "kind": "developed_ring_campground",
                "why": (
                    "Six widely separated sites, several tucked into oaks for "
                    "shade and privacy; level pad you park beside, ring with "
                    "grill, covered table, vault toilet. Site 2 is best "
                    "levelled; site 3 is largest but hard to level. No water."
                ),
                "car_ok": True,
            },
            {
                "name": "Laguna Mountain Campground",
                "kind": "developed_ring_campground",
                "why": "Quiet, well spaced, shaded; the easiest arrival near sunset.",
                "car_ok": True,
            },
            {
                "name": "Williams Hill",
                "kind": "primitive_campground",
                "why": (
                    "Seven pads on an open ridge with valley views and very "
                    "dark skies; dry pine and scrub oak rather than forest. "
                    "Last 5-7 miles are washboard dirt."
                ),
                "car_ok": True,
            },
        ],
        "reservable_facilities": [],
    },
    {
        "key": "blm-mother-lode",
        "display_name": "South Yuba Campground and Trail (Nevada County)",
        "agency": "BLM Mother Lode Field Office",
        "drive_hours": 3.8,
        "latitude": 39.2969,
        "longitude": -121.1372,
        "fire_status": ALL_FIRES_PROHIBITED,
        "fire_status_detail": (
            "Current Mother Lode restrictions prohibit wood fires. The "
            "surrounding South Yuba Trail dispersed area bans wood fires year "
            "round regardless of season. Campground closes seasonally 15 Oct."
        ),
        "expected_lift": "Usually with the first sustained autumn rains (Nov)",
        "fire_order_url": (
            "https://www.blm.gov/programs/public-safety-and-fire/fire-and-aviation/"
            "regional-info/california/fire-restrictions"
        ),
        "signed_order_url": "",
        "feed": "https://www.blm.gov/press-release/california/rss",
        "district_phone": "916-941-3101",
        "detection_keywords": ["Mother Lode", "fire restriction", "rescind"],
        "top_sites": [
            {
                "name": "South Yuba Campground",
                "kind": "developed_ring_campground",
                "why": (
                    "Sixteen first-come sites with tables, rings, toilets; the "
                    "South Yuba River about a mile away. Pick a pad toward the "
                    "far end, away from the entrance and toilet."
                ),
                "car_ok": True,
            }
        ],
        "reservable_facilities": [],
    },
    {
        "key": "stanislaus-108",
        "display_name": "Stanislaus NF — Hwy 108 (Niagara Creek, Eagle Meadow Rd 5N01)",
        "agency": "Stanislaus National Forest, Summit Ranger District",
        "drive_hours": 3.7,
        "latitude": 38.2408,
        "longitude": -119.9611,
        "fire_status": WOOD_FIRE_DISPERSED,
        "fire_status_detail": (
            "The strongest wood-fire option inside 4.5 hours. A dispersed wood "
            "fire appears permitted under baseline rules with a California "
            "Campfire Permit, but Stanislaus runs HAZARD-ZONE orders: fires "
            "are prohibited in the Moderate and High zones, so the exact "
            "coordinates decide legality, not the road. Confirm your point is "
            "in the Low (green) zone and on a route open on the Motor Vehicle "
            "Use Map."
        ),
        "expected_lift": "N/A — currently the least restricted area",
        "fire_order_url": "https://www.fs.usda.gov/stanislaus/alerts-notices",
        "signed_order_url": "",
        "feed": "",
        "district_phone": "209-965-3434",
        "detection_keywords": [
            "Fire Restrictions",
            "hazard zone",
            "campfires are prohibited",
            "Forest Order",
        ],
        "top_sites": [
            {
                "name": "Eagle Meadow Road 5N01 clearings",
                "kind": "dispersed_clearing",
                "why": (
                    "Established clearings in forest and meadow along the "
                    "corridor. Camp on bare compacted ground, never in meadow "
                    "or beside water. OHV traffic is the main downside."
                ),
                "car_ok": True,
            },
            {
                "name": "Niagara Creek Campground",
                "kind": "primitive_campground",
                "why": "Quieter ring sites as a fallback; the adjacent OHV campground is noisy.",
                "car_ok": True,
            },
        ],
        "reservable_facilities": [],
    },
    {
        "key": "sierra-beasore",
        "display_name": "Beasore Road 5S07 / Cold Springs Summit (borderline range)",
        "agency": "Sierra National Forest, Bass Lake Ranger District",
        "drive_hours": 4.5,
        "latitude": 37.4547,
        "longitude": -119.4808,
        "fire_status": CONDITIONAL,
        "fire_status_detail": (
            "No forest-wide seasonal campfire order was found on Sierra's "
            "current alert list, which implies baseline permit rules allow a "
            "small dispersed fire at a legal site. That is an inference from "
            "the ABSENCE of an order rather than an explicit permission, so "
            "treat it as unconfirmed until the district says yes for your road."
        ),
        "expected_lift": "N/A — no active forest-wide order found",
        "fire_order_url": "https://www.fs.usda.gov/sierra/alerts-notices",
        "signed_order_url": "",
        "feed": "",
        "district_phone": "559-877-2218",
        "detection_keywords": [
            "Fire Restrictions",
            "Forest Order",
            "campfire",
            "prohibited",
        ],
        "top_sites": [
            {
                "name": "Clearings past the Chilkoot turnoff toward Cold Springs Summit",
                "kind": "dispersed_clearing",
                "why": (
                    "Tall conifers, creeks, meadows and many side roads; "
                    "quieter than the Mammoth Pool end. Climbs to ~7,300 ft so "
                    "nights are cold."
                ),
                "car_ok": True,
            }
        ],
        "reservable_facilities": ["Chilkoot Campground"],
    },
]

# Every status in this file was verified by research on this date. The UI must
# show it so the owner can judge how much to trust it.
VERIFIED_ON = "2026-08-02"


def dispersed_areas(max_drive_hours: float = 4.5) -> list[dict[str, Any]]:
    """Areas within range, least-restricted and closest first."""
    order = {
        WOOD_FIRE_DISPERSED: 0,
        CONDITIONAL: 1,
        RING_ONLY: 2,
        ALL_FIRES_PROHIBITED: 3,
        UNKNOWN: 4,
    }
    rows = [
        {**area, "fire_status_label": STATUS_LABELS.get(area["fire_status"], "Unverified"),
         "verified_on": VERIFIED_ON}
        for area in DISPERSED_AREAS
        if area["drive_hours"] <= max_drive_hours
    ]
    rows.sort(key=lambda a: (order.get(a["fire_status"], 9), a["drive_hours"]))
    return rows
