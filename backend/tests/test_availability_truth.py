from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.core.config import get_settings
from backend.app.db.session import reconcile_pre_episode_openings
from backend.app.models.schemas import (
    AvailabilityEpisode,
    AvailabilityStatus,
    Campground,
    HumanActionStart,
    Opening,
    Preferences,
    SystemMarker,
)
from backend.app.providers.base import ScanResult, SiteNight, SnapshotCompleteness
from backend.app.providers.reserve_california import ReserveCaliforniaProvider
from backend.app.services.command_center import command_center_snapshot
from backend.app.services.detection import (
    build_openings_from_nights,
    persist_observations,
)
from backend.app.services.human_actions import (
    apply_scan_verification,
    complete_human_action,
    start_human_action,
)
from backend.app.services.presentation import booking_link, fire_ring_value


def _site_nights(status: str) -> list[SiteNight]:
    return [
        SiteNight(
            provider="recreation_gov",
            campground_external_id="park-1",
            park_name="Test Park",
            campground_name="Test Campground",
            campsite_id="23",
            campsite_name="Site 23",
            night_date=night,
            status=status,
            site_attributes={
                "access": "drive-in",
                "campsite_type": "STANDARD TENT",
                "has_fire_ring": True,
            },
            booking_url="https://www.recreation.gov/camping/campsites/23",
        )
        for night in (date(2026, 8, 7), date(2026, 8, 8))
    ]


def _seed(session: Session) -> tuple[Campground, Preferences]:
    campground = Campground(
        provider="recreation_gov",
        external_id="park-1",
        park_name="Test Park",
        campground_name="Test Campground",
        drive_minutes_from_94041=45,
        booking_url="https://www.recreation.gov/camping/campgrounds/park-1",
        connection_state="up",
    )
    prefs = Preferences(id=1)
    session.add_all([campground, prefs])
    session.commit()
    session.refresh(campground)
    return campground, prefs


