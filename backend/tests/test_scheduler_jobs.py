"""Runtime wiring tests that never execute provider or Telegram requests."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.models.schemas import (
    AvailabilityEpisode,
    Campground,
    ScanRun,
    ScheduledCheck,
)
from backend.app.scheduler import jobs
from backend.app.scheduler.planner import ActionKind


class FakeScheduler:
    def __init__(self, *, timezone):
        self.timezone = timezone
        self.jobs: list[dict[str, object]] = []
        self.running = False

    def add_job(self, func, trigger, **kwargs):
        self.jobs.append({"func": func, "trigger": trigger, **kwargs})

    def start(self):
        self.running = True

    def shutdown(self, *, wait):
        self.running = False


@pytest.fixture
def engine(tmp_path):
    value = create_engine(
        f"sqlite:///{tmp_path}/scheduler-jobs.db",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(value)
    return value


def _settings(*, telegram: bool = False, digest: bool = False):
    return SimpleNamespace(
        timezone="America/Los_Angeles",
        routine_scan_interval_seconds=1777,
        scan_interval_seconds=123,
        telegram_enabled=telegram,
        telegram_bot_token="test-token" if telegram else "",
        telegram_chat_id="test-chat" if telegram else "",
        openai_daily_digest=digest,
        openai_daily_digest_hour=8,
    )


def _start(monkeypatch, *, live: bool, telegram: bool, digest: bool = False):
    settings = _settings(telegram=telegram, digest=digest)
    monkeypatch.setattr(jobs, "get_settings", lambda: settings)
    monkeypatch.setattr(jobs, "network_polling_enabled", lambda: live)
    monkeypatch.setattr(jobs, "_startup_scan_needed", lambda _settings: live)
    monkeypatch.setattr(jobs, "AsyncIOScheduler", FakeScheduler)
    monkeypatch.setattr(jobs, "_scheduler", None)
    return jobs.start_scheduler()


def _by_id(scheduler: FakeScheduler) -> dict[str, dict[str, object]]:
    return {str(row["id"]): row for row in scheduler.jobs}


def test_start_scheduler_wires_durable_runtime_without_executing_jobs(monkeypatch):
    scheduler = _start(monkeypatch, live=True, telegram=True)
    configured = _by_id(scheduler)

    assert set(configured) == {
        "campsite_scan",
        "campsite_scan_startup",
        "schedule_materializer",
        "schedule_materializer_startup",
        "scheduled_check_executor",
        "verification_browser_cleanup",
        "scheduler_heartbeat",
        "storage_maintenance",
        "storage_maintenance_startup",
        "telegram_outbox",
        "daily_heartbeat",
        "daily_digest",
    }
    assert configured["campsite_scan"]["seconds"] == 1777
    assert configured["campsite_scan"]["seconds"] != 123
    assert configured["schedule_materializer"]["seconds"] == 60
    assert configured["scheduled_check_executor"]["seconds"] == 1
    assert configured["telegram_outbox"]["seconds"] == 1
    assert configured["verification_browser_cleanup"]["seconds"] == 60
    assert configured["schedule_materializer_startup"]["trigger"] == "date"
    assert scheduler.running is True


def test_recent_live_proofs_skip_redundant_startup_scan(engine, monkeypatch):
    now = datetime.utcnow()
    with Session(engine) as session:
        session.add(
            Campground(
                provider="reserve_america",
                external_id="del_valle",
                park_name="East Bay",
                campground_name="Del Valle",
                enabled=True,
                last_success_at=now,
            )
        )
        session.commit()

    @contextmanager
    def scoped():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr(jobs, "session_scope", scoped)
    monkeypatch.setattr(jobs, "may_poll", lambda _campground: True)

    assert jobs._providers_needing_startup_scan(_settings()) == set()
    assert jobs._startup_scan_needed(_settings()) is False

    with Session(engine) as session:
        campground = session.exec(select(Campground)).one()
        campground.last_success_at = now - timedelta(hours=1)
        session.add(campground)
        session.commit()

    assert jobs._providers_needing_startup_scan(_settings()) == {
        "reserve_america"
    }
    assert jobs._startup_scan_needed(_settings()) is True


def test_polling_jobs_stay_disabled_while_telegram_ops_remain_available(
    monkeypatch,
):
    scheduler = _start(monkeypatch, live=False, telegram=True)
    configured = _by_id(scheduler)

    assert set(configured) == {
        "verification_browser_cleanup",
        "scheduler_heartbeat",
        "storage_maintenance",
        "storage_maintenance_startup",
        "telegram_outbox",
        "daily_heartbeat",
        "daily_digest",
    }
    assert not {
        "campsite_scan",
        "campsite_scan_startup",
        "schedule_materializer",
        "schedule_materializer_startup",
        "scheduled_check_executor",
    }.intersection(configured)


def test_blank_telegram_does_not_register_delivery_or_heartbeat(monkeypatch):
    scheduler = _start(monkeypatch, live=False, telegram=False, digest=False)
    assert set(_by_id(scheduler)) == {
        "verification_browser_cleanup",
        "scheduler_heartbeat",
        "storage_maintenance",
        "storage_maintenance_startup",
    }
    assert scheduler.running is True


@pytest.mark.asyncio
async def test_runtime_polling_workers_recheck_the_global_gate(monkeypatch):
    session_factory = Mock(side_effect=AssertionError("session must not open"))
    scan = AsyncMock()
    monkeypatch.setattr(jobs, "network_polling_enabled", lambda: False)
    monkeypatch.setattr(jobs, "session_scope", session_factory)
    monkeypatch.setattr(jobs, "run_coordinated_scan", scan)

    await jobs._job_scan()
    await jobs._job_materialize_schedule()
    await jobs._job_execute_scheduled()

    session_factory.assert_not_called()
    scan.assert_not_awaited()


@pytest.mark.asyncio
async def test_telegram_workers_recheck_blank_config_before_opening_session(
    monkeypatch,
):
    session_factory = Mock(side_effect=AssertionError("session must not open"))
    monkeypatch.setattr(jobs, "get_settings", lambda: _settings(telegram=False))
    monkeypatch.setattr(jobs, "session_scope", session_factory)

    await jobs._job_notification_outbox()
    await jobs._job_daily_heartbeat()

    session_factory.assert_not_called()


@pytest.mark.asyncio
async def test_rate_limit_failure_passes_retry_at_without_retry_delay(monkeypatch):
    retry_at = datetime(2026, 7, 27, 15, 2)
    campground = SimpleNamespace(next_retry_at=retry_at)

    class QueryResult:
        def first(self):
            return campground

    class FakeSession:
        def exec(self, _statement):
            return QueryResult()

    fake_session = FakeSession()

    @contextmanager
    def fake_session_scope():
        yield fake_session

    check = ScheduledCheck(
        id=42,
        idempotency_key="rate-limited",
        provider="reserve_california",
        campground_external_id="portola",
        arrival_date=datetime(2026, 9, 18).date(),
        departure_date=datetime(2026, 9, 20).date(),
        kind=ActionKind.INVENTORY_CHECK.value,
        cadence_mode="release_burst_5s",
        priority=80,
        due_at=datetime(2026, 7, 27, 15, 0),
        status="running",
        attempts=1,
        lease_owner=jobs._OWNER_ID,
    )
    failed = Mock()
    monkeypatch.setattr(jobs, "network_polling_enabled", lambda: True)
    monkeypatch.setattr(jobs, "session_scope", fake_session_scope)
    monkeypatch.setattr(jobs, "acquire_scheduler_lease", lambda *a, **k: True)
    monkeypatch.setattr(jobs, "recover_stale_running_checks", lambda *a, **k: 0)
    monkeypatch.setattr(jobs, "claim_next_due_check", lambda *a, **k: check)
    monkeypatch.setattr(
        jobs,
        "_execute_inventory_check",
        AsyncMock(return_value="rate limited"),
    )
    monkeypatch.setattr(jobs, "mark_check_failed", failed)
    monkeypatch.setattr(
        jobs,
        "_coalesce_scoped_backoff_checks",
        Mock(return_value=0),
    )
    monkeypatch.setattr(jobs, "release_scheduler_lease", lambda *a, **k: True)

    await jobs._job_execute_scheduled()

    failed.assert_called_once()
    assert failed.call_args.kwargs["retry_at"] == retry_at
    assert "retry_delay" not in failed.call_args.kwargs


def _reserve_california_campground(
    external_id: str,
    *,
    enabled: bool = True,
    retry_at: datetime | None = None,
) -> Campground:
    return Campground(
        provider="reserve_california",
        external_id=external_id,
        park_name="California State Parks",
        campground_name=external_id,
        enabled=enabled,
        next_retry_at=retry_at,
    )


def test_six_month_window_only_targets_friday_or_saturday_weekends():
    campground = _reserve_california_campground("rca:695")

    friday = jobs._inventory_window_scope(date(2026, 7, 1), campground)
    saturday = jobs._inventory_window_scope(date(2026, 7, 2), campground)
    sunday = jobs._inventory_window_scope(date(2026, 7, 3), campground)

    assert friday is not None
    assert friday.arrival_date == date(2027, 1, 1)
    assert friday.departure_date == date(2027, 1, 3)
    assert saturday is not None
    assert saturday.arrival_date == date(2027, 1, 1)
    assert saturday.departure_date == date(2027, 1, 3)
    assert sunday is None


def test_inventory_window_materializes_once_per_permitted_park_without_warnings(
    engine,
    monkeypatch,
):
    now = datetime(2026, 7, 1, 14, 20, tzinfo=UTC)  # 07:20 Pacific
    monkeypatch.setattr(jobs, "may_poll", lambda campground: True)
    with Session(engine) as session:
        session.add_all(
            [
                _reserve_california_campground("rca:695"),
                _reserve_california_campground("rca:655"),
                _reserve_california_campground("rca:685"),
                _reserve_california_campground("rca:695-disabled", enabled=False),
            ]
        )
        session.commit()

        first = jobs._materialize_inventory_window_checks(
            session,
            now=now,
            timezone_name="America/Los_Angeles",
        )
        repeated = jobs._materialize_inventory_window_checks(
            session,
            now=now,
            timezone_name="America/Los_Angeles",
        )
        rows = list(session.exec(select(ScheduledCheck)).all())

    assert len(first) == len(repeated) == len(rows) == 8
    assert {row.campground_external_id for row in rows} == {
        "rca:695",
        "rca:655",
    }
    assert all(row.kind != ActionKind.OWNER_WARNING.value for row in rows)
    assert len(
        {(row.campground_external_id, row.due_at) for row in rows}
    ) == len(rows)
    assert min(row.due_at for row in rows) == datetime(2026, 7, 1, 14, 55)
    assert max(row.due_at for row in rows) == datetime(2026, 7, 1, 15, 30)


def test_inventory_window_applies_existing_provider_backoff(engine, monkeypatch):
    now = datetime(2026, 7, 1, 14, 20, tzinfo=UTC)  # 07:20 Pacific
    retry_at = datetime(2026, 7, 1, 15, 5)  # 08:05 Pacific, naive UTC
    monkeypatch.setattr(jobs, "may_poll", lambda campground: True)
    with Session(engine) as session:
        session.add(
            _reserve_california_campground(
                "rca:695",
                retry_at=retry_at,
            )
        )
        session.commit()

        rows = jobs._materialize_inventory_window_checks(
            session,
            now=now,
            timezone_name="America/Los_Angeles",
        )

    assert rows
    assert min(row.due_at for row in rows) == retry_at
    assert all(row.kind == ActionKind.INVENTORY_CHECK.value for row in rows)
    assert all(row.due_at >= retry_at for row in rows)


def _scheduled_county_check() -> ScheduledCheck:
    return ScheduledCheck(
        idempotency_key="county-check",
        provider="santa_clara",
        campground_external_id="grant",
        arrival_date=date(2026, 8, 7),
        departure_date=date(2026, 8, 9),
        search_variants=["friday_sunday", "saturday_only"],
        kind=ActionKind.INVENTORY_CHECK.value,
        cadence_mode="county_active_60s",
        priority=45,
        due_at=datetime(2026, 7, 27, 15, 0),
        status="running",
    )


def test_county_transition_burst_only_starts_on_open_or_close(engine):
    check = _scheduled_county_check()
    first_run = ScanRun(
        started_at=datetime(2026, 7, 27, 15, 0),
        finished_at=datetime(2026, 7, 27, 15, 0, 20),
        status="ok",
    )
    episode = AvailabilityEpisode(
        opening_fingerprint="grant:23:weekend",
        episode_number=1,
        provider="santa_clara",
        campground_external_id="grant",
        campsite_id="23",
        start_date=date(2026, 8, 7),
        end_date=date(2026, 8, 9),
        state="open",
        opened_at=datetime(2026, 7, 27, 15, 0, 10),
        last_seen_at=datetime(2026, 7, 27, 15, 0, 10),
    )
    with Session(engine) as session:
        session.add_all([first_run, episode])
        session.commit()

        opened = jobs._materialize_county_transition_followups(
            session,
            check,
            first_run,
        )
        repeated = jobs._materialize_county_transition_followups(
            session,
            check,
            first_run,
        )
        assert len(opened) == len(repeated) == 15
        assert len(list(session.exec(select(ScheduledCheck)).all())) == 15

        unchanged_run = ScanRun(
            started_at=datetime(2026, 7, 27, 15, 2),
            finished_at=datetime(2026, 7, 27, 15, 2, 20),
            status="ok",
        )
        session.add(unchanged_run)
        session.commit()
        assert (
            jobs._materialize_county_transition_followups(
                session,
                check,
                unchanged_run,
            )
            == []
        )
        assert len(list(session.exec(select(ScheduledCheck)).all())) == 15

        episode.state = "closed"
        episode.closed_at = datetime(2026, 7, 27, 15, 5, 10)
        session.add(episode)
        closed_run = ScanRun(
            started_at=datetime(2026, 7, 27, 15, 5),
            finished_at=datetime(2026, 7, 27, 15, 5, 20),
            status="ok",
        )
        session.add(closed_run)
        session.commit()
        extended = jobs._materialize_county_transition_followups(
            session,
            check,
            closed_run,
        )
        all_rows = list(session.exec(select(ScheduledCheck)).all())

    assert len(extended) == 15
    assert len(all_rows) == 20
    assert max(row.due_at for row in all_rows) == datetime(
        2026, 7, 27, 15, 20, 10
    )


def test_backoff_coalesces_pending_checks_in_only_the_same_scope(engine):
    now = datetime(2026, 7, 27, 15, 0, tzinfo=UTC)
    retry_at = datetime(2026, 7, 27, 15, 5)
    current = _scheduled_county_check()
    current.provider = "reserve_california"
    current.campground_external_id = "rca:695"

    def pending(key: str, due_at: datetime, campground: str = "rca:695"):
        return ScheduledCheck(
            idempotency_key=key,
            provider="reserve_california",
            campground_external_id=campground,
            arrival_date=current.arrival_date,
            departure_date=current.departure_date,
            kind=ActionKind.INVENTORY_CHECK.value,
            cadence_mode="release_burst_5s",
            priority=80,
            due_at=due_at,
            status="pending",
        )

    before = pending("before", datetime(2026, 7, 27, 15, 4))
    boundary = pending("boundary", retry_at)
    after = pending("after", datetime(2026, 7, 27, 15, 5, 5))
    other = pending("other", datetime(2026, 7, 27, 15, 4), "rca:655")
    with Session(engine) as session:
        session.add_all([before, boundary, after, other])
        session.commit()

        assert (
            jobs._coalesce_scoped_backoff_checks(
                session,
                current,
                retry_at=retry_at,
                now=now,
            )
            == 2
        )
        for row in (before, boundary, after, other):
            session.refresh(row)

    assert before.status == boundary.status == "skipped"
    assert after.status == other.status == "pending"
