from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from backend.app.core.catalog import CATALOG
from backend.app.models.schemas import AvailabilityStatus, Campground
from backend.app.providers.base import SnapshotCompleteness
from backend.app.providers.reserve_california import (
    PUBLIC_PAGE_IDS,
    ReserveCaliforniaProvider,
)

FIXTURES = Path(__file__).parent / "fixtures"


class _Response:
    def __init__(self, text: str, status_code: int = 200):
        self.text = text
        self.status_code = status_code


def _campground(external_id: str, name: str = "Portola Redwoods") -> Campground:
    return Campground(
        provider="reserve_california",
        external_id=external_id,
        park_name="California State Parks",
        campground_name=name,
        booking_url="https://www.reservecalifornia.com/",
        attributes={"place_id": int(external_id.split(":")[1])},
    )


@pytest.mark.asyncio
async def test_portola_public_page_parses_exact_rows_dates_and_booking_hrefs(
    monkeypatch,
):
    html = (FIXTURES / "reserve_california_availability.html").read_text()
    calls: list[tuple[str, str, dict]] = []

    async def fake_request(method: str, url: str, **kwargs):
        calls.append((method, url, kwargs))
        return _Response(html)

    monkeypatch.setattr(
        "backend.app.providers.reserve_california.polite_request",
        fake_request,
    )
    nights = [
        date(2026, 9, 18),
        date(2026, 9, 19),
        date(2026, 9, 20),
    ]
    result = await ReserveCaliforniaProvider().scan(
        _campground("rca:695"), nights
    )

    assert result.ok is True
    assert result.snapshot_completeness == SnapshotCompleteness.COMPLETE.value
    assert result.scoped_nights == nights
    assert result.error is None
    assert len(calls) == 1
    method, url, kwargs = calls[0]
    assert method == "GET"
    assert url.startswith("https://www.parks.ca.gov/AvailabilityInfo?")
    assert parse_qs(urlparse(url).query) == {
        "page_id": ["539"],
        "arrival_date": ["2026-09-18"],
        "length": ["1"],
    }
    assert kwargs["provider_key"] == "reserve_california"

    assert len(result.site_nights) == 6
    rows = {
        (row.campsite_id, row.night_date): row for row in result.site_nights
    }
    site_23 = rows[("628:23", date(2026, 9, 18))]
    assert site_23.campground_name == "Huckleberry Campground"
    assert site_23.campground_name != "Book your campsite at ReserveCalifornia"
    assert site_23.campsite_name == "Site 23"
    assert site_23.status == AvailabilityStatus.AVAILABLE.value
    assert site_23.site_attributes["availability_title"] == "Available"
    assert site_23.site_attributes["availability_classes"] == [
        "availability",
        "available",
    ]
    assert site_23.site_attributes["facility_id"] == "628"
    assert site_23.site_attributes["unit_id"] == "23"
    assert site_23.booking_url == (
        "https://www.reservecalifornia.com/Web/#!facility/628"
        "?facilityId=628&unitId=23&arrivalDate=2026-09-18"
    )

    assert (
        rows[("628:23", date(2026, 9, 19))].status
        == AvailabilityStatus.UNAVAILABLE.value
    )
    assert (
        rows[("628:23", date(2026, 9, 19))].site_attributes[
            "availability_title"
        ]
        == "Saturday, September 19, 2026 Uavailable"
    )
    assert rows[("628:23", date(2026, 9, 19))].booking_url == (
        "https://www.reservecalifornia.com/Web/#!park/695/628"
    )
    assert (
        rows[("628:24", date(2026, 9, 19))].status
        == AvailabilityStatus.AVAILABLE.value
    )
    assert (
        rows[("628:24", date(2026, 9, 20))].status
        == AvailabilityStatus.UNAVAILABLE.value
    )
    assert (
        rows[("628:24", date(2026, 9, 19))].site_attributes["access"]
        == "walk-in"
    )
    assert all(
        urlparse(row.booking_url).hostname == "www.reservecalifornia.com"
        for row in result.site_nights
    )


