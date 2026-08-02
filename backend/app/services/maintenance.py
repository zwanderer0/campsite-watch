"""Bounded storage maintenance for unattended 24/7 operation.

Retention here must never delete detection evidence the watcher still needs:

- The newest Observation row per (provider, campground, site, night) is kept —
  ``persist_observations`` compares against it to detect transitions.
- AvailabilityEpisode rows are the long-term open/close proof and are never
  touched here.
- Raw provider payloads (``Observation.raw``) are debugging-only; nothing in
  the application reads them back, so they are stripped after a short window.

Everything is idempotent and safe to run on a live database.
"""
from __future__ import annotations

import logging
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlmodel import Session, select

from backend.app.core.config import DATA_DIR, get_settings
from backend.app.models.schemas import (
    Alert,
    ConnectionEvent,
    NotificationOutbox,
    Observation,
    ScanRun,
    ScheduledCheck,
    SystemMarker,
)

logger = logging.getLogger("campsite_watch.maintenance")

_VACUUM_MARKER = "maintenance:last_vacuum_at"
_VACUUM_MIN_INTERVAL = timedelta(hours=20)
# VACUUM blocks writers while it runs; only reclaim when the payoff is real.
_VACUUM_MIN_FREE_BYTES = 64 * 1024 * 1024
_VACUUM_MIN_FREE_FRACTION = 0.25


def _naive_utc_now() -> datetime:
    """Model columns store naive UTC; cutoffs must match."""
    return datetime.now(UTC).replace(tzinfo=None)


def sqlite_db_path(database_url: Optional[str] = None) -> Optional[Path]:
    url = database_url or get_settings().database_url
    if not url.startswith("sqlite"):
        return None
    _, _, raw_path = url.partition(":///")
    if not raw_path or raw_path == ":memory:":
        return None
    return Path(raw_path)


def prune_observations(session: Session, now: Optional[datetime] = None) -> dict[str, int]:
    settings = get_settings()
    now = now or _naive_utc_now()
    local_today = (
        now.replace(tzinfo=UTC).astimezone(ZoneInfo(settings.timezone)).date()
    )
    counts: dict[str, int] = {}

    # 1) Nights that already elapsed can no longer be booked or transition.
    past_cutoff = local_today - timedelta(
        days=max(0, settings.observation_past_night_grace_days)
    )
    result = session.execute(
        sa.delete(Observation).where(Observation.night_date < past_cutoff)
    )
    counts["observations_past_nights"] = int(result.rowcount or 0)

    # 2) Superseded transition history beyond the retention window. The
    #    newest row per cell is always preserved for transition detection.
    history_cutoff = now - timedelta(days=max(1, settings.observation_retention_days))
    latest_ids = (
        sa.select(sa.func.max(Observation.id))
        .group_by(
            Observation.provider,
            Observation.campground_external_id,
            Observation.campsite_id,
            Observation.night_date,
        )
        .scalar_subquery()
    )
    result = session.execute(
        sa.delete(Observation)
        .where(Observation.observed_at < history_cutoff)
        .where(Observation.id.not_in(latest_ids))
    )
    counts["observations_superseded"] = int(result.rowcount or 0)

    # 3) Raw provider payloads are never read back; drop them once the row is
    #    old enough that nobody will be debugging that exact scan.
    raw_cutoff = now - timedelta(hours=max(1, settings.observation_raw_retention_hours))
    result = session.execute(
        sa.update(Observation)
        .where(Observation.observed_at < raw_cutoff)
        .where(sa.func.length(sa.cast(Observation.raw, sa.Text)) > 2)
        .values(raw={})
    )
    counts["observations_raw_stripped"] = int(result.rowcount or 0)

    session.commit()
    return counts


