from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlmodel import Session, SQLModel, create_engine

from backend.app.models.schemas import AvailabilityEpisode, Campground
from backend.app.services.monitor import _fresh_episode_fingerprints


def test_only_current_scan_open_episodes_are_alert_candidates(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/fresh-alerts.db")
    SQLModel.metadata.create_all(engine)
    scanned_at = datetime(2026, 7, 28, 8, 0, 0)
    campground = Campground(
        provider="reserve_america",
        external_id="del_valle",
        park_name="East Bay Regional Parks",
        campground_name="Del Valle",
    )
    with Session(engine) as session:
        session.add(campground)
        session.add_all(
            [
                AvailabilityEpisode(
                    opening_fingerprint="fresh",
                    provider="reserve_america",
                    campground_external_id="del_valle",
                    campsite_id="1",
                    start_date=date(2026, 8, 1),
                    end_date=date(2026, 8, 2),
                    state="open",
                    opened_at=scanned_at,
                    last_seen_at=scanned_at,
                ),
                AvailabilityEpisode(
                    opening_fingerprint="old-backlog",
                    provider="reserve_america",
                    campground_external_id="del_valle",
                    campsite_id="2",
                    start_date=date(2026, 8, 1),
                    end_date=date(2026, 8, 2),
                    state="open",
                    opened_at=scanned_at - timedelta(minutes=15),
                    last_seen_at=scanned_at,
                ),
                AvailabilityEpisode(
                    opening_fingerprint="closed",
                    provider="reserve_america",
                    campground_external_id="del_valle",
                    campsite_id="3",
                    start_date=date(2026, 8, 1),
                    end_date=date(2026, 8, 2),
                    state="closed",
                    opened_at=scanned_at,
                    last_seen_at=scanned_at,
                    closed_at=scanned_at,
                ),
                AvailabilityEpisode(
                    opening_fingerprint="other-park",
                    provider="reserve_america",
                    campground_external_id="anthony_chabot",
                    campsite_id="4",
                    start_date=date(2026, 8, 1),
                    end_date=date(2026, 8, 2),
                    state="open",
                    opened_at=scanned_at,
                    last_seen_at=scanned_at,
                ),
            ]
        )
        session.commit()

        fingerprints = _fresh_episode_fingerprints(
            session,
            campground,
            scanned_at,
        )

    assert fingerprints == {"fresh"}