def test_complete_snapshot_closes_and_return_creates_new_episode(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/truth.db")
    SQLModel.metadata.create_all(engine)
    t1 = datetime(2026, 7, 28, 15, 0, 0)
    scope = [date(2026, 8, 7), date(2026, 8, 8)]
    with Session(engine) as session:
        campground, prefs = _seed(session)
        available = _site_nights(AvailabilityStatus.AVAILABLE.value)
        persist_observations(session, available, t1)
        first = build_openings_from_nights(
            session,
            campground,
            available,
            prefs,
            t1,
            snapshot_completeness=SnapshotCompleteness.COMPLETE.value,
            scoped_nights=scope,
        )
        assert sorted(row.nights for row in first) == [1, 1, 2]
        assert {
            row.episode_number
            for row in session.exec(select(AvailabilityEpisode)).all()
        } == {1}

        # A partial/empty response cannot erase previously verified inventory.
        build_openings_from_nights(
            session,
            campground,
            [],
            prefs,
            t1 + timedelta(seconds=5),
            snapshot_completeness=SnapshotCompleteness.PARTIAL.value,
            scoped_nights=scope,
        )
        assert all(
            row.is_available for row in session.exec(select(Opening)).all()
        )

        unavailable = _site_nights(AvailabilityStatus.UNAVAILABLE.value)
        t2 = t1 + timedelta(seconds=10)
        persist_observations(session, unavailable, t2)
        build_openings_from_nights(
            session,
            campground,
            unavailable,
            prefs,
            t2,
            snapshot_completeness=SnapshotCompleteness.COMPLETE.value,
            scoped_nights=scope,
        )
        assert not any(
            row.is_available for row in session.exec(select(Opening)).all()
        )
        assert all(
            row.state == "closed"
            for row in session.exec(select(AvailabilityEpisode)).all()
        )

        t3 = t2 + timedelta(seconds=5)
        persist_observations(session, available, t3)
        returned = build_openings_from_nights(
            session,
            campground,
            available,
            prefs,
            t3,
            snapshot_completeness=SnapshotCompleteness.COMPLETE.value,
            scoped_nights=scope,
        )
        assert len(returned) == 3
        assert all(row.is_available and not row.alerted for row in returned)
        assert all(row.event_type == "unavailable_to_available" for row in returned)
        assert sorted(
            row.episode_number
            for row in session.exec(select(AvailabilityEpisode)).all()
        ) == [1, 1, 1, 2, 2, 2]


def test_human_completion_waits_for_provider_verification(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/human.db")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        campground, _ = _seed(session)
        campground.connection_state = "manual"
        session.add(campground)
        session.commit()
        action = start_human_action(
            session,
            HumanActionStart(
                provider=campground.provider,
                campground_external_id=campground.external_id,
                campground_name=campground.campground_name,
                action_url=campground.booking_url,
            ),
        )
        action = complete_human_action(session, action.id)
        assert action.status == "awaiting_verification"
        assert action.completed_at is not None
        assert action.verified_at is None
        assert campground.connection_state == "manual"

        blocked = ScanResult(
            campground_external_id=campground.external_id,
            provider=campground.provider,
            ok=False,
            error="captcha_unsolved",
        )
        apply_scan_verification(session, campground, blocked)
        session.refresh(action)
        assert action.status == "awaiting_verification"
        assert action.verified_at is None

        recovered = ScanResult(
            campground_external_id=campground.external_id,
            provider=campground.provider,
            ok=True,
            notes="live inventory obtained past human verification",
        )
        apply_scan_verification(session, campground, recovered)
        session.refresh(action)
        assert action.status == "verified"
        assert action.verified_at is not None


def test_inventory_success_does_not_clear_sign_in_action(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/sign-in.db")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        campground, _ = _seed(session)
        action = start_human_action(
            session,
            HumanActionStart(
                provider=campground.provider,
                campground_external_id=campground.external_id,
                campground_name=campground.campground_name,
                action_type="sign_in",
                action_url=campground.booking_url,
            ),
        )

        apply_scan_verification(
            session,
            campground,
            ScanResult(
                campground_external_id=campground.external_id,
                provider=campground.provider,
                ok=True,
                notes="public inventory request succeeded",
            ),
        )

        session.refresh(action)
        assert action.status == "pending"
        assert action.verified_at is None


def test_command_center_requires_fresh_episode_backed_inventory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/command.db")
    SQLModel.metadata.create_all(engine)
    settings = get_settings()
    original = {
        "enable_network_polling": settings.enable_network_polling,
        "permitted_polling_providers": settings.permitted_polling_providers,
        "permitted_polling_campgrounds": settings.permitted_polling_campgrounds,
        "scan_interval_seconds": settings.scan_interval_seconds,
    }
    settings.enable_network_polling = True
    settings.permitted_polling_providers = "recreation_gov"
    settings.permitted_polling_campgrounds = ""
    settings.scan_interval_seconds = 180
    try:
        now = datetime.utcnow()
        with Session(engine) as session:
            campground, prefs = _seed(session)
            campground.last_success_at = now
            campground.last_scan_at = now
            session.add(campground)
            session.commit()
            rows = _site_nights(AvailabilityStatus.AVAILABLE.value)
            persist_observations(session, rows, now)
            build_openings_from_nights(
                session,
                campground,
                rows,
                prefs,
                now,
                snapshot_completeness=SnapshotCompleteness.COMPLETE.value,
                scoped_nights=[date(2026, 8, 7), date(2026, 8, 8)],
            )
            result = command_center_snapshot(session)
            assert set(result) == {
                "watcher",
                "primary_opening",
                "other_match_count",
                "release_candidate",
                "actions",
                "action_count",
                "private_checks",
                "private_check_count",
                "human_action",
            }
            primary = result["primary_opening"]
            assert primary is not None
            assert primary["episode_number"] == 1
            assert primary["campsite_name"] == "Site 23"
            assert primary["verification_overdue"] is False
            assert primary["match_level"] == "Excellent"
            assert primary["tent_suitable"] is True
            assert primary["fire_ring"] is True
            assert primary["booking_url"].startswith("https://www.recreation.gov/")

            openings = list(session.exec(select(Opening)).all())
            for opening in openings:
                opening.last_seen_at = now - timedelta(minutes=10)
                session.add(opening)
            session.commit()
            stale = command_center_snapshot(session)
            assert stale["primary_opening"] is not None
            assert stale["primary_opening"]["verification_overdue"] is True
            assert stale["other_match_count"] == 2
    finally:
        for key, value in original.items():
            setattr(settings, key, value)


def test_reserve_california_release_signal_and_deep_link_are_strict():
    provider = ReserveCaliforniaProvider()
    assert (
        provider._explicit_release_signal(
            {"ReservationStatus": "LOCKED_CANCELLATION"}
        )
        == "locked_cancellation"
    )
    assert provider._explicit_release_signal({"ReservationStatus": "Reserved"}) is None
    assert provider._explicit_release_signal({"Status": "Unavailable"}) is None

    link = booking_link(
        provider="reserve_california",
        booking_url="https://www.reservecalifornia.com/",
        campground_external_id="rca:695",
        campsite_id="628:23",
        campsite_name="Site 23",
        start=date(2026, 8, 7),
        end=date(2026, 8, 9),
        attributes={"facility_id": 628},
        campground_attributes={"place_id": 695, "facility_ids": [628]},
    )
    assert link["quality"] == "site_and_dates"
    assert "arrivalDate=2026-08-07" in link["url"]
    assert "departureDate=2026-08-09" in link["url"]
    assert "unitId=23" in link["url"]


def test_reserve_california_public_link_preserves_official_facility_and_dates():
    link = booking_link(
        provider="reserve_california",
        booking_url=(
            "https://reservecalifornia.com/park/695/625"
            "?date=2026-08-02&night=1"
        ),
        campground_external_id="rca:695",
        campsite_id="Redwoods Group Camping Area::Group Campsite #GCIR",
        campsite_name="Group Campsite #GCIR",
        start=date(2026, 8, 2),
        end=date(2026, 8, 4),
        attributes={
            "official_booking_href": (
                "https://reservecalifornia.com/park/695/625"
                "?date=2026-08-02&night=1"
            )
        },
        campground_attributes={"place_id": 695, "facility_ids": [628]},
    )

    assert link["quality"] == "facility_and_dates"
    assert "/park/695/625" in link["url"]
    assert "date=2026-08-02" in link["url"]
    assert "night=2" in link["url"]


def test_santa_clara_book_link_uses_official_camping_search():
    link = booking_link(
        provider="santa_clara",
        booking_url="https://gooutsideandplay.org/",
        campground_external_id="sanborn",
        campsite_id="site-12",
        campsite_name="Site 12",
        start=date(2026, 8, 7),
        end=date(2026, 8, 9),
    )
    assert link["url"] == (
        "https://gooutsideandplay.org/reservation/camping/index.asp"
    )
    assert link["quality"] == "park_only"


def test_fire_ring_unknown_is_not_inferred_from_the_field_name():
    assert fire_ring_value({"has_fire_ring": None, "source": "public"}) is None
    assert fire_ring_value({"amenities": "Picnic table and fire ring"}) is True
    assert fire_ring_value({"description": "Site has no fire pit"}) is False


def test_legacy_opening_reconciliation_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/legacy.db")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            Opening(
                fingerprint="legacy|park|site|2026-08-07|2026-08-09",
                provider="legacy",
                campground_external_id="park",
                park_name="P",
                campground_name="C",
                campsite_id="site",
                start_date=date(2026, 8, 7),
                end_date=date(2026, 8, 9),
                nights=2,
                is_available=True,
            )
        )
        session.commit()

    assert reconcile_pre_episode_openings(engine) == 1
    assert reconcile_pre_episode_openings(engine) == 0
    with Session(engine) as session:
        opening = session.exec(select(Opening)).one()
        assert opening.is_available is False
        assert session.get(
            SystemMarker, "legacy_openings_without_episodes_closed_v1"
        )
