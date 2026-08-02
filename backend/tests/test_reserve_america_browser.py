from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup

from backend.app.core.catalog import CATALOG
from backend.app.models.schemas import AvailabilityStatus, Campground, CoverageMode
from backend.app.providers.base import SnapshotCompleteness
from backend.app.providers.reserve_america import (
    BrowserPage,
    ReserveAmericaProvider,
)
from backend.app.services.presentation import booking_link

FIXTURES = Path(__file__).parent / "fixtures"
PAGE_1 = (FIXTURES / "reserve_america_calendar_page_1.html").read_text()
PAGE_2 = (FIXTURES / "reserve_america_calendar_page_2.html").read_text()


def _campground() -> Campground:
    return Campground(
        provider="reserve_america",
        external_id="dumbarton_quarry",
        park_name="East Bay Regional Parks",
        campground_name="Dumbarton Quarry",
        booking_url=(
            "https://a1.reserveamerica.com/explore/"
            "dumbarton-quarry-campground-on-the-bay/EB/110750/overview"
        ),
        attributes={
            "ra_query": "Dumbarton Quarry",
            "ra_alert_names": [
                "Dumbarton Quarry",
                "Dumbarton Quarry Campground on the Bay",
            ],
            "ra_facility_id": "110750",
            "ra_contract_code": "EB",
            "ra_slug": "dumbarton-quarry-campground-on-the-bay",
            "permit_recurring_poll": True,
        },
    )


def _fixture_loader(
    *,
    page_1: str = PAGE_1,
    page_2: str = PAGE_2,
    status: int = 200,
):
    calls: list[str] = []

    async def load(url: str) -> BrowserPage:
        calls.append(url)
        page_number = parse_qs(urlsplit(url).query)["pageNumber"][0]
        return BrowserPage(
            html=page_1 if page_number == "0" else page_2,
            final_url=url,
            status=status,
        )

    return load, calls


def _calendar_fixture_for_start(html: str, start: date) -> str:
    soup = BeautifulSoup(html, "lxml")
    old_range = soup.find("p", class_="pagination-summary")
    for paragraph in soup.find_all("p"):
        text = paragraph.get_text(" ", strip=True)
        if text.startswith("Aug 07 2026 - Aug 20 2026"):
            paragraph.string = (
                f"{start:%b %d %Y} - "
                f"{start + timedelta(days=13):%b %d %Y}"
            )
    headers = soup.select("table thead th")[2:]
    for offset, header in enumerate(headers):
        current = start + timedelta(days=offset)
        header.string = f"{current:%d %a}"
    assert old_range is not None
    return str(soup)


