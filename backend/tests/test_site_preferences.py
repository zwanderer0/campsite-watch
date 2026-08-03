"""Owner site rankings: matching, avoid lists, and ranking influence."""
from datetime import date

from backend.app.core.site_preferences import (
    SITE_PREFERENCES,
    campground_pick_summary,
    site_preference,
)
from backend.app.services.ranking import rank_opening


def test_every_configured_campground_has_rankings():
    keys = {key for key in SITE_PREFERENCES}
    assert ("recreation_gov", "232491") in keys  # Kirby Cove
    assert ("san_mateo", "sequoia_flat") in keys
    assert len(keys) == 19  # every park in the catalog except Dumbarton


def test_site_matching_normalizes_names():
    # "Site 001" and "#1" and "1" are the same site.
    assert site_preference("recreation_gov", "232491", "Site 001")["rank"] == 1
    assert site_preference("recreation_gov", "232491", "#1")["rank"] == 1
    assert site_preference("recreation_gov", "232491", "", "4")["rank"] == 2
    # Mt Madonna's provider name "107RV" matches owner pick "107".
    assert site_preference("santa_clara", "mount_madonna", "107RV")["rank"] == 1
    # San Mateo C-loop letters are preserved.
    assert site_preference("san_mateo", "azalea_flat", "C25")["rank"] == 1
    assert site_preference("san_mateo", "azalea_flat", "C10")["rank"] is None


def test_avoid_sites_are_flagged_not_ranked():
    result = site_preference("reserve_california", "rca:726", "Site 88")
    assert result["avoid"] is True
    assert result["rank"] is None
    ok = site_preference("reserve_california", "rca:726", "Site 25")
    assert ok["avoid"] is False and ok["rank"] == 1


def test_unknown_campground_is_neutral():
    result = site_preference("recreation_gov", "999999", "Site 1")
    assert result == {"rank": None, "avoid": False}


def test_pick_summary_exposes_order_and_notes():
    summary = campground_pick_summary("santa_clara", "joseph_d_grant")
    assert summary["pick_order"][:2] == ["19", "20"]
    assert "solitude" in summary["summary"].lower()
    assert campground_pick_summary("recreation_gov", "999999") is None


def test_ranking_prefers_owner_pick_and_buries_avoid():
    common = dict(
        start=date(2026, 8, 7),
        end=date(2026, 8, 9),
        nights=2,
        site_attributes={},
        drive_minutes=40,
        prefs={},
        campground_name="Sunset",
        provider="reserve_california",
        campground_external_id="rca:726",
    )
    top, top_reason = rank_opening(**common, campsite_name="Site 25")
    plain, _ = rank_opening(**common, campsite_name="Site 60")
    avoid, avoid_reason = rank_opening(**common, campsite_name="Site 88")

    assert top > plain > avoid
    assert "owner pick #1" in top_reason
    assert "avoid" in avoid_reason


def test_ada_site_names_are_excluded_but_canada_is_not():
    from backend.app.providers.base import BaseProvider

    class _P(BaseProvider):
        key = "x"

        async def scan(self, campground, nights):  # pragma: no cover
            raise NotImplementedError

    provider = _P()
    prefs = {"exclude_accessible_only": True, "exclude_group": False}
    assert provider.is_excluded_site({"name": "2RV-ADA"}, prefs) is True
    assert provider.is_excluded_site({"name": "1E ADA"}, prefs) is True
    assert provider.is_excluded_site({"name": "144RV ADA"}, prefs) is True
    # "Canada" must never be swallowed by the ADA rule.
    assert (
        provider.is_excluded_site({"name": "Canada de Pala Group Site"}, prefs)
        is False
    )
    # Rule off → ADA sites stay includable.
    assert (
        provider.is_excluded_site(
            {"name": "2RV-ADA"}, {"exclude_accessible_only": False}
        )
        is False
    )


def test_best_sites_endpoint_lists_every_ranked_site(tmp_path, monkeypatch):
    """The Best Sites view must show ranked sites whether or not they are open."""
    from fastapi.testclient import TestClient

    from backend.app.core.config import get_settings

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/best.db")
    monkeypatch.setenv("ALERT_LOG_PATH", str(tmp_path / "a.jsonl"))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "b"))
    monkeypatch.setenv("MAINTENANCE_ENABLED", "false")
    monkeypatch.setenv("MACOS_NOTIFY", "false")
    monkeypatch.setenv("TELEGRAM_ENABLED", "false")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "")
    monkeypatch.setenv("OPENAI_DAILY_DIGEST", "false")
    monkeypatch.setenv("ENABLE_NETWORK_POLLING", "false")
    monkeypatch.setenv("PERMITTED_POLLING_PROVIDERS", "")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "")
    get_settings.cache_clear()
    try:
        from backend.app.main import create_app

        with TestClient(create_app()) as client:
            payload = client.get("/api/best-sites").json()

        assert payload["total_ranked_sites"] > 0
        # The headline count must always equal the sum of the per-park
        # counts, whatever inventory happens to exist.
        assert payload["available_ranked_sites"] == sum(
            park["available_count"] for park in payload["parks"]
        )
        for park in payload["parks"]:
            assert park["available_count"] == sum(
                1 for s in park["sites"] if s["available"]
            )
            # Ranks are dense and ordered so the top pick renders first.
            assert [s["rank"] for s in park["sites"]] == list(
                range(1, len(park["sites"]) + 1)
            )
            # An unavailable site never carries stays, and vice versa.
            for site in park["sites"]:
                assert bool(site["stays"]) == site["available"]

        by_name = {p["campground_name"]: p for p in payload["parks"]}
        grant = by_name["Joseph D. Grant"]
        # Listed in the owner's exact pick order.
        assert [s["site"] for s in grant["sites"]][:3] == ["19", "20", "17"]
        assert "solitude" in grant["summary"].lower()

        # Avoid lists ride along for display.
        assert "88" in by_name["Sunset"]["avoid"]
    finally:
        get_settings.cache_clear()


def test_booking_link_points_at_the_stay_the_owner_tapped():
    """A stored link carries the discovering scan's dates; rewrite to the stay."""
    from datetime import date

    from backend.app.api.routes import _booking_url_for_stay

    ra = (
        "https://a1.reserveamerica.com/explore/anthony-chabot/EB/110004/69/"
        "campsite-booking?availStartDate=2026-10-11&arrivalDate=2026-10-11&lengthOfStay=1"
    )
    fixed = _booking_url_for_stay(ra, date(2026, 8, 20), 2)
    assert "arrivalDate=2026-08-20" in fixed
    assert "availStartDate=2026-08-20" in fixed
    assert "lengthOfStay=2" in fixed
    assert "2026-10-11" not in fixed

    rc = "https://reservecalifornia.com/park/672/564?date=2026-10-09&night=1"
    fixed_rc = _booking_url_for_stay(rc, date(2026, 9, 4), 3)
    assert "date=2026-09-04" in fixed_rc and "night=3" in fixed_rc

    # Recreation.gov campsite pages take no date params — pass through intact.
    rg = "https://www.recreation.gov/camping/campsites/10067349"
    assert _booking_url_for_stay(rg, date(2026, 9, 4), 2) == rg
    assert _booking_url_for_stay("", date(2026, 9, 4), 1) == ""
