"""Durable persistence and claiming primitives for scheduler actions.

The planner in :mod:`backend.app.scheduler.planner` is intentionally pure.  This
module is the small database boundary that turns those immutable plans into
single-park work items.  It does not execute provider requests or send
notifications.

SQLite stores our timestamps without timezone metadata, so every value written
here is normalized to naive UTC.  State-changing helpers commit their own short
transaction so leases and claims are immediately visible to other processes.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Iterable

from sqlalchemy import delete, or_, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, col, select

from backend.app.models.schemas import (
    Campground,
    ReleaseCandidate,
    ScheduledCheck,
    SchedulerLease,
)
from backend.app.scheduler.planner import (
    PACIFIC_TIME,
    ScanScope,
    ScheduledAction,
    filter_upcoming,
    reserve_california_release_plan,
)

GLOBAL_LEASE_NAME = "scheduler_executor"
DEFAULT_LEASE_FOR = timedelta(seconds=30)
DEFAULT_RETRY_DELAY = timedelta(minutes=1)


def to_utc_naive(value: datetime) -> datetime:
    """Convert a timezone-aware datetime to the canonical database form.

    Rejecting naive input here prevents a Pacific wall time from silently being
    stored as UTC.  Internal ``now`` normalization is more permissive because
    the existing SQLModel records use ``datetime.utcnow`` and therefore already
    represent UTC without tzinfo.
    """

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(UTC).replace(tzinfo=None)


def _utc_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC).replace(tzinfo=None)
    if now.tzinfo is None or now.utcoffset() is None:
        # Database-originated timestamps in this application are naive UTC.
        return now
    return to_utc_naive(now)


def _utc_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _positive_duration(value: timedelta, name: str) -> None:
    if value <= timedelta(0):
        raise ValueError(f"{name} must be positive")


def _owner(value: str) -> str:
    owner = value.strip()
    if not owner:
        raise ValueError("owner_id is required")
    return owner


def _single_park_key(action: ScheduledAction, park_id: str) -> str:
    """Build the same key whether the source plan had one or many parks."""

    variants = ",".join(action.scope.search_variants)
    due = to_utc_naive(action.run_at).isoformat(timespec="microseconds")
    return (
        f"{action.scope.provider}|{park_id}|"
        f"{action.scope.arrival_date.isoformat()}|"
        f"{action.scope.departure_date.isoformat()}|{variants}|"
        f"{action.kind.value}|{action.cadence.value}|{due}Z"
    )


def persist_actions(
    session: Session,
    actions: Iterable[ScheduledAction],
    *,
    now: datetime | None = None,
) -> list[ScheduledCheck]:
    """Persist planned actions as idempotent, single-park checks.

    Re-planning the same semantic action is a no-op.  Existing rows are never
    reset or overwritten, which preserves their attempts and terminal state.
    """

    created_at = _utc_now(now)
    values_by_key: dict[str, dict[str, object]] = {}
    ordered_keys: list[str] = []

    for action in actions:
        due_at = to_utc_naive(action.run_at)
        for park_id in action.scope.park_ids:
            key = _single_park_key(action, park_id)
            if key in values_by_key:
                continue
            ordered_keys.append(key)
            values_by_key[key] = {
                "idempotency_key": key,
                "provider": action.scope.provider,
                "campground_external_id": park_id,
                "arrival_date": action.scope.arrival_date,
                "departure_date": action.scope.departure_date,
                "search_variants": list(action.scope.search_variants),
                "kind": action.kind.value,
                "cadence_mode": action.cadence.value,
                "priority": int(action.priority),
                "due_at": due_at,
                "status": "pending",
                "attempts": 0,
                "created_at": created_at,
                "updated_at": created_at,
            }

    if not ordered_keys:
        return []

    bind = session.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("scheduler persistence currently requires SQLite")

    for key in ordered_keys:
        statement = (
            sqlite_insert(ScheduledCheck)
            .values(**values_by_key[key])
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
        )
        session.execute(statement)
    session.commit()
    session.expire_all()

    rows = list(
        session.exec(
            select(ScheduledCheck).where(
                col(ScheduledCheck.idempotency_key).in_(ordered_keys)
            )
        ).all()
    )
    by_key = {row.idempotency_key: row for row in rows}
    return [by_key[key] for key in ordered_keys]


def acquire_scheduler_lease(
    session: Session,
    owner_id: str,
    *,
    now: datetime | None = None,
    lease_for: timedelta = DEFAULT_LEASE_FOR,
    name: str = GLOBAL_LEASE_NAME,
) -> bool:
    """Atomically acquire an expired/free singleton lease in SQLite.

    The conflict update's ``WHERE`` clause is evaluated by SQLite while holding
    its write lock, avoiding a select-then-update race between scheduler
    processes.  The current owner may reacquire to renew its lease.
    """

    owner = _owner(owner_id)
    _positive_duration(lease_for, "lease_for")
    lease_name = name.strip()
    if not lease_name:
        raise ValueError("lease name is required")
    acquired_at = _utc_now(now)
    expires_at = acquired_at + lease_for

    if session.get_bind().dialect.name != "sqlite":
        raise RuntimeError("scheduler leasing currently requires SQLite")

    statement = (
        sqlite_insert(SchedulerLease)
        .values(
            name=lease_name,
            owner_id=owner,
            acquired_at=acquired_at,
            expires_at=expires_at,
            heartbeat_at=acquired_at,
        )
        .on_conflict_do_update(
            index_elements=["name"],
            set_={
                "owner_id": owner,
                "acquired_at": acquired_at,
                "expires_at": expires_at,
                "heartbeat_at": acquired_at,
            },
            where=or_(
                SchedulerLease.owner_id == owner,
                SchedulerLease.expires_at <= acquired_at,
            ),
        )
    )
    result = session.execute(statement)
    session.commit()
    session.expire_all()
    return bool(result.rowcount)


def heartbeat_scheduler_lease(
    session: Session,
    owner_id: str,
    *,
    now: datetime | None = None,
    lease_for: timedelta = DEFAULT_LEASE_FOR,
    name: str = GLOBAL_LEASE_NAME,
) -> bool:
    """Extend a live lease only when the caller is still its owner."""

    owner = _owner(owner_id)
    _positive_duration(lease_for, "lease_for")
    heartbeat_at = _utc_now(now)
    statement = (
        update(SchedulerLease)
        .where(SchedulerLease.name == name)
        .where(SchedulerLease.owner_id == owner)
        .where(SchedulerLease.expires_at > heartbeat_at)
        .values(
            heartbeat_at=heartbeat_at,
            expires_at=heartbeat_at + lease_for,
        )
    )
    result = session.execute(statement)
    session.commit()
    session.expire_all()
    return bool(result.rowcount)


def release_scheduler_lease(
    session: Session,
    owner_id: str,
    *,
    name: str = GLOBAL_LEASE_NAME,
) -> bool:
    """Release a lease without allowing one process to release another's."""

    owner = _owner(owner_id)
    statement = (
        delete(SchedulerLease)
        .where(SchedulerLease.name == name)
        .where(SchedulerLease.owner_id == owner)
    )
    result = session.execute(statement)
    session.commit()
    session.expire_all()
    return bool(result.rowcount)


