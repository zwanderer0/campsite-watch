"""Display helpers: weekday labels, deep booking links, site tags."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Optional
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from backend.app.providers.recreation_gov_links import (
    campsite_url as recreation_gov_campsite_url,
    date_focused_campground_url,
)

DOW = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def format_day(d: date) -> str:
    return f"{DOW[d.weekday()]} {MONTH[d.month - 1]} {d.day}"


def format_day_short(d: date) -> str:
    return f"{DOW[d.weekday()]} {d.month}/{d.day}"


def days_in_stay(start: date, nights: int) -> list[date]:
    return [start + timedelta(days=i) for i in range(max(0, nights))]


def stay_label(start: date, end: date, nights: int) -> str:
    if nights <= 0:
        return format_day(start)
    last_night = end - timedelta(days=1)
    if nights == 1:
        return f"{format_day(start)} (1n)"
    return f"{DOW[start.weekday()]}–{DOW[last_night.weekday()]} {MONTH[start.month - 1]} {start.day}–{last_night.day} ({nights}n)"


def site_tags(attrs: dict[str, Any], name: str = "") -> list[str]:
    blob = " ".join(str(v) for v in (attrs or {}).values()) + " " + (name or "")
    blob = blob.lower()
    tags: list[str] = []
    if any(x in blob for x in ("redwood", "sequoia", "grove", "coastal redwood")):
        tags.append("redwoods")
    if any(x in blob for x in ("shade", "shaded", "canopy", "forest", "wooded", "tree")):
        tags.append("shaded")
    if "walk" in blob or "hike" in blob:
        tags.append("walk-in")
    if "drive" in blob:
        tags.append("drive-in")
    return tags


def fire_ring_value(attrs: dict[str, Any]) -> Optional[bool]:
    """Return only explicit or amenity-text fire-ring evidence.

    Looking for ``"fire"`` in the serialized dictionary is unsafe because the
    key ``has_fire_ring`` itself is present even when its value is unknown.
    """

    for key in ("has_fire_ring", "fire_ring", "has_fire_pit", "fire_pit"):
        value = attrs.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "yes", "present", "available"}:
                return True
            if normalized in {"false", "no", "none", "not available"}:
                return False

    amenity_blob = " ".join(
        str(attrs.get(key) or "")
        for key in (
            "amenities",
            "features",
            "facilities",
            "description",
            "site_amenities",
        )
    ).lower()
    if re.search(r"\b(?:no|without)\s+(?:a\s+)?fire\s*(?:ring|pit)\b", amenity_blob):
        return False
    if re.search(r"\bfire\s*(?:ring|pit)\b", amenity_blob):
        return True
    return None


def booking_link(
    *,
    provider: str,
    booking_url: str,
    campground_external_id: str,
    campsite_id: str,
    campsite_name: str,
    start: Optional[date],
    end: Optional[date],
    attributes: Optional[dict[str, Any]] = None,
    campground_attributes: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Best-effort deep link. Never invents a cart/checkout URL."""
    attrs = attributes or {}
    cg_attrs = campground_attributes or {}
    base = booking_url or ""
    note = "Opens official reservation page — confirm site and dates there."

    if provider == "recreation_gov":
        fid = str(cg_attrs.get("facility_id") or campground_external_id)
        exact_site_url = recreation_gov_campsite_url(campsite_id)
        if exact_site_url:
            return {
                "url": exact_site_url,
                "note": (
                    "Opens the exact official Recreation.gov campsite. "
                    "Select the displayed trip dates on the official page."
                ),
                "deep": True,
                "quality": "site_only",
            }
        if start and fid:
            url = date_focused_campground_url(fid, start)
            note = (
                "Opens the official Recreation.gov campground grid focused on "
                "the requested start date; select the displayed stay there."
            )
            quality = "date_focused"
        else:
            url = base or f"https://www.recreation.gov/camping/campgrounds/{fid}"
            quality = "park_only"
        return {
            "url": url,
            "note": note,
            "deep": True,
            "quality": quality,
        }

    if provider == "reserve_california":
        public_href = str(attrs.get("official_booking_href") or "").strip()
        if public_href:
            parts = urlsplit(public_href)
            hostname = (parts.hostname or "").lower()
            if hostname == "reservecalifornia.com" or hostname.endswith(
                ".reservecalifornia.com"
            ):
                query = dict(parse_qsl(parts.query, keep_blank_values=True))
                if start:
                    query["date"] = start.isoformat()
                if start and end:
                    query["night"] = str(max(1, (end - start).days))
                url = urlunsplit(
                    (
                        parts.scheme or "https",
                        parts.netloc,
                        parts.path,
                        urlencode(query),
                        parts.fragment,
                    )
                )
                return {
                    "url": url,
                    "note": (
                        "Opens the exact official campground and dates; "
                        f"confirm {campsite_name} before booking."
                    ),
                    "deep": True,
                    "quality": "facility_and_dates",
                }
        place_id = cg_attrs.get("place_id")
        facility_id = attrs.get("facility_id") or (
            (cg_attrs.get("facility_ids") or [None])[0]
        )
        # Public SPA deep link pattern used by ReserveCalifornia Web
        if place_id:
            # Facility grid for the place; user still picks unit
            q = {"placeId": place_id}
            if facility_id:
                q["facilityId"] = facility_id
            unit_id = attrs.get("unit_id")
            if not unit_id and ":" in campsite_id:
                unit_id = campsite_id.split(":", 1)[1]
            if unit_id:
                q["unitId"] = unit_id
            if start:
                q["arrivalDate"] = start.isoformat()
            if end:
                q["departureDate"] = end.isoformat()
            url = f"https://www.reservecalifornia.com/Web/#!park/{place_id}"
            if facility_id:
                url = f"https://www.reservecalifornia.com/Web/#!facility/{facility_id}"
            # Query belongs to the SPA hash route. It carries the exact context
            # while remaining a reversible handoff to the official site.
            url = f"{url}?{urlencode(q)}"
            exact = bool(unit_id and start and end)
            note = (
                "Opens ReserveCalifornia with site and dates carried in the official URL; "
                "confirm before booking."
                if exact
                else "Opens ReserveCalifornia with park/facility and dates prefilled when supported."
            )
            return {
                "url": url,
                "note": note,
                "deep": True,
                "quality": "site_and_dates" if exact else "date_prefilled",
            }
        return {
            "url": base or "https://www.reservecalifornia.com/",
            "note": note,
            "deep": False,
            "quality": "park_only",
        }

    if provider == "san_mateo":
        url = (
            cg_attrs.get("itinio_url")
            or base
            or "https://secure.itinio.com/sanmateo/memorial-park"
        )
        return {
            "url": url,
            "note": "Opens Memorial Park booking (Itinio). Pass CAPTCHA if shown, then pick site/dates.",
            "deep": True,
            "quality": "park_only",
        }

    if provider == "santa_clara":
        return {
            "url": (
                base
                if "/reservation/camping/" in base
                else "https://gooutsideandplay.org/reservation/camping/index.asp"
            ),
            "note": "Opens the official Santa Clara County camping search — confirm the park and dates.",
            "deep": False,
            "quality": "park_only",
        }

    if provider == "reserve_america":
        official_href = str(
            attrs.get("official_booking_href") or base or ""
        ).strip()
        parts = urlsplit(official_href)
        path_segments = [
            segment for segment in parts.path.split("/") if segment
        ]
        site_path_id = (
            path_segments[-2]
            if len(path_segments) >= 2
            and path_segments[-1].lower() == "campsite-booking"
            and path_segments[-2].isdigit()
            else ""
        )
        if (
            (parts.hostname or "").lower() == "a1.reserveamerica.com"
            and parts.scheme.lower() == "https"
            and site_path_id
            and site_path_id == str(campsite_id)
            and start is not None
            and end is not None
            and end > start
        ):
            query = dict(parse_qsl(parts.query, keep_blank_values=True))
            query["availStartDate"] = start.isoformat()
            query["arrivalDate"] = start.isoformat()
            query["lengthOfStay"] = str((end - start).days)
            url = urlunsplit(
                (
                    "https",
                    "a1.reserveamerica.com",
                    parts.path,
                    urlencode(query),
                    "",
                )
            )
            return {
                "url": url,
                "note": (
                    "Opens the exact official ReserveAmerica site and dates; "
                    "confirm details before booking."
                ),
                "deep": True,
                "quality": "site_and_dates",
            }

        slug = str(cg_attrs.get("ra_slug") or "").strip()
        contract = str(cg_attrs.get("ra_contract_code") or "").strip()
        facility = str(cg_attrs.get("ra_facility_id") or "").strip()
        if (
            slug
            and contract
            and facility.isdigit()
            and start is not None
            and end is not None
            and end > start
        ):
            query = urlencode(
                {
                    "arrivalDate": start.isoformat(),
                    "lengthOfStay": (end - start).days,
                    "availStartDate": start.isoformat(),
                    "pageNumber": 0,
                }
            )
            return {
                "url": (
                    "https://a1.reserveamerica.com/explore/"
                    f"{quote(slug)}/{quote(contract)}/{quote(facility)}/"
                    f"campsite-availability?{query}"
                ),
                "note": (
                    "Opens the exact official ReserveAmerica park calendar and "
                    "dates; select the shown site."
                ),
                "deep": True,
                "quality": "facility_and_dates",
            }
        return {
            "url": base or "https://www.reserveamerica.com/",
            "note": "Opens the official ReserveAmerica park page.",
            "deep": False,
            "quality": "park_only",
        }

    return {"url": base or "#", "note": note, "deep": False, "quality": "unknown"}
