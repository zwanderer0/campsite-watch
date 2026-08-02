"""Retention, rotation, backup, and restore must be safe on live data."""
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.models.schemas import (
    NotificationOutbox,
    Observation,
    ScanRun,
    ScheduledCheck,
)
from backend.app.services import maintenance

NOW = datetime(2026, 7, 28, 12, 0, 0)


def _engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/m.db")
    SQLModel.metadata.create_all(engine)
    return engine


def _obs(**overrides):
    defaults = dict(
        provider="recreation_gov",
        campground_external_id="232447",
        park_name="GGNRA",
        campground_name="Kirby Cove",
        campsite_id="101",
        campsite_name="Site 101",
        night_date=date(2026, 8, 7),
        status="available",
        observed_at=NOW,
        observed_at_bucket=NOW.strftime("%Y-%m-%dT%H:%M"),
        raw={"status_raw": "A"},
    )
    defaults.update(overrides)
    return Observation(**defaults)


def test_prune_keeps_latest_row_per_cell_and_drops_old_history(tmp_path):
    engine = _engine(tmp_path)
    with Session(engine) as session:
        old = NOW - timedelta(days=10)
        # Old superseded transition + newer latest row for the same cell.
        session.add(_obs(observed_at=old, observed_at_bucket="old", status="booked"))
        session.add(_obs(observed_at=NOW, status="available"))
        # A different cell whose only row is old must survive (it is still
        # the newest state for that cell).
        session.add(
            _obs(campsite_id="102", observed_at=old, observed_at_bucket="old2")
        )
        session.commit()

        maintenance.prune_observations(session, NOW)

        rows = session.exec(select(Observation)).all()
        by_site = {(r.campsite_id, r.status) for r in rows}
        assert ("101", "available") in by_site
        assert ("101", "booked") not in by_site
        assert any(r.campsite_id == "102" for r in rows)


def test_prune_drops_past_nights_and_strips_raw(tmp_path):
    engine = _engine(tmp_path)
    with Session(engine) as session:
        session.add(
            _obs(night_date=date(2026, 7, 1), observed_at_bucket="past")
        )
        session.add(
            _obs(
                campsite_id="103",
                observed_at=NOW - timedelta(hours=48),
                observed_at_bucket="stale",
            )
        )
        session.add(_obs(campsite_id="104", observed_at_bucket="fresh"))
        session.commit()

        maintenance.prune_observations(session, NOW)

        rows = session.exec(select(Observation)).all()
        assert all(r.night_date >= date(2026, 7, 26) for r in rows)
        stale = next(r for r in rows if r.campsite_id == "103")
        fresh = next(r for r in rows if r.campsite_id == "104")
        assert stale.raw == {}
        assert fresh.raw == {"status_raw": "A"}


def test_prune_operational_history(tmp_path):
    engine = _engine(tmp_path)
    with Session(engine) as session:
        session.add(ScanRun(started_at=NOW - timedelta(days=30), status="ok"))
        session.add(ScanRun(started_at=NOW - timedelta(days=30), status="running"))
        session.add(ScanRun(started_at=NOW, status="ok"))
        session.add(
            ScheduledCheck(
                idempotency_key="done-old",
                provider="santa_clara",
                campground_external_id="uvas",
                arrival_date=date(2026, 6, 5),
                departure_date=date(2026, 6, 7),
                kind="inventory_check",
                cadence_mode="routine",
                due_at=NOW - timedelta(days=30),
                status="done",
                updated_at=NOW - timedelta(days=30),
            )
        )
        session.add(
            NotificationOutbox(
                idempotency_key="sent-old",
                channel="telegram",
                kind="opening",
                status="sent",
                created_at=NOW - timedelta(days=30),
            )
        )
        session.add(
            NotificationOutbox(
                idempotency_key="failed-recent",
                channel="telegram",
                kind="opening",
                status="failed",
                created_at=NOW - timedelta(days=20),
            )
        )
        session.commit()

        counts = maintenance.prune_operational_history(session, NOW)

        assert counts["scan_runs"] == 1
        assert counts["scheduled_checks"] == 1
        assert counts["outbox_sent"] == 1
        # Terminal failures stay visible for operator recovery.
        remaining = session.exec(select(NotificationOutbox)).all()
        assert [r.idempotency_key for r in remaining] == ["failed-recent"]
        # A running scan row is never deleted regardless of age.
        assert (
            len(session.exec(select(ScanRun)).all()) == 2
        )


