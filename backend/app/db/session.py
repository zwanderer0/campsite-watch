"""Database engine and session helpers."""
from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.core.config import get_settings

_settings = get_settings()
engine = create_engine(
    _settings.database_url,
    echo=False,
    connect_args={"check_same_thread": False},
)


def _sqlite_add_columns() -> None:
    """Best-effort schema evolve for SQLite prototype (create_all won't ALTER)."""
    alters = [
        ("campground", "connection_state", "TEXT DEFAULT 'unknown'"),
        ("campground", "consecutive_failures", "INTEGER DEFAULT 0"),
        ("campground", "consecutive_successes", "INTEGER DEFAULT 0"),
        ("campground", "last_success_at", "DATETIME"),
        ("campground", "last_failure_at", "DATETIME"),
        ("campground", "last_recovery_at", "DATETIME"),
        ("campground", "next_retry_at", "DATETIME"),
        ("campground", "official_alert_verified_at", "DATETIME"),
        ("campground", "official_alert_last_checked_at", "DATETIME"),
        ("campground", "official_alert_match_count", "INTEGER DEFAULT 0"),
        ("opening", "live_verified", "BOOLEAN DEFAULT 1"),
        ("opening", "data_source", "TEXT DEFAULT 'live_provider_api'"),
        ("preferences", "monitor_1_night", "BOOLEAN DEFAULT 1"),
        ("preferences", "monitor_2_night", "BOOLEAN DEFAULT 1"),
        ("preferences", "monitor_3_night", "BOOLEAN DEFAULT 1"),
        ("preferences", "monitor_anytime_booking", "BOOLEAN DEFAULT 1"),
        ("preferences", "alert_on_new_opening", "BOOLEAN DEFAULT 1"),
        ("preferences", "alert_on_connection_break", "BOOLEAN DEFAULT 1"),
        ("preferences", "origin_label", "TEXT DEFAULT 'Mountain View, CA'"),
        ("preferences", "prefer_redwoods", "BOOLEAN DEFAULT 1"),
        ("preferences", "prefer_shaded", "BOOLEAN DEFAULT 1"),
    ]
    with engine.begin() as conn:
        for table, col, decl in alters:
            try:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {decl}"))
            except Exception:
                pass  # already exists


def reconcile_pre_episode_openings(target_engine=None) -> int:
    """One-time truth migration for openings created before episode tracking.

    Old builds never closed missing inventory, so those rows cannot safely be
    called live. Keep them in SQLite for history, but remove them from the
    current Browse/Book surfaces until a complete provider snapshot sees them
    again and creates a fresh episode.
    """
    from backend.app.models.schemas import AvailabilityEpisode, Opening, SystemMarker

    marker_key = "legacy_openings_without_episodes_closed_v1"
    active_engine = target_engine or engine
    with Session(active_engine) as session:
        if session.get(SystemMarker, marker_key):
            return 0
        episode_fingerprints = set(
            session.exec(select(AvailabilityEpisode.opening_fingerprint)).all()
        )
        rows = list(
            session.exec(select(Opening).where(Opening.is_available == True)).all()  # noqa: E712
        )
        changed = 0
        for opening in rows:
            if opening.fingerprint in episode_fingerprints:
                continue
            opening.is_available = False
            session.add(opening)
            changed += 1
        session.add(SystemMarker(key=marker_key, value=f"closed={changed}"))
        session.commit()
        return changed


def init_db() -> None:
    # Import models so metadata is registered
    from backend.app.models import schemas as _models  # noqa: F401

    SQLModel.metadata.create_all(engine)
    _sqlite_add_columns()
    reconcile_pre_episode_openings()


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session


def session_scope() -> Session:
    return Session(engine)
