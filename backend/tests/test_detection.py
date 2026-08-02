from dataclasses import replace
from datetime import date, datetime

from sqlmodel import Session, SQLModel, create_engine

from backend.app.models.schemas import (
    AvailabilityStatus,
    Campground,
    Observation,
    Preferences,
)
from backend.app.providers.base import SiteNight
from backend.app.services.detection import build_openings_from_nights, persist_observations


def test_merge_and_dedupe(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        prefs = Preferences(id=1)
        session.add(prefs)
        cg = Campground(
            provider="recreation_gov",
            external_id="232447",
            park_name="GGNRA",
            campground_name="Kirby Cove",
            drive_minutes_from_94041=70,
            booking_url="https://www.recreation.gov/camping/campgrounds/232447",
        )
        session.add(cg)
        session.commit()

        nights = [
            SiteNight(
                provider="recreation_gov",
                campground_external_id="232447",
                park_name="GGNRA",
                campground_name="Kirby Cove",
                campsite_id="101",
                campsite_name="Site 101",
                night_date=date(2026, 8, 7),
                status=AvailabilityStatus.AVAILABLE.value,
                site_attributes={"access": "drive-in"},
                booking_url=cg.booking_url,
            ),
            SiteNight(
                provider="recreation_gov",
                campground_external_id="232447",
                park_name="GGNRA",
                campground_name="Kirby Cove",
                campsite_id="101",
                campsite_name="Site 101",
                night_date=date(2026, 8, 8),
                status=AvailabilityStatus.AVAILABLE.value,
                site_attributes={"access": "drive-in"},
                booking_url=cg.booking_url,
            ),
        ]
        persist_observations(session, nights, datetime.utcnow())
        openings = build_openings_from_nights(session, cg, nights, prefs)
        # One complete inventory response yields every useful decision:
        # Friday only, Saturday only, and the combined Fri-Sun stay.
        assert len(openings) == 3
        assert sorted(o.nights for o in openings) == [1, 1, 2]
        combined = next(o for o in openings if o.nights == 2)
        # second pass dedupes
        openings2 = build_openings_from_nights(session, cg, nights, prefs)
        assert len(openings2) == 3
        assert {o.fingerprint for o in openings2} == {o.fingerprint for o in openings}
        assert next(o for o in openings2 if o.nights == 2).fingerprint == combined.fingerprint


def test_observations_roll_forward_until_status_changes(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/observations.db")
    SQLModel.metadata.create_all(engine)
    available = SiteNight(
        provider="recreation_gov",
        campground_external_id="232447",
        park_name="GGNRA",
        campground_name="Kirby Cove",
        campsite_id="101",
        campsite_name="Site 101",
        night_date=date(2026, 8, 7),
        status=AvailabilityStatus.AVAILABLE.value,
        booking_url="https://www.recreation.gov/camping/campsites/101",
    )
    unavailable = replace(
        available, status=AvailabilityStatus.UNAVAILABLE.value
    )
    t1 = datetime(2026, 7, 28, 8, 0, 0)
    with Session(engine) as session:
        persist_observations(session, [available], t1)
        persist_observations(session, [available], t1.replace(minute=15))
        rows = list(session.query(Observation).all())
        assert len(rows) == 1
        assert rows[0].observed_at == t1.replace(minute=15)

        persist_observations(session, [unavailable], t1.replace(minute=30))
        rows = list(session.query(Observation).all())
        assert len(rows) == 2
        assert [row.status for row in rows] == [
            AvailabilityStatus.AVAILABLE.value,
            AvailabilityStatus.UNAVAILABLE.value,
        ]
