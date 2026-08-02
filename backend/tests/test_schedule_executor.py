"""Focused persistence and leasing tests for the scheduler executor."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.models.schemas import (
    Campground,
    ReleaseCandidate,
    ScheduledCheck,
    SchedulerLease,
)
from backend.app.scheduler.executor import (
    acquire_scheduler_lease,
    claim_next_due_check,
    earliest_pending_check,
    heartbeat_scheduler_lease,
    mark_check_done,
    mark_check_failed,
    mark_check_skipped,
    materialize_release_candidate,
    persist_actions,
    recover_stale_running_checks,
    release_scheduler_lease,
    to_utc_naive,
)
from backend.app.scheduler.planner import (
    ActionKind,
    CadenceMode,
    PACIFIC_TIME,
    ScanScope,
    SchedulePriority,
    ScheduledAction,
)


@pytest.fixture
def engine(tmp_path):
    value = create_engine(
        f"sqlite:///{tmp_path}/schedule-executor.db",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(value)
    return value


def _action(
    *,
    parks: tuple[str, ...] = ("portola",),
    run_at: datetime,
    priority: SchedulePriority = SchedulePriority.ROUTINE,
    cadence: CadenceMode = CadenceMode.ROUTINE,
) -> ScheduledAction:
    return ScheduledAction(
        run_at=run_at,
        kind=ActionKind.INVENTORY_CHECK,
        scope=ScanScope(
            provider="reserve_california",
            park_ids=parks,
            arrival_date=date(2026, 9, 18),
            departure_date=date(2026, 9, 20),
        ),
        priority=priority,
        cadence=cadence,
        reason="test",
    )


def test_persist_actions_splits_parks_and_is_idempotent(engine):
    planned = _action(
        parks=("portola", "henry_cowell"),
        run_at=datetime(2026, 7, 28, 8, 0, tzinfo=PACIFIC_TIME),
    )
    now = datetime(2026, 7, 27, 12, tzinfo=UTC)

    with Session(engine) as session:
        first = persist_actions(session, [planned], now=now)
        second = persist_actions(session, [planned], now=now + timedelta(hours=1))
        rows = list(session.exec(select(ScheduledCheck)).all())

    assert len(first) == len(second) == len(rows) == 2
    assert {row.campground_external_id for row in rows} == {
        "portola",
        "henry_cowell",
    }
    assert len({row.idempotency_key for row in rows}) == 2
    assert all(row.due_at == datetime(2026, 7, 28, 15, 0) for row in rows)
    assert all(row.created_at == datetime(2026, 7, 27, 12, 0) for row in rows)


def test_timezone_conversion_is_naive_utc_across_dst_offsets():
    summer = datetime(2026, 7, 28, 8, 0, tzinfo=PACIFIC_TIME)
    winter = datetime(2026, 1, 28, 8, 0, tzinfo=PACIFIC_TIME)
    first_fallback = datetime(2026, 11, 1, 1, 30, tzinfo=PACIFIC_TIME, fold=0)
    second_fallback = datetime(2026, 11, 1, 1, 30, tzinfo=PACIFIC_TIME, fold=1)

    assert to_utc_naive(summer) == datetime(2026, 7, 28, 15, 0)
    assert to_utc_naive(winter) == datetime(2026, 1, 28, 16, 0)
    assert to_utc_naive(second_fallback) - to_utc_naive(first_fallback) == timedelta(
        hours=1
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        to_utc_naive(datetime(2026, 7, 28, 8, 0))


def test_global_lease_excludes_other_owner_and_recovers_after_expiry(engine):
    start = datetime(2026, 7, 27, 15, 0, tzinfo=UTC)
    with Session(engine) as owner_a, Session(engine) as owner_b:
        assert acquire_scheduler_lease(
            owner_a, "worker-a", now=start, lease_for=timedelta(seconds=30)
        )
        assert not acquire_scheduler_lease(
            owner_b,
            "worker-b",
            now=start + timedelta(seconds=10),
            lease_for=timedelta(seconds=30),
        )
        assert not heartbeat_scheduler_lease(
            owner_b, "worker-b", now=start + timedelta(seconds=10)
        )
        assert heartbeat_scheduler_lease(
            owner_a,
            "worker-a",
            now=start + timedelta(seconds=20),
            lease_for=timedelta(seconds=30),
        )
        assert not acquire_scheduler_lease(
            owner_b,
            "worker-b",
            now=start + timedelta(seconds=40),
            lease_for=timedelta(seconds=30),
        )
        assert acquire_scheduler_lease(
            owner_b,
            "worker-b",
            now=start + timedelta(seconds=51),
            lease_for=timedelta(seconds=30),
        )
        assert not release_scheduler_lease(owner_a, "worker-a")
        assert release_scheduler_lease(owner_b, "worker-b")
        assert owner_b.exec(select(SchedulerLease)).first() is None


def test_recover_stale_running_checks_only_requeues_expired_work(engine):
    now = datetime(2026, 7, 27, 15, 0)
    with Session(engine) as session:
        stale = ScheduledCheck(
            idempotency_key="stale",
            provider="reserve_california",
            campground_external_id="portola",
            arrival_date=date(2026, 9, 18),
            departure_date=date(2026, 9, 20),
            kind="inventory_check",
            cadence_mode="routine_30m",
            priority=10,
            due_at=now - timedelta(minutes=2),
            status="running",
            attempts=1,
            lease_owner="dead-worker",
            lease_until=now - timedelta(seconds=1),
        )
        live = ScheduledCheck(
            idempotency_key="live",
            provider="reserve_california",
            campground_external_id="henry_cowell",
            arrival_date=date(2026, 9, 18),
            departure_date=date(2026, 9, 20),
            kind="inventory_check",
            cadence_mode="routine_30m",
            priority=10,
            due_at=now - timedelta(minutes=1),
            status="running",
            attempts=1,
            lease_owner="live-worker",
            lease_until=now + timedelta(minutes=1),
        )
        session.add_all([stale, live])
        session.commit()

        assert recover_stale_running_checks(session, now=now) == 1
        session.refresh(stale)
        session.refresh(live)
        assert stale.status == "pending"
        assert stale.lease_owner is None
        assert "lease expired" in (stale.last_error or "")
        assert live.status == "running"
        assert live.lease_owner == "live-worker"


def test_claim_priority_then_due_and_owned_completion_transitions(engine):
    now = datetime(2026, 7, 27, 15, 0, tzinfo=UTC)
    actions = [
        _action(
            parks=("low",),
            run_at=now - timedelta(minutes=20),
            priority=SchedulePriority.ROUTINE,
        ),
        _action(
            parks=("high-later",),
            run_at=now - timedelta(minutes=1),
            priority=SchedulePriority.RELEASE_BURST,
            cadence=CadenceMode.RELEASE_BURST,
        ),
        _action(
            parks=("high-earlier",),
            run_at=now - timedelta(minutes=2),
            priority=SchedulePriority.RELEASE_BURST,
            cadence=CadenceMode.RELEASE_BURST,
        ),
    ]
    with Session(engine) as session:
        persist_actions(session, actions, now=now - timedelta(hours=1))

        first = claim_next_due_check(session, "worker-a", now=now)
        assert first is not None
        assert first.campground_external_id == "high-earlier"
        assert first.attempts == 1
        assert mark_check_done(
            session, first, "wrong-worker", now=now + timedelta(seconds=1)
        ) is None
        done = mark_check_done(
            session, first, "worker-a", now=now + timedelta(seconds=1)
        )
        assert done is not None and done.status == "done"

        second = claim_next_due_check(session, "worker-a", now=now)
        assert second is not None
        assert second.campground_external_id == "high-later"
        retried = mark_check_failed(
            session,
            second,
            "worker-a",
            error="HTTP 429",
            now=now + timedelta(seconds=2),
            retry_at=now + timedelta(seconds=32),
        )
        assert retried is not None
        assert retried.status == "pending"
        assert retried.due_at == datetime(2026, 7, 27, 15, 0, 32)
        assert claim_next_due_check(
            session, "worker-a", now=now + timedelta(seconds=31)
        ).campground_external_id == "low"

        skipped_claim = claim_next_due_check(
            session, "worker-a", now=now + timedelta(seconds=32)
        )
        assert skipped_claim is not None
        skipped = mark_check_skipped(
            session,
            skipped_claim,
            "worker-a",
            reason="provider disabled",
            now=now + timedelta(seconds=33),
        )
        assert skipped is not None and skipped.status == "skipped"


def test_release_candidate_materializes_only_upcoming_release_plan(engine):
    expected_release = datetime(2026, 7, 28, 15, 0)  # 08:00 Pacific, naive UTC
    now = datetime(2026, 7, 28, 14, 20, tzinfo=UTC)  # 07:20 Pacific
    with Session(engine) as session:
        campground = Campground(
            provider="reserve_california",
            external_id="portola",
            park_name="Portola Redwoods",
            campground_name="Portola Redwoods SP",
        )
        candidate = ReleaseCandidate(
            provider="reserve_california",
            campground_external_id="portola",
            park_name="Portola Redwoods",
            campground_name="Portola Redwoods SP",
            campsite_id="23",
            start_date=date(2026, 9, 18),
            end_date=date(2026, 9, 20),
            expected_release_at=expected_release,
            evidence={"authoritative": True, "signal": "locked_cancellation"},
        )
        session.add_all([campground, candidate])
        session.commit()
        session.refresh(candidate)

        rows = materialize_release_candidate(
            session,
            candidate,
            now=now,
            include_routine=False,
        )
        repeated = materialize_release_candidate(
            session,
            candidate,
            now=now,
            include_routine=False,
        )

        assert len(rows) == len(repeated) == 55
        assert len(list(session.exec(select(ScheduledCheck)).all())) == 55
        assert rows[0].due_at == datetime(2026, 7, 28, 14, 30)
        assert {row.campground_external_id for row in rows} == {"portola"}
        next_row = earliest_pending_check(session)
        assert next_row is not None
        assert next_row.due_at == datetime(2026, 7, 28, 14, 30)