def recover_stale_running_checks(
    session: Session,
    *,
    now: datetime | None = None,
) -> int:
    """Return abandoned running checks to the pending queue."""

    recovered_at = _utc_now(now)
    statement = (
        update(ScheduledCheck)
        .where(ScheduledCheck.status == "running")
        .where(
            or_(
                ScheduledCheck.lease_until.is_(None),
                ScheduledCheck.lease_until <= recovered_at,
            )
        )
        .values(
            status="pending",
            lease_owner=None,
            lease_until=None,
            last_error="recovered after execution lease expired",
            updated_at=recovered_at,
            completed_at=None,
        )
    )
    result = session.execute(statement)
    session.commit()
    session.expire_all()
    return int(result.rowcount or 0)


def claim_next_due_check(
    session: Session,
    owner_id: str,
    *,
    now: datetime | None = None,
    lease_for: timedelta = DEFAULT_LEASE_FOR,
) -> ScheduledCheck | None:
    """Claim the highest-priority due check using a conditional update.

    Priority is intentionally the first ordering key, followed by due time and
    row id for deterministic ties.  The conditional update makes a concurrent
    selector lose cleanly instead of returning the same work item.
    """

    owner = _owner(owner_id)
    _positive_duration(lease_for, "lease_for")
    claimed_at = _utc_now(now)

    # A loser in a rare select/update race retries against the next visible row.
    for _ in range(8):
        check_id = session.exec(
            select(ScheduledCheck.id)
            .where(ScheduledCheck.status == "pending")
            .where(ScheduledCheck.due_at <= claimed_at)
            .order_by(
                col(ScheduledCheck.priority).desc(),
                col(ScheduledCheck.due_at).asc(),
                col(ScheduledCheck.id).asc(),
            )
            .limit(1)
        ).first()
        if check_id is None:
            session.rollback()
            return None

        statement = (
            update(ScheduledCheck)
            .where(ScheduledCheck.id == check_id)
            .where(ScheduledCheck.status == "pending")
            .where(ScheduledCheck.due_at <= claimed_at)
            .values(
                status="running",
                attempts=ScheduledCheck.attempts + 1,
                lease_owner=owner,
                lease_until=claimed_at + lease_for,
                updated_at=claimed_at,
                completed_at=None,
            )
        )
        result = session.execute(statement)
        session.commit()
        session.expire_all()
        if result.rowcount:
            return session.get(ScheduledCheck, check_id)
    return None