def prune_operational_history(
    session: Session, now: Optional[datetime] = None
) -> dict[str, int]:
    settings = get_settings()
    now = now or _naive_utc_now()
    counts: dict[str, int] = {}

    scan_cutoff = now - timedelta(days=max(1, settings.scan_history_retention_days))
    result = session.execute(
        sa.delete(ScanRun)
        .where(ScanRun.status != "running")
        .where(ScanRun.started_at < scan_cutoff)
    )
    counts["scan_runs"] = int(result.rowcount or 0)

    check_cutoff = now - timedelta(days=max(1, settings.observation_retention_days))
    result = session.execute(
        sa.delete(ScheduledCheck)
        .where(ScheduledCheck.status.not_in(("pending", "running")))
        .where(ScheduledCheck.updated_at < check_cutoff)
    )
    counts["scheduled_checks"] = int(result.rowcount or 0)

    outbox_cutoff = now - timedelta(days=max(1, settings.outbox_retention_days))
    # Only sent rows age out on the short window; terminal failures stay
    # visible longer so the operator can see and recover them.
    result = session.execute(
        sa.delete(NotificationOutbox)
        .where(NotificationOutbox.status == "sent")
        .where(NotificationOutbox.created_at < outbox_cutoff)
    )
    counts["outbox_sent"] = int(result.rowcount or 0)
    failed_cutoff = now - timedelta(days=max(30, settings.outbox_retention_days * 2))
    result = session.execute(
        sa.delete(NotificationOutbox)
        .where(NotificationOutbox.status == "failed")
        .where(NotificationOutbox.created_at < failed_cutoff)
    )
    counts["outbox_failed"] = int(result.rowcount or 0)

    event_cutoff = now - timedelta(
        days=max(1, settings.connection_event_retention_days)
    )
    result = session.execute(
        sa.delete(ConnectionEvent).where(ConnectionEvent.created_at < event_cutoff)
    )
    counts["connection_events"] = int(result.rowcount or 0)

    alert_cutoff = now - timedelta(days=max(1, settings.alert_retention_days))
    result = session.execute(sa.delete(Alert).where(Alert.created_at < alert_cutoff))
    counts["alerts"] = int(result.rowcount or 0)

    session.commit()
    return counts


def rotate_jsonl_logs(
    paths: Optional[list[Path]] = None,
    *,
    max_bytes: Optional[int] = None,
    keep: Optional[int] = None,
) -> list[str]:
    """Copy-truncate rotation; safe with in-process append-only writers."""
    settings = get_settings()
    if paths is None:
        paths = [DATA_DIR / "activity.jsonl", Path(settings.alert_log_path)]
        # Process stdout/stderr when supervised (launchd locally, Docker on
        # the NAS logs via the json-file driver instead).
        paths.extend((DATA_DIR / "logs").glob("*.log"))
    max_bytes = max_bytes or settings.log_rotate_max_mb * 1024 * 1024
    keep = keep if keep is not None else settings.log_rotate_keep
    rotated: list[str] = []
    for path in paths:
        try:
            if not path.exists() or path.stat().st_size <= max_bytes:
                continue
            oldest = path.with_name(f"{path.name}.{keep}")
            if oldest.exists():
                oldest.unlink()
            for index in range(keep - 1, 0, -1):
                source = path.with_name(f"{path.name}.{index}")
                if source.exists():
                    source.rename(path.with_name(f"{path.name}.{index + 1}"))
            if keep >= 1:
                shutil.copyfile(path, path.with_name(f"{path.name}.1"))
            with path.open("r+") as handle:
                handle.truncate(0)
            rotated.append(str(path))
        except OSError:
            logger.exception("log rotation failed for %s", path)
    return rotated