@pytest.mark.asyncio
async def test_complete_calendar_paginates_and_parses_available_reserved_and_rv():
    loader, calls = _fixture_loader()
    provider = ReserveAmericaProvider(page_loader=loader)
    nights = [date(2026, 8, 7), date(2026, 8, 8)]

    result = await provider.scan(_campground(), nights)

    assert result.ok is True
    assert result.snapshot_completeness == SnapshotCompleteness.COMPLETE.value
    assert result.scoped_nights == nights
    assert result.error is None
    assert len(calls) == 2
    assert [
        parse_qs(urlsplit(url).query)["pageNumber"][0] for url in calls
    ] == ["0", "1"]
    assert all(
        parse_qs(urlsplit(url).query)["availStartDate"] == ["2026-08-07"]
        for url in calls
    )

    assert len(result.site_nights) == 6
    rows = {
        (row.campsite_id, row.night_date): row
        for row in result.site_nights
    }
    assert (
        rows[("2406", date(2026, 8, 7))].status
        == AvailabilityStatus.AVAILABLE.value
    )
    assert (
        rows[("2406", date(2026, 8, 8))].status
        == AvailabilityStatus.UNAVAILABLE.value
    )
    rv = rows[("2407", date(2026, 8, 7))]
    assert rv.status == AvailabilityStatus.AVAILABLE.value
    assert rv.site_attributes["campsite_type"] == "RV Hookup Site"
    assert rv.site_attributes["rv_only"] is True
    assert rv.site_attributes["loop"] == "Loop B: Sites 5-9"
    assert rv.site_attributes["access"] == "drive-in"
    assert rv.site_attributes["equipment_length_driveway"] == "40 Back-In"

    group = rows[("2500", date(2026, 8, 8))]
    assert group.site_attributes["campsite_type"] == "Group Tent Site"
    assert group.site_attributes["rv_only"] is False

    exact = urlsplit(group.booking_url)
    assert exact.hostname == "a1.reserveamerica.com"
    assert exact.path.endswith("/2500/campsite-booking")
    assert parse_qs(exact.query) == {
        "availStartDate": ["2026-08-08"],
        "arrivalDate": ["2026-08-08"],
        "lengthOfStay": ["1"],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("page_1", "page_2", "error_fragment"),
    [
        (
            PAGE_1.replace(
                '<td class="availability-cell bg-available"><span>Available</span></td>',
                "",
                1,
            ),
            PAGE_2,
            "expected 16",
        ),
        (
            PAGE_1.replace(
                "availability-cell bg-available",
                "availability-cell bg-selector-drift",
                1,
            ),
            PAGE_2,
            "unrecognized status",
        ),
        (
            PAGE_1.replace(
                "Dumbarton Quarry Campground on the Bay",
                "Wrong Facility",
            ).replace("Dumbarton Quarry", "Wrong Facility"),
            PAGE_2,
            "facility heading",
        ),
        (
            PAGE_1.replace(
                "Aug 07 2026 - Aug 20 2026",
                "Aug 08 2026 - Aug 21 2026",
            ),
            PAGE_2,
            "date range",
        ),
        (
            PAGE_1,
            PAGE_2.replace("Sites 3 - 3 of 3", "Sites 4 - 4 of 4"),
            "non-contiguous",
        ),
    ],
    ids=[
        "missing-cell",
        "status-selector-drift",
        "wrong-facility",
        "wrong-date-range",
        "pagination-gap",
    ],
)
async def test_incomplete_or_drifted_calendar_fails_closed_without_inventory(
    page_1: str,
    page_2: str,
    error_fragment: str,
):
    loader, _ = _fixture_loader(page_1=page_1, page_2=page_2)
    result = await ReserveAmericaProvider(page_loader=loader).scan(
        _campground(),
        [date(2026, 8, 7), date(2026, 8, 8)],
    )

    assert result.ok is False
    assert result.snapshot_completeness == SnapshotCompleteness.PARTIAL.value
    assert result.scoped_nights == []
    assert result.site_nights == []
    assert error_fragment in (result.error or "")


@pytest.mark.asyncio
async def test_wrong_final_facility_or_date_url_fails_closed():
    async def wrong_url_loader(url: str) -> BrowserPage:
        wrong = url.replace("/110750/", "/110003/")
        return BrowserPage(html=PAGE_1, final_url=wrong, status=200)

    result = await ReserveAmericaProvider(
        page_loader=wrong_url_loader
    ).scan(_campground(), [date(2026, 8, 7)])

    assert result.ok is False
    assert result.site_nights == []
    assert result.snapshot_completeness == SnapshotCompleteness.PARTIAL.value
    assert "wrong facility/calendar URL" in (result.error or "")


@pytest.mark.asyncio
async def test_403_challenge_uses_existing_human_action_signal_and_invents_nothing():
    async def blocked(url: str) -> BrowserPage:
        return BrowserPage(
            html="<html><h1>Access denied</h1><p>Verify you are human</p></html>",
            final_url=url,
            status=403,
        )

    result = await ReserveAmericaProvider(page_loader=blocked).scan(
        _campground(),
        [date(2026, 8, 7)],
    )

    assert result.ok is False
    assert result.site_nights == []
    assert result.scoped_nights == []
    assert result.snapshot_completeness == SnapshotCompleteness.PARTIAL.value
    assert "human verification detected" in (result.error or "").lower()


