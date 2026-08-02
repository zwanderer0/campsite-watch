"""Canonical official ReserveAmerica links for configured East Bay parks."""
from __future__ import annotations

from backend.app.models.schemas import Campground

_FACILITIES: dict[str, tuple[str, str]] = {
    "anthony_chabot": ("anthony-chabot", "110004"),
    "del_valle": ("del-valle", "110003"),
    "dumbarton_quarry": (
        "dumbarton-quarry-campground-on-the-bay",
        "110750",
    ),
}


def reserveamerica_overview_url(campground: Campground) -> str:
    configured = (campground.booking_url or "").strip()
    if configured and "reserveamerica.com" in configured:
        return configured
    facility = _FACILITIES.get(campground.external_id)
    if facility:
        slug, facility_id = facility
        return (
            f"https://a1.reserveamerica.com/explore/{slug}/EB/"
            f"{facility_id}/overview"
        )
    return "https://a1.reserveamerica.com/explore/"
