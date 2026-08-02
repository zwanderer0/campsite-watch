"""Stable official Recreation.gov links.

Recreation.gov exposes durable campsite detail paths, while campground
calendar focus uses a ``startDate`` query in MM/DD/YYYY format.  A selected
multi-night stay is client-side state and cannot be restored from a public URL,
so these helpers deliberately do not claim to preselect a stay.
"""
from __future__ import annotations

from datetime import date
from urllib.parse import urlencode

OFFICIAL_ORIGIN = "https://www.recreation.gov"


def campsite_url(campsite_id: str) -> str | None:
    """Return the stable official campsite page when the ID is trustworthy."""
    normalized = str(campsite_id or "").strip()
    if not normalized.isdigit():
        return None
    return f"{OFFICIAL_ORIGIN}/camping/campsites/{normalized}"


def campground_url(facility_id: str) -> str:
    """Return the stable official campground page."""
    normalized = str(facility_id or "").strip()
    return f"{OFFICIAL_ORIGIN}/camping/campgrounds/{normalized}"


def date_focused_campground_url(facility_id: str, start: date) -> str:
    """Focus the official campground grid on a date without claiming selection."""
    query = urlencode({"startDate": start.strftime("%m/%d/%Y")})
    return f"{campground_url(facility_id)}?{query}"
