from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from backend.app.models.schemas import AvailabilityStatus, Campground
from backend.app.providers.base import SnapshotCompleteness
from backend.app.providers.recreation_gov import RecreationGovProvider
from backend.app.services.presentation import booking_link

FIXTURES = Path(__file__).parent / "fixtures"


class _Response:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


def _campground() -> Campground:
    return Campground(
        provider="recreation_gov",
        external_id="272229",
        park_name="Golden Gate National Recreation Area",
        campground_name="Bicentennial",
        booking_url="https://www.recreation.gov/camping/campgrounds/272229",
        attributes={"facility_id": "272229"},
    )


@pytest.mark.asyncio
async def test_scan_emits_exact_campsite_links_and_truthful_date_grid(
    monkeypatch,
):
    payload = json.loads(
        (FIXTURES / "recreation_gov_availability.json").read_text()
    )
    calls: list[tuple[str, str, dict]] = []

    async def fake_request(method: str, url: str, **kwargs):
        calls.append((method, url, kwargs))
        return _Response(payload)

    monkeypatch.setattr(
        "backend.app.providers.recreation_gov.polite_request",
        fake_request,
    )
    nights = [date(2026, 8, 4), date(2026, 8, 5)]
    result = await RecreationGovProvider().scan(_campground(), nights)

    assert result.ok is True
    assert result.error is None
    assert result.snapshot_completeness == SnapshotCompleteness.COMPLETE.value
    assert result.scoped_nights == nights
    assert len(calls) == 1
    method, url, kwargs = calls[0]
    assert method == "GET"
    assert url.endswith("/272229/month")
    assert kwargs["provider_key"] == "recreation_gov"
    assert kwargs["params"] == {
        "start_date": "2026-08-01T00:00:00.000Z"
    }

    assert len(result.site_nights) == 2
    rows = {row.night_date: row for row in result.site_nights}
    first = rows[date(2026, 8, 4)]
    assert first.campsite_id == "103322"
    assert first.campsite_name == "03"
    assert first.status == AvailabilityStatus.AVAILABLE.value
    assert first.booking_url == (
        "https://www.recreation.gov/camping/campsites/103322"
    )
    assert first.site_attributes["official_campsite_url"] == first.booking_url
    assert parse_qs(
        urlparse(first.site_attributes["official_date_grid_url"]).query
    ) == {"startDate": ["08/04/2026"]}
    assert (
        rows[date(2026, 8, 5)].status
        == AvailabilityStatus.UNAVAILABLE.value
    )
    assert all(row.campsite_name != "Day Use" for row in result.site_nights)


def test_booking_presentation_is_exact_site_without_false_date_prefill():
    link = booking_link(
        provider="recreation_gov",
        booking_url="https://www.recreation.gov/camping/campgrounds/272229",
        campground_external_id="272229",
        campsite_id="103322",
        campsite_name="03",
        start=date(2026, 8, 4),
        end=date(2026, 8, 6),
        campground_attributes={"facility_id": "272229"},
    )

    assert link["url"] == (
        "https://www.recreation.gov/camping/campsites/103322"
    )
    assert urlparse(link["url"]).query == ""
    assert link["quality"] == "site_only"
    assert link["deep"] is True
    assert "Select the displayed trip dates" in link["note"]


def test_booking_presentation_fallback_focuses_official_grid_date():
    link = booking_link(
        provider="recreation_gov",
        booking_url="https://www.recreation.gov/camping/campgrounds/272229",
        campground_external_id="272229",
        campsite_id="not-a-stable-id",
        campsite_name="Unknown",
        start=date(2026, 8, 4),
        end=date(2026, 8, 6),
        campground_attributes={"facility_id": "272229"},
    )

    parsed = urlparse(link["url"])
    assert parsed.path == "/camping/campgrounds/272229"
    assert parse_qs(parsed.query) == {"startDate": ["08/04/2026"]}
    assert link["quality"] == "date_focused"
    assert "select the displayed stay" in link["note"]
