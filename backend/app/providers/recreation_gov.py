"""Recreation.gov availability via public camps API (Camply-compatible source)."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from backend.app.models.schemas import AvailabilityStatus, Campground, CoverageMode
from backend.app.providers.base import (
    BaseProvider,
    ScanResult,
    SiteNight,
    SnapshotCompleteness,
)
from backend.app.providers.http_client import polite_request
from backend.app.providers.recreation_gov_links import (
    campsite_url,
    date_focused_campground_url,
)


class RecreationGovProvider(BaseProvider):
    key = "recreation_gov"
    BASE = "https://www.recreation.gov/api/camps/availability/campground"

    async def scan(self, campground: Campground, nights: list[date]) -> ScanResult:
        facility_id = campground.external_id
        if not nights:
            return ScanResult(
                campground_external_id=facility_id,
                provider=self.key,
                ok=True,
                site_nights=[],
                coverage_mode=CoverageMode.HYBRID.value,
                snapshot_completeness=SnapshotCompleteness.COMPLETE.value,
                scoped_nights=[],
            )

        months = sorted({date(n.year, n.month, 1) for n in nights})
        # also need next month if nights spill
        extra = set()
        for m in months:
            nxt = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
            if any(n >= nxt for n in nights):
                extra.add(nxt)
        months = sorted(set(months) | extra)

        night_set = set(nights)
        by_site: dict[str, dict[str, Any]] = {}
        errors: list[str] = []

        for month_start in months:
            start_param = f"{month_start.isoformat()}T00:00:00.000Z"
            url = f"{self.BASE}/{facility_id}/month"
            try:
                resp = await polite_request(
                    "GET",
                    url,
                    provider_key=self.key,
                    params={"start_date": start_param},
                    headers={
                        "Accept": "application/json",
                    },
                )
                if resp.status_code != 200:
                    errors.append(f"HTTP {resp.status_code} for {month_start}")
                    continue
                payload = resp.json()
                campsites = payload.get("campsites") or {}
                for site_id, site_data in campsites.items():
                    entry = by_site.setdefault(
                        str(site_id),
                        {
                            "name": site_data.get("site") or str(site_id),
                            "loop": site_data.get("loop"),
                            "campsite_type": site_data.get("campsite_type"),
                            "availabilities": {},
                            "quantities": site_data.get("quantities") or {},
                        },
                    )
                    av = site_data.get("availabilities") or {}
                    entry["availabilities"].update(av)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{month_start}: {exc}")

        site_nights: list[SiteNight] = []
        for site_id, info in by_site.items():
            attrs = {
                "loop": info.get("loop"),
                "campsite_type": info.get("campsite_type"),
                "name": info.get("name"),
                "access": "walk-in"
                if "walk" in str(info.get("campsite_type") or "").lower()
                else "drive-in",
            }
            for night in night_set:
                # recreation.gov keys like "2026-08-01T00:00:00Z"
                status_raw = None
                for key, val in info["availabilities"].items():
                    try:
                        key_date = date.fromisoformat(key[:10])
                    except ValueError:
                        continue
                    if key_date == night:
                        status_raw = val
                        break
                if status_raw is None:
                    continue
                # Ignore non-campsite inventory (day-use picnic, etc.)
                ctype = str(info.get("campsite_type") or "").upper()
                if any(x in ctype for x in ("PICNIC", "DAY USE", "PARKING", "BOAT")):
                    continue
                # Hike-to / walk-in from type string
                if any(x in ctype for x in ("HIKE", "WALK", "TENT ONLY")):
                    attrs["access"] = "walk-in"
                available = str(status_raw).upper() in {"AVAILABLE", "OPEN"}
                official_campsite_url = campsite_url(site_id)
                site_attrs = {
                    **attrs,
                    "official_campsite_url": official_campsite_url,
                    "official_date_grid_url": date_focused_campground_url(
                        facility_id,
                        night,
                    ),
                }
                site_nights.append(
                    SiteNight(
                        provider=self.key,
                        campground_external_id=facility_id,
                        park_name=campground.park_name,
                        campground_name=campground.campground_name,
                        campsite_id=site_id,
                        campsite_name=str(info.get("name") or site_id),
                        night_date=night,
                        status=(
                            AvailabilityStatus.AVAILABLE.value
                            if available
                            else AvailabilityStatus.UNAVAILABLE.value
                        ),
                        price=None,
                        site_attributes=site_attrs,
                        booking_url=official_campsite_url
                        or campground.booking_url
                        or f"https://www.recreation.gov/camping/campgrounds/{facility_id}",
                        raw={"status_raw": status_raw},
                    )
                )

        ok = not errors or bool(site_nights)
        return ScanResult(
            campground_external_id=facility_id,
            provider=self.key,
            ok=ok if not errors else bool(site_nights),
            site_nights=site_nights,
            error="; ".join(errors) if errors else None,
            coverage_mode=CoverageMode.HYBRID.value,
            notes="recreation.gov public month availability API",
            scanned_at=datetime.utcnow(),
            snapshot_completeness=(
                SnapshotCompleteness.COMPLETE.value
                if not errors
                else SnapshotCompleteness.PARTIAL.value
            ),
            scoped_nights=list(nights) if not errors else [],
        )