def _check_id(check: ScheduledCheck | int) -> int:
    value = check.id if isinstance(check, ScheduledCheck) else check
    if value is None:
        raise ValueError("scheduled check must be persisted")
    return int(value)


def _finish_check(
    session: Session,
    check: ScheduledCheck | int,
    owner_id: str,
    *,
    status: str,
    now: datetime | None,
    error: str | None = None,
) -> ScheduledCheck | None:
    owner = _owner(owner_id)
    check_id = _check_id(check)
    finished_at = _utc_now(now)
    statement = (
        update(ScheduledCheck)
        .where(ScheduledCheck.id == check_id)
        .where(ScheduledCheck.status == "running")
        .where(ScheduledCheck.lease_owner == owner)
        .values(
            status=status,
            lease_owner=None,
            lease_until=None,
            last_error=error,
            updated_at=finished_at,
            completed_at=finished_at,
        )
    )
    result = session.execute(statement)
    session.commit()
    session.expire_all()
    if not result.rowcount:
        return None
    return session.get(ScheduledCheck, check_id)


def mark_check_done(
    session: Session,
    check: ScheduledCheck | int,
    owner_id: str,
    *,
    now: datetime | None = None,
) -> ScheduledCheck | None:
    """Mark an owned running check successfully complete."""

    return _finish_check(
        session,
        check,
        owner_id,
        status="done",
        now=now,
    )


def mark_check_skipped(
    session: Session,
    check: ScheduledCheck | int,
    owner_id: str,
    *,
    reason: str,
    now: datetime | None = None,
) -> ScheduledCheck | None:
    """Mark an owned running check intentionally skipped."""

    return _finish_check(
        session,
        check,
        owner_id,
        status="skipped",
        now=now,
        error=reason,
    )


