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
