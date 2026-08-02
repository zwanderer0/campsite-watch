"""Santa Clara public camping-search adapter must parse truthfully.

Fixtures are real result pages captured from
https://gooutsideandplay.org/reservation/camping/index.asp on 2026-07-28
(Joseph D. Grant with availability; Uvas Canyon with none).
"""
from datetime import date
from pathlib import Path

import pytest

from backend.app.models.schemas import Campground
from backend.app.providers.base import SnapshotCompleteness
from backend.app.providers.santa_clara import (
    PARK_IDS,
    SantaClaraProvider,
    SantaClaraSearchError,
    _form_fields,
    parse_search_results,
)

FIXTURES = Path(__file__).parent / "fixtures"
NIGHT = date(2026, 8, 8)


def _campground(external_id="joseph_d_grant", name="Joseph D. Grant"):
    return Campground(
        provider="santa_clara",
        external_id=external_id,
        park_name="Santa Clara County Parks",
        campground_name=name,
        booking_url="https://gooutsideandplay.org/",
    )


def test_all_five_parks_have_portal_ids():
    assert set(PARK_IDS) == {
        "coyote_lake",
        "joseph_d_grant",
        "mount_madonna",
        "sanborn",
        "uvas_canyon",
    }


def test_parse_available_page_extracts_reservable_sites():
    html = (FIXTURES / "santa_clara_grant_available.html").read_text()
    rows = parse_search_results(html, campground=_campground(), night=NIGHT)

    assert len(rows) == 16
    by_name = {row.campsite_name: row for row in rows}
    site12 = by_name["12"]
    assert site12.campsite_id == "213"
    assert site12.status == "available"
    assert site12.night_date == NIGHT
    assert site12.price == 41.0
    assert site12.site_attributes["site_type"] == "Camping - Tent"
    assert site12.site_attributes["fire_ring"] is True
    assert site12.site_attributes["tents_allowed"] is True

    # Horse camp names must be visible to the exclusion filters.
    horse = [r for r in rows if "Horse Camp" in r.campsite_name]
    assert len(horse) == 7
    assert all("Horse Camp" in r.site_attributes["name"] for r in horse)

    # Group sites are flagged so preference filtering keeps them eligible.
    groups = [r for r in rows if r.site_attributes.get("group")]
    assert {r.campsite_name for r in groups} == {
        "Canada de Pala Group Site",
        "Hall's Valley Group Site",
    }


def test_parse_no_availability_page_returns_empty_not_error():
    html = (FIXTURES / "santa_clara_uvas_none.html").read_text()
    rows = parse_search_results(
        html,
        campground=_campground("uvas_canyon", "Uvas Canyon"),
        night=NIGHT,
    )
    assert rows == []


def test_parse_unrecognized_page_raises_instead_of_claiming_booked():
    with pytest.raises(SantaClaraSearchError):
        parse_search_results(
            "<html><body>maintenance window</body></html>",
            campground=_campground(),
            night=NIGHT,
        )


def test_form_fields_omit_unchecked_filters():
    html = """
    <form action="/reservation/camping/index.asp" method="post">
      <input type="hidden" name="reserve_type" value="camping">
      <input type="checkbox" name="filter_water" value="Y">
      <input type="checkbox" name="fltr_ADA_only" value="Y">
      <input type="checkbox" name="fltr_allows_pets" value="Y" checked>
      <select name="parent_idno"><option value="">Select</option></select>
    </form>
    """
    fields = _form_fields(html)
    assert fields["reserve_type"] == "camping"
    assert "filter_water" not in fields
    assert "fltr_ADA_only" not in fields
    assert fields["fltr_allows_pets"] == "Y"


@pytest.mark.asyncio
async def test_scan_produces_complete_per_night_snapshot(monkeypatch):
    provider = SantaClaraProvider()
    available = (FIXTURES / "santa_clara_grant_available.html").read_text()
    searched: list[tuple[str, date]] = []

    async def fake_search(self, client, base_fields, park_id, night):
        searched.append((park_id, night))
        return available

    class FakeResponse:
        text = (
            '<form action="/reservation/camping/index.asp">'
            '<input type="hidden" name="reserve_type" value="camping"></form>'
        )

        def raise_for_status(self):
            return None

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            return FakeResponse()

    monkeypatch.setattr("httpx.AsyncClient", lambda **kwargs: FakeClient())
    monkeypatch.setattr(SantaClaraProvider, "_search_night", fake_search)

    nights = [date(2026, 8, 8), date(2026, 8, 7)]
    result = await provider.scan(_campground(), nights)

    assert result.ok is True
    assert result.snapshot_completeness == SnapshotCompleteness.COMPLETE.value
    assert result.scoped_nights == [date(2026, 8, 7), date(2026, 8, 8)]
    assert searched == [("6", date(2026, 8, 7)), ("6", date(2026, 8, 8))]
    assert len(result.site_nights) == 32  # 16 sites x 2 nights


@pytest.mark.asyncio
async def test_scan_refuses_unknown_park():
    provider = SantaClaraProvider()
    result = await provider.scan(
        _campground("unknown_park", "Unknown"), [NIGHT]
    )
    assert result.ok is False
    assert "no portal park id" in (result.error or "")


def test_santa_clara_is_pollable_when_allowlisted(monkeypatch):
    from backend.app.core.config import get_settings
    from backend.app.services.polling_policy import HUMAN_ONLY_PROVIDERS, may_poll

    assert "santa_clara" not in HUMAN_ONLY_PROVIDERS

    monkeypatch.setenv("ENABLE_NETWORK_POLLING", "true")
    monkeypatch.setenv("PERMITTED_POLLING_PROVIDERS", "santa_clara")
    monkeypatch.setenv("PERMITTED_POLLING_CAMPGROUNDS", "")
    get_settings.cache_clear()
    try:
        campground = _campground()
        campground.coverage_mode = "local_polling"
        assert may_poll(campground) is True
        # Allowlisting is still provider-scoped.
        san_mateo = Campground(
            provider="san_mateo",
            external_id="azalea_flat",
            park_name="San Mateo County Parks",
            campground_name="Azalea Flat",
            booking_url="https://www.smcgov.org/",
        )
        assert may_poll(san_mateo) is False
    finally:
        get_settings.cache_clear()
