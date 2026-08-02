from __future__ import annotations

from datetime import date

from sqlmodel import Session, SQLModel, create_engine

from backend.app.api.routes import (
    BROWSE_SITE_LIMIT_PER_PARK,
    BROWSE_STAY_LIMIT_PER_SITE,
    inventory_by_park,
)
from backend.app.models.schemas import Opening


def _engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/inventory-by-park.db")
    SQLModel.metadata.create_all(engine)
    return engine


def _opening(
    *,
    fingerprint: str,
    facility_id: str,
    facility_name: str,
    campsite_id: str = "7",
) -> Opening:
    return Opening(
        fingerprint=fingerprint,
        provider="reserve_california",
        campground_external_id="rca:695",
        park_name="California State Parks",
        campground_name=facility_name,
        campsite_id=campsite_id,
        campsite_name=f"Campsite #{campsite_id}",
        start_date=date(2026, 9, 25),
        end_date=date(2026, 9, 26),
        nights=1,
        site_attributes={
            "facility_id": facility_id,
            "campground_name": facility_name,
            "access": "drive-in",
        },
        booking_url="https://www.reservecalifornia.com/",
        rank_score=50,
    )


def test_opening_with_provider_facility_name_appears_under_catalog_park(tmp_path):
    with Session(_engine(tmp_path)) as session:
        session.add(
            _opening(
                fingerprint="portola-provider-facility",
                facility_id="629",
                facility_name="Portola Campground (sites 5-19, 46-53)",
            )
        )
        session.commit()

        inventory = inventory_by_park(session)

    portola = next(
        park
        for park in inventory
        if park["provider"] == "reserve_california"
        and park["campground_external_id"] == "rca:695"
    )
    assert portola["campground_name"] == "Portola Redwoods"
    assert portola["has_availability"] is True
    assert portola["site_count"] == 1
    assert portola["sites"][0]["facility_name"] == (
        "Portola Campground (sites 5-19, 46-53)"
    )


def test_same_site_id_in_two_provider_facilities_does_not_collide(tmp_path):
    with Session(_engine(tmp_path)) as session:
        session.add_all(
            [
                _opening(
                    fingerprint="portola-facility-628-site-7",
                    facility_id="628",
                    facility_name="Huckleberry Campground",
                ),
                _opening(
                    fingerprint="portola-facility-629-site-7",
                    facility_id="629",
                    facility_name="Portola Campground",
                ),
            ]
        )
        session.commit()

        inventory = inventory_by_park(session)

    portola = next(
        park
        for park in inventory
        if park["provider"] == "reserve_california"
        and park["campground_external_id"] == "rca:695"
    )
    assert portola["site_count"] == 2
    assert {
        (site["facility_id"], site["facility_name"], site["campsite_id"])
        for site in portola["sites"]
    } == {
        ("628", "Huckleberry Campground", "7"),
        ("629", "Portola Campground", "7"),
    }


def test_high_volume_provider_cannot_hide_another_matching_campground(tmp_path):
    with Session(_engine(tmp_path)) as session:
        dominant = [
            Opening(
                fingerprint=f"del-valle-{site_number}",
                provider="reserve_america",
                campground_external_id="del_valle",
                park_name="East Bay Regional Parks",
                campground_name="Del Valle",
                campsite_id=str(10_000 + site_number),
                campsite_name=f"Site {site_number:03d}",
                start_date=date(2026, 8, 7),
                end_date=date(2026, 8, 9),
                nights=2,
                site_attributes={
                    "facility_id": "110003",
                    "facility_name": "Del Valle",
                    "access": "drive-in",
                },
                booking_url="https://a1.reserveamerica.com/",
                rank_score=1_000 - site_number,
            )
            for site_number in range(225)
        ]
        hidden_by_the_old_global_cap = _opening(
            fingerprint="low-ranked-portola-match",
            facility_id="629",
            facility_name="Portola Campground (sites 5-19, 46-53)",
            campsite_id="53",
        )
        hidden_by_the_old_global_cap.rank_score = 1
        session.add_all([*dominant, hidden_by_the_old_global_cap])
        session.commit()

        inventory = inventory_by_park(session)

    del_valle = next(
        park
        for park in inventory
        if park["provider"] == "reserve_america"
        and park["campground_external_id"] == "del_valle"
    )
    portola = next(
        park
        for park in inventory
        if park["provider"] == "reserve_california"
        and park["campground_external_id"] == "rca:695"
    )
    assert del_valle["has_availability"] is True
    assert del_valle["site_count"] == BROWSE_SITE_LIMIT_PER_PARK
    assert del_valle["total_matching_site_count"] == 225
    assert del_valle["sites_truncated"] is True
    assert portola["has_availability"] is True
    assert portola["site_count"] == 1
    assert portola["total_matching_site_count"] == 1
    assert portola["sites"][0]["facility_id"] == "629"
    assert portola["sites"][0]["facility_name"] == (
        "Portola Campground (sites 5-19, 46-53)"
    )


def test_browse_bounds_stays_per_site_without_losing_total_counts(tmp_path):
    with Session(_engine(tmp_path)) as session:
        rows = []
        for offset in range(BROWSE_STAY_LIMIT_PER_SITE + 3):
            opening = _opening(
                fingerprint=f"portola-site-7-stay-{offset}",
                facility_id="629",
                facility_name="Portola Campground",
            )
            opening.start_date = date(2026, 8, 1 + offset)
            opening.end_date = date(2026, 8, 2 + offset)
            rows.append(opening)
        session.add_all(rows)
        session.commit()

        inventory = inventory_by_park(session)

    portola = next(
        park
        for park in inventory
        if park["provider"] == "reserve_california"
        and park["campground_external_id"] == "rca:695"
    )
    assert portola["site_count"] == 1
    assert portola["total_matching_site_count"] == 1
    assert portola["total_matching_stay_count"] == (
        BROWSE_STAY_LIMIT_PER_SITE + 3
    )
    assert len(portola["sites"][0]["stays"]) == BROWSE_STAY_LIMIT_PER_SITE
    assert portola["stays_truncated"] is True