@pytest.mark.asyncio
async def test_henry_cowell_splits_requested_dates_into_eight_day_windows(
    monkeypatch,
):
    html = (FIXTURES / "reserve_california_no_availability.html").read_text()
    urls: list[str] = []

    async def fake_request(method: str, url: str, **kwargs):
        urls.append(url)
        return _Response(html)

    monkeypatch.setattr(
        "backend.app.providers.reserve_california.polite_request",
        fake_request,
    )
    nights = [
        date(2026, 9, 18),
        date(2026, 9, 20),
        date(2026, 9, 27),
    ]
    result = await ReserveCaliforniaProvider().scan(
        _campground("rca:655", "Henry Cowell"), nights
    )

    assert result.ok is True
    assert result.site_nights == []
    assert result.snapshot_completeness == SnapshotCompleteness.COMPLETE.value
    assert result.scoped_nights == nights
    assert len(urls) == 2
    assert [
        parse_qs(urlparse(url).query) for url in urls
    ] == [
        {
            "page_id": ["546"],
            "arrival_date": ["2026-09-18"],
            "length": ["1"],
        },
        {
            "page_id": ["546"],
            "arrival_date": ["2026-09-27"],
            "length": ["1"],
        },
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("external_id", "name", "page_id"),
    [
        ("rca:685", "New Brighton", 542),
        ("rca:652", "Half Moon Bay", 531),
        ("rca:726", "Sunset", 544),
        ("rca:672", "Manresa Uplands", 545),
    ],
)
async def test_expanded_reserve_california_parks_use_public_availability_page(
    monkeypatch,
    external_id: str,
    name: str,
    page_id: int,
):
    html = (FIXTURES / "reserve_california_no_availability.html").read_text()
    urls: list[str] = []

    async def fake_request(method: str, url: str, **kwargs):
        urls.append(url)
        return _Response(html)

    monkeypatch.setattr(
        "backend.app.providers.reserve_california.polite_request",
        fake_request,
    )
    result = await ReserveCaliforniaProvider().scan(
        _campground(external_id, name),
        [date(2026, 9, 18)],
    )

    assert result.ok is True
    assert result.site_nights == []
    assert result.scoped_nights == [date(2026, 9, 18)]
    assert result.snapshot_completeness == SnapshotCompleteness.COMPLETE.value
    assert PUBLIC_PAGE_IDS[external_id] == page_id
    assert len(urls) == 1
    assert parse_qs(urlparse(urls[0]).query) == {
        "page_id": [str(page_id)],
        "arrival_date": ["2026-09-18"],
        "length": ["1"],
    }


@pytest.mark.asyncio
async def test_unknown_reserve_california_park_is_truthful_probe_without_request(
    monkeypatch,
):
    async def fail_if_called(*args, **kwargs):
        raise AssertionError("unsupported park must not make a network request")

    monkeypatch.setattr(
        "backend.app.providers.reserve_california.polite_request",
        fail_if_called,
    )
    result = await ReserveCaliforniaProvider().scan(
        _campground("rca:999", "Unknown"),
        [date(2026, 9, 18)],
    )

    assert result.ok is True
    assert result.site_nights == []
    assert result.scoped_nights == []
    assert result.snapshot_completeness == SnapshotCompleteness.PROBE.value
    assert "Skipped" in result.notes
    assert "no network request" in result.notes


@pytest.mark.asyncio
async def test_ambiguous_status_never_claims_complete(monkeypatch):
    html = (FIXTURES / "reserve_california_ambiguous.html").read_text()

    async def fake_request(method: str, url: str, **kwargs):
        return _Response(html)

    monkeypatch.setattr(
        "backend.app.providers.reserve_california.polite_request",
        fake_request,
    )
    result = await ReserveCaliforniaProvider().scan(
        _campground("rca:695"),
        [date(2026, 9, 18), date(2026, 9, 19)],
    )

    assert result.ok is False
    assert result.snapshot_completeness == SnapshotCompleteness.PARTIAL.value
    assert result.scoped_nights == []
    assert "unknown status for 2026-09-19" in (result.error or "")
    assert result.site_nights == []