def test_rotate_jsonl_logs(tmp_path):
    log = tmp_path / "activity.jsonl"
    log.write_text("x" * 2048)
    small = tmp_path / "alerts.jsonl"
    small.write_text("y")

    rotated = maintenance.rotate_jsonl_logs(
        [log, small], max_bytes=1024, keep=2
    )

    assert rotated == [str(log)]
    assert log.stat().st_size == 0
    assert (tmp_path / "activity.jsonl.1").stat().st_size == 2048
    assert small.read_text() == "y"

    # Second rotation shifts the previous archive to .2.
    log.write_text("z" * 4096)
    maintenance.rotate_jsonl_logs([log], max_bytes=1024, keep=2)
    assert (tmp_path / "activity.jsonl.1").stat().st_size == 4096
    assert (tmp_path / "activity.jsonl.2").stat().st_size == 2048


def test_backup_and_restore_roundtrip(tmp_path):
    db_path = tmp_path / "live.db"
    url = f"sqlite:///{db_path}"
    engine = create_engine(url)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(_obs())
        session.commit()

    backup_dir = tmp_path / "backups"
    created = maintenance.backup_database(
        engine,
        now=NOW,
        backup_dir=backup_dir,
        keep_days=7,
        database_url=url,
    )
    assert created is not None and created.exists()
    # Second call the same day is a no-op.
    assert (
        maintenance.backup_database(
            engine, now=NOW, backup_dir=backup_dir, keep_days=7, database_url=url
        )
        is None
    )

    # Old snapshots age out.
    stale = backup_dir / "campsite_watch-2026-07-01.db"
    stale.write_bytes(created.read_bytes())
    maintenance.backup_database(
        engine, now=NOW, backup_dir=backup_dir, keep_days=7, database_url=url
    )
    assert not stale.exists()

    # Corrupt the live DB contents, then restore the snapshot over it.
    engine.dispose()
    with Session(create_engine(url)) as session:
        session.delete(session.exec(select(Observation)).one())
        session.commit()
    restored = maintenance.restore_database(created, database_url=url)
    assert restored == db_path
    assert (tmp_path / "live.db.pre-restore").exists()
    with Session(create_engine(url)) as session:
        assert len(session.exec(select(Observation)).all()) == 1


def test_run_maintenance_full_pass(tmp_path, monkeypatch):
    db_path = tmp_path / "full.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backups"))
    from backend.app.core.config import get_settings

    get_settings.cache_clear()
    try:
        engine = create_engine(url)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(_obs(night_date=date(2026, 7, 1)))
            session.add(_obs(campsite_id="105"))
            session.commit()

        summary = maintenance.run_maintenance(engine, NOW)

        assert summary["observations_past_nights"] == 1
        assert summary["backup"] is not None
        assert summary["storage_ok"] in (True, False)
        assert "disk_free_gb" in summary
    finally:
        get_settings.cache_clear()


def test_scheduler_watchdog_heartbeat_and_staleness(tmp_path):
    from datetime import timedelta

    from backend.app.services import watchdog

    engine = _engine(tmp_path)
    with Session(engine) as session:
        # No heartbeat ever written: unknown, not stale (startup case).
        assert watchdog.heartbeat_age_seconds(session, NOW) is None
        assert watchdog.is_stale(None) is False

        watchdog.write_heartbeat(session, NOW)
        age = watchdog.heartbeat_age_seconds(
            session, NOW + timedelta(seconds=120)
        )
        assert age == 120.0
        assert watchdog.is_stale(age) is False

        stale_age = watchdog.heartbeat_age_seconds(
            session, NOW + timedelta(seconds=watchdog.STALE_AFTER_SECONDS + 1)
        )
        assert watchdog.is_stale(stale_age) is True

        # Heartbeats refresh in place.
        watchdog.write_heartbeat(session, NOW + timedelta(hours=2))
        fresh = watchdog.heartbeat_age_seconds(
            session, NOW + timedelta(hours=2, seconds=30)
        )
        assert fresh == 30.0