@pytest.mark.asyncio
async def test_catalog_gate_and_fourteen_day_block_grouping_make_no_extra_requests():
    loader, calls = _fixture_loader()
    campground = _campground()
    campground.attributes = {
        **campground.attributes,
        "permit_recurring_poll": False,
    }
    result = await ReserveAmericaProvider(page_loader=loader).scan(
        campground,
        [date(2026, 8, 7)],
    )
    assert result.ok is True
    assert result.snapshot_completeness == SnapshotCompleteness.PROBE.value
    assert calls == []

    assert ReserveAmericaProvider._night_blocks(
        [
            date(2026, 8, 7),
            date(2026, 8, 20),
            date(2026, 8, 21),
            date(2026, 9, 3),
        ]
    ) == [
        (
            date(2026, 8, 7),
            [date(2026, 8, 7), date(2026, 8, 20)],
        ),
        (
            date(2026, 8, 21),
            [date(2026, 8, 21), date(2026, 9, 3)],
        ),
    ]


@pytest.mark.asyncio
async def test_multiple_fourteen_day_blocks_keep_exact_requested_night_scope():
    calls: list[str] = []

    async def loader(url: str) -> BrowserPage:
        calls.append(url)
        query = parse_qs(urlsplit(url).query)
        start = date.fromisoformat(query["availStartDate"][0])
        source = PAGE_1 if query["pageNumber"] == ["0"] else PAGE_2
        return BrowserPage(
            html=_calendar_fixture_for_start(source, start),
            final_url=url,
        )

    nights = [
        date(2026, 8, 7),
        date(2026, 8, 8),
        date(2026, 8, 21),
        date(2026, 9, 3),
    ]
    result = await ReserveAmericaProvider(page_loader=loader).scan(
        _campground(),
        nights,
    )

    assert result.ok is True
    assert result.scoped_nights == nights
    assert len(result.site_nights) == 12
    assert len(calls) == 4
    assert {
        parse_qs(urlsplit(url).query)["availStartDate"][0]
        for url in calls
    } == {"2026-08-07", "2026-08-21"}


def test_all_east_bay_catalog_rows_explicitly_enable_fail_closed_browser_watch():
    rows = [
        row for row in CATALOG if row["provider"] == "reserve_america"
    ]
    assert {row["external_id"] for row in rows} == {
        "anthony_chabot",
        "del_valle",
        "dumbarton_quarry",
    }
    assert all(row["attributes"]["permit_recurring_poll"] is True for row in rows)
    assert all(row["coverage_mode"] == CoverageMode.HYBRID.value for row in rows)
    assert all("all status cells are complete" in row["coverage_notes"] for row in rows)


def test_reserveamerica_booking_presentation_rewrites_exact_site_and_stay():
    link = booking_link(
        provider="reserve_america",
        booking_url=(
            "https://a1.reserveamerica.com/explore/"
            "dumbarton-quarry-campground-on-the-bay/EB/110750/2406/"
            "campsite-booking?availStartDate=2026-08-07"
            "&arrivalDate=2026-08-07&lengthOfStay=1"
        ),
        campground_external_id="dumbarton_quarry",
        campsite_id="2406",
        campsite_name="Site 007",
        start=date(2026, 8, 8),
        end=date(2026, 8, 10),
        attributes={
            "official_booking_href": (
                "https://a1.reserveamerica.com/explore/"
                "dumbarton-quarry-campground-on-the-bay/EB/110750/2406/"
                "campsite-booking?availStartDate=2026-08-07"
                "&arrivalDate=2026-08-07&lengthOfStay=1"
            )
        },
        campground_attributes={
            "ra_slug": "dumbarton-quarry-campground-on-the-bay",
            "ra_contract_code": "EB",
            "ra_facility_id": "110750",
        },
    )

    assert link["quality"] == "site_and_dates"
    assert link["deep"] is True
    parsed = urlsplit(link["url"])
    assert parsed.path.endswith("/2406/campsite-booking")
    assert parse_qs(parsed.query) == {
        "availStartDate": ["2026-08-08"],
        "arrivalDate": ["2026-08-08"],
        "lengthOfStay": ["2"],
    }