@pytest.mark.asyncio
async def test_one_failed_window_discards_rows_from_successful_windows(monkeypatch):
    html = (FIXTURES / "reserve_california_availability.html").read_text()

    async def fake_request(method: str, url: str, **kwargs):
        if "arrival_date=2026-09-27" in url:
            return _Response("upstream unavailable", status_code=503)
        return _Response(html)

    monkeypatch.setattr(
        "backend.app.providers.reserve_california.polite_request",
        fake_request,
    )
    result = await ReserveCaliforniaProvider().scan(
        _campground("rca:695"),
        [date(2026, 9, 18), date(2026, 9, 27)],
    )

    assert result.ok is False
    assert result.snapshot_completeness == SnapshotCompleteness.PARTIAL.value
    assert result.scoped_nights == []
    assert result.site_nights == []
    assert "HTTP 503" in (result.error or "")


def test_expanded_catalog_declares_public_pages_and_allows_group_inventory():
    expected = {
        "rca:685": (542, {596, 597, 598}),
        "rca:652": (531, {498, 500}),
        "rca:726": (544, {734, 735, 737}),
        "rca:672": (545, {564, 565}),
    }
    rows = {
        row["external_id"]: row
        for row in CATALOG
        if row["external_id"] in expected
    }

    assert set(rows) == set(expected)
    for external_id, (page_id, facility_ids) in expected.items():
        row = rows[external_id]
        attrs = row["attributes"]
        assert attrs["public_availability_page_id"] == page_id
        assert set(attrs["facility_ids"]) == facility_ids
        assert "public AvailabilityInfo is checked" in row["coverage_notes"]
        assert "exclude group" not in row["coverage_notes"].lower()


@pytest.mark.asyncio
async def test_transient_connection_error_retries_before_failing(monkeypatch):
    """One dropped connection must not fail a park; empty errors stay diagnosable."""
    import httpx

    from backend.app.providers import reserve_california as rc

    calls = {"n": 0}

    class _Resp:
        status_code = 200
        text = "<html><body>no table</body></html>"

    async def flaky(method, url, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("")  # empty message, as seen in production
        return _Resp()

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(rc, "polite_request", flaky)
    monkeypatch.setattr(rc.asyncio, "sleep", no_sleep)

    provider = rc.ReserveCaliforniaProvider()
    campground = Campground(
        provider="reserve_california",
        external_id="rca:695",
        park_name="Portola Redwoods SP",
        campground_name="Portola Redwoods",
        booking_url="https://www.reservecalifornia.com/",
        attributes={"page_id": "539"},
    )

    result = await provider.scan(campground, [date(2026, 8, 8)])

    # Retried past the transient failure instead of failing that date, so no
    # "availability request failed" error survives into the result.
    assert calls["n"] == 2
    assert "availability request failed" not in (result.error or "")


@pytest.mark.asyncio
async def test_transient_http_500_is_retried(monkeypatch):
    """Sporadic 5xx from the state parks host must not fail the park."""
    from backend.app.providers import reserve_california as rc

    calls = {"n": 0}

    class _Resp:
        def __init__(self, code):
            self.status_code = code
            self.text = "<html><body>no table</body></html>"

    async def flaky(method, url, **kwargs):
        calls["n"] += 1
        return _Resp(500 if calls["n"] == 1 else 200)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(rc, "polite_request", flaky)
    monkeypatch.setattr(rc.asyncio, "sleep", no_sleep)

    provider = rc.ReserveCaliforniaProvider()
    campground = Campground(
        provider="reserve_california",
        external_id="rca:695",
        park_name="Portola Redwoods SP",
        campground_name="Portola Redwoods",
        booking_url="https://www.reservecalifornia.com/",
        attributes={"page_id": "539"},
    )

    result = await provider.scan(campground, [date(2026, 8, 8)])

    assert calls["n"] == 2  # retried past the 500
    assert "HTTP 500" not in (result.error or "")