def mark_check_failed(
    session: Session,
    check: ScheduledCheck | int,
    owner_id: str,
    *,
    error: str,
    now: datetime | None = None,
    retry_delay: timedelta | None = DEFAULT_RETRY_DELAY,
    retry_at: datetime | None = None,
    max_attempts: int | None = 3,
) -> ScheduledCheck | None:
    """Record failure and either requeue or terminally fail an owned check.

    ``attempts`` is incremented when a check is claimed.  A retry is scheduled
    while attempts remain below ``max_attempts``.  Pass ``retry_delay=None`` for
    an immediate terminal failure, or ``retry_at`` for a provider-specified
    boundary such as an HTTP 429 ``retry_after``.
    """

    if retry_at is not None and retry_delay != DEFAULT_RETRY_DELAY:
        raise ValueError("provide retry_at or retry_delay, not both")
    if retry_delay is not None and retry_delay < timedelta(0):
        raise ValueError("retry_delay cannot be negative")
    if max_attempts is not None and max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    owner = _owner(owner_id)
    check_id = _check_id(check)
    failed_at = _utc_now(now)
    current = session.get(ScheduledCheck, check_id)
    if (
        current is None
        or current.status != "running"
        or current.lease_owner != owner
    ):
        session.rollback()
        return None

    can_retry = retry_delay is not None or retry_at is not None
    if max_attempts is not None and current.attempts >= max_attempts:
        can_retry = False

    if can_retry:
        if retry_at is not None:
            next_due = _utc_now(retry_at)
            if next_due < failed_at:
                raise ValueError("retry_at cannot precede now")
        else:
            next_due = failed_at + (retry_delay or timedelta(0))
        status = "pending"
        completed_at = None
    else:
        next_due = current.due_at
        status = "failed"
        completed_at = failed_at

    statement = (
        update(ScheduledCheck)
        .where(ScheduledCheck.id == check_id)
        .where(ScheduledCheck.status == "running")
        .where(ScheduledCheck.lease_owner == owner)
        .where(ScheduledCheck.attempts == current.attempts)
        .values(
            status=status,
            due_at=next_due,
            lease_owner=None,
            lease_until=None,
            last_error=error,
            updated_at=failed_at,
            completed_at=completed_at,
        )
    )
    result = session.execute(statement)
    session.commit()
    session.expire_all()
    if not result.rowcount:
        return None
    return session.get(ScheduledCheck, check_id)


def earliest_pending_check(session: Session) -> ScheduledCheck | None:
    """Return the chronologically earliest pending check without claiming it."""

    return session.exec(
        select(ScheduledCheck)
        .where(ScheduledCheck.status == "pending")
        .order_by(
            col(ScheduledCheck.due_at).asc(),
            col(ScheduledCheck.priority).desc(),
            col(ScheduledCheck.id).asc(),
        )
        .limit(1)
    ).first()


def materialize_release_candidate(
    session: Session,
    candidate: ReleaseCandidate,
    *,
    now: datetime | None = None,
    include_routine: bool = True,
    routine_until: datetime | None = None,
) -> list[ScheduledCheck]:
    """Persist the ReserveCalifornia plan for one explicit release candidate.

    This function never infers a candidate from unavailable inventory.  The
    supplied row must be pending and carry authoritative provider evidence.
    """

    if candidate.status != "pending":
        return []
    if candidate.provider != "reserve_california":
        raise ValueError("release plan requires a ReserveCalifornia candidate")
    if not (candidate.evidence or {}).get("authoritative"):
        raise ValueError("release candidate must contain authoritative evidence")

    campground = session.exec(
        select(Campground)
        .where(Campground.provider == candidate.provider)
        .where(Campground.external_id == candidate.campground_external_id)
    ).first()
    if campground is None:
        raise LookupError("release candidate campground is not configured")
    if not campground.enabled:
        return []

    release_instant = _utc_aware(candidate.expected_release_at)
    release_day = release_instant.astimezone(PACIFIC_TIME).date()
    scope = ScanScope(
        provider=candidate.provider,
        park_ids=(campground.external_id,),
        arrival_date=candidate.start_date,
        departure_date=candidate.end_date,
    )
    if routine_until is not None:
        routine_until = _utc_aware(routine_until)
    plan = reserve_california_release_plan(
        release_day,
        scope,
        include_routine=include_routine,
        routine_until=routine_until,
    )
    reference_now = _utc_aware(_utc_now(now))
    upcoming = filter_upcoming(plan, reference_now)
    return persist_actions(session, upcoming, now=reference_now)