def backup_database(
    engine,
    *,
    now: Optional[datetime] = None,
    backup_dir: Optional[Path] = None,
    keep_days: Optional[int] = None,
    database_url: Optional[str] = None,
) -> Optional[Path]:
    """Consistent daily snapshot via VACUUM INTO; prunes old snapshots."""
    settings = get_settings()
    if not settings.backup_enabled:
        return None
    db_path = sqlite_db_path(database_url)
    if db_path is None or not db_path.exists():
        return None
    now = now or _naive_utc_now()
    backup_dir = backup_dir or Path(settings.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    keep_days = keep_days if keep_days is not None else settings.backup_keep_days

    target = backup_dir / f"campsite_watch-{now.date().isoformat()}.db"
    created: Optional[Path] = None
    if not target.exists():
        temp = target.with_suffix(".db.partial")
        if temp.exists():
            temp.unlink()
        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as conn:
            conn.exec_driver_sql(f"VACUUM INTO '{temp.as_posix()}'")
        temp.rename(target)
        created = target
        logger.info("database backup written %s", target.name)

    cutoff = now - timedelta(days=max(1, keep_days))
    for old in sorted(backup_dir.glob("campsite_watch-*.db")):
        try:
            day = datetime.strptime(old.stem, "campsite_watch-%Y-%m-%d")
        except ValueError:
            continue
        if day < cutoff:
            old.unlink(missing_ok=True)
    return created


def restore_database(backup_path: Path, database_url: Optional[str] = None) -> Path:
    """Restore a snapshot over the configured SQLite file.

    The API process must be stopped first; this is an operator command, not a
    scheduled job.
    """
    db_path = sqlite_db_path(database_url)
    if db_path is None:
        raise ValueError("restore requires a file-backed sqlite DATABASE_URL")
    if not backup_path.exists():
        raise FileNotFoundError(backup_path)
    check = sa.create_engine(f"sqlite:///{backup_path}")
    try:
        with check.connect() as conn:
            result = conn.exec_driver_sql("PRAGMA quick_check").scalar()
        if result != "ok":
            raise ValueError(f"backup failed integrity check: {result}")
    finally:
        check.dispose()
    if db_path.exists():
        shutil.copyfile(db_path, db_path.with_suffix(".db.pre-restore"))
    for suffix in ("-wal", "-shm"):
        stale = Path(str(db_path) + suffix)
        stale.unlink(missing_ok=True)
    shutil.copyfile(backup_path, db_path)
    return db_path


def disk_status(path: Optional[Path] = None) -> dict[str, Any]:
    settings = get_settings()
    path = path or DATA_DIR
    usage = shutil.disk_usage(path)
    free_gb = usage.free / (1024**3)
    db_path = sqlite_db_path()
    db_size_mb = (
        db_path.stat().st_size / (1024**2)
        if db_path is not None and db_path.exists()
        else 0.0
    )
    return {
        "disk_free_gb": round(free_gb, 2),
        "db_size_mb": round(db_size_mb, 2),
        "storage_ok": free_gb >= settings.disk_min_free_gb,
    }


def _maybe_vacuum(session: Session, engine, now: datetime) -> bool:
    """Reclaim file space only when the freelist makes it worth a write lock."""
    connection = session.connection()
    page_size = connection.exec_driver_sql("PRAGMA page_size").scalar() or 4096
    page_count = connection.exec_driver_sql("PRAGMA page_count").scalar() or 0
    freelist = connection.exec_driver_sql("PRAGMA freelist_count").scalar() or 0
    free_bytes = int(freelist) * int(page_size)
    total_bytes = max(1, int(page_count) * int(page_size))
    if free_bytes < _VACUUM_MIN_FREE_BYTES and (
        free_bytes / total_bytes
    ) < _VACUUM_MIN_FREE_FRACTION:
        return False

    marker = session.get(SystemMarker, _VACUUM_MARKER)
    if marker and marker.value:
        try:
            last = datetime.fromisoformat(marker.value)
            if now - last < _VACUUM_MIN_INTERVAL:
                return False
        except ValueError:
            pass

    # Release this session's read snapshot so VACUUM can take its locks.
    session.rollback()
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("VACUUM")
    marker = session.get(SystemMarker, _VACUUM_MARKER)
    if marker is None:
        marker = SystemMarker(key=_VACUUM_MARKER, value=now.isoformat())
    else:
        marker.value = now.isoformat()
    session.add(marker)
    session.commit()
    logger.info(
        "vacuum reclaimed ~%.1f MB (freelist %s pages)",
        free_bytes / (1024**2),
        freelist,
    )
    return True


def run_maintenance(engine=None, now: Optional[datetime] = None) -> dict[str, Any]:
    """Full maintenance pass; every step is independent and non-fatal."""
    from backend.app.db.session import engine as default_engine

    engine = engine or default_engine
    now = now or _naive_utc_now()
    summary: dict[str, Any] = {}
    with Session(engine) as session:
        try:
            summary.update(prune_observations(session, now))
            summary.update(prune_operational_history(session, now))
        except Exception:  # noqa: BLE001
            logger.exception("retention pruning failed")
        try:
            with engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as conn:
                conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:  # noqa: BLE001
            logger.exception("wal checkpoint failed")
        try:
            summary["vacuumed"] = _maybe_vacuum(session, engine, now)
        except Exception:  # noqa: BLE001
            logger.exception("vacuum failed")
    try:
        summary["rotated_logs"] = rotate_jsonl_logs()
    except Exception:  # noqa: BLE001
        logger.exception("log rotation failed")
    try:
        backup = backup_database(engine, now=now)
        summary["backup"] = str(backup) if backup else None
    except Exception:  # noqa: BLE001
        logger.exception("database backup failed")
    try:
        status = disk_status()
        summary.update(status)
        if not status["storage_ok"]:
            logger.warning(
                "low disk space: %.1f GB free (minimum %.1f GB)",
                status["disk_free_gb"],
                get_settings().disk_min_free_gb,
            )
    except Exception:  # noqa: BLE001
        logger.exception("disk status check failed")
    return summary
