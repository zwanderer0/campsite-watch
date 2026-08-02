"""APScheduler wiring for continuous monitoring + daily digest."""
from __future__ import annotations

import asyncio
import logging
import os
import socket
from datetime import UTC, date, datetime, timedelta
from typing import Optional
from uuid import uuid4
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import and_, or_, update
from sqlmodel import col, select

from backend.app.core.config import get_settings
from backend.app.db.session import session_scope
from backend.app.models.schemas import (
    AvailabilityEpisode,
    Campground,
    Preferences,
    ReleaseCandidate,
    ScanRun,
    ScheduledCheck,
)
from backend.app.scheduler.executor import (
    acquire_scheduler_lease,
    claim_next_due_check,
    mark_check_done,
    mark_check_failed,
    mark_check_skipped,
    materialize_release_candidate,
    persist_actions,
    recover_stale_running_checks,
    release_scheduler_lease,
)
from backend.app.scheduler.planner import (
    ActionKind,
    PACIFIC_TIME,
    RateLimitOverride,
    ScanScope,
    apply_rate_limit,
    county_daily_plan,
    filter_upcoming,
    reserve_california_inventory_window_plan,
    six_month_inventory_horizon,
    sort_actions,
    transition_cadence,
)
from backend.app.services.polling_policy import (
    may_poll,
    network_polling_enabled,
    permitted_provider_keys,
)
from backend.app.services.scan_coordinator import run_coordinated_scan
from backend.app.services.search_window import generate_weekend_windows

logger = logging.getLogger("campsite_watch.scheduler")

_scheduler: Optional[AsyncIOScheduler] = None
_scan_lock = asyncio.Lock()
_digest_lock = asyncio.Lock()
_OWNER_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:10]}"
_EXECUTION_LEASE = timedelta(minutes=3)
_COUNTY_PROVIDERS = {"santa_clara", "san_mateo"}
_RESERVE_CALIFORNIA_WINDOW_PARKS = {"rca:695", "rca:655"}


def _telegram_configured(settings=None) -> bool:
    """Return whether Telegram delivery has every required explicit setting."""

    settings = settings or get_settings()
    return bool(
        settings.telegram_enabled
        and (settings.telegram_bot_token or "").strip()
        and (settings.telegram_chat_id or "").strip()
    )


def _providers_needing_startup_scan(settings=None) -> set[str]:
    """Return only provider groups whose stored live proofs are stale."""
    settings = settings or get_settings()
    cutoff = datetime.utcnow() - timedelta(
        seconds=max(60, settings.routine_scan_interval_seconds)
    )
    with session_scope() as session:
        campgrounds = list(
            session.exec(
                select(Campground).where(Campground.enabled == True)  # noqa: E712
            ).all()
        )
        live = [campground for campground in campgrounds if may_poll(campground)]
        return {
            campground.provider
            for campground in live
            if campground.last_success_at is None
            or campground.last_success_at < cutoff
        }


def _startup_scan_needed(settings=None) -> bool:
    return bool(_providers_needing_startup_scan(settings))


async def _job_scan() -> None:
    if not network_polling_enabled():
        return
    if _scan_lock.locked():
        logger.info("scan already running; skip tick")
        return
    async with _scan_lock:
        routine_providers = sorted(
            permitted_provider_keys() - _COUNTY_PROVIDERS
        )
        for provider in routine_providers:
            logger.info("routine provider scan starting provider=%s", provider)
            with session_scope() as session:
                run = await run_coordinated_scan(
                    session,
                    only_provider=provider,
                )
                if run is None:
                    logger.info("scan admission busy; routine tick stopped")
                    return
                logger.info(
                    "scan done provider=%s status=%s scanned=%s openings=%s alerts=%s errors=%s",
                    provider,
                    run.status,
                    run.campgrounds_scanned,
                    run.openings_found,
                    run.alerts_sent,
                    len(run.errors or []),
                )


async def _job_startup_scan() -> None:
    """Refresh stale provider groups without re-hitting recently proven ones."""
    if not network_polling_enabled():
        return
    if _scan_lock.locked():
        logger.info("scan already running; skip startup tick")
        return
    providers = sorted(_providers_needing_startup_scan())
    if not providers:
        return
    async with _scan_lock:
        for provider in providers:
            logger.info("startup provider scan starting provider=%s", provider)
            with session_scope() as session:
                run = await run_coordinated_scan(
                    session,
                    only_provider=provider,
                )
                if run is None:
                    logger.info("scan admission busy; startup tick stopped")
                    return
                logger.info(
                    "startup scan done provider=%s status=%s scanned=%s "
                    "openings=%s alerts=%s errors=%s",
                    provider,
                    run.status,
                    run.campgrounds_scanned,
                    run.openings_found,
                    run.alerts_sent,
                    len(run.errors or []),
                )


def _target_fridays(settings, prefs: Preferences) -> list[date]:
    windows = generate_weekend_windows(
        weekend_count=settings.weekend_count,
        horizon_days=max(settings.horizon_days, 84),
        tz_name=settings.timezone,
        monitor_1_night=getattr(prefs, "monitor_1_night", True),
        monitor_2_night=getattr(prefs, "monitor_2_night", True),
        monitor_3_night=getattr(prefs, "monitor_3_night", True),
        monitor_anytime_booking=getattr(prefs, "monitor_anytime_booking", True),
    )
    fridays: set[date] = set()
    for window in windows:
        start = window.start
        friday = start - timedelta(days=(start.weekday() - 4) % 7)
        fridays.add(friday)
    return sorted(fridays)


def _as_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _inventory_window_scope(
    local_day: date,
    campground: Campground,
) -> Optional[ScanScope]:
    """Return the weekend affected by today's six-calendar-month boundary."""

    horizon_day = six_month_inventory_horizon(local_day)
    if not isinstance(horizon_day, date) or horizon_day.weekday() not in {4, 5}:
        return None
    weekend_friday = (
        horizon_day
        if horizon_day.weekday() == 4
        else horizon_day - timedelta(days=1)
    )
    return ScanScope(
        provider=campground.provider,
        park_ids=(campground.external_id,),
        arrival_date=weekend_friday,
        departure_date=weekend_friday + timedelta(days=2),
    )


def _materialize_inventory_window_checks(
    session,
    *,
    now: datetime,
    timezone_name: str,
) -> list[ScheduledCheck]:
    """Persist one warning-free six-month-window plan per configured park."""

    now_utc = _as_aware_utc(now)
    local_now = now_utc.astimezone(ZoneInfo(timezone_name))
    grace = local_now - timedelta(seconds=75)
    rows: list[ScheduledCheck] = []
    campgrounds = list(
        session.exec(
            select(Campground)
            .where(Campground.enabled == True)  # noqa: E712
            .where(Campground.provider == "reserve_california")
            .where(
                col(Campground.external_id).in_(
                    _RESERVE_CALIFORNIA_WINDOW_PARKS
                )
            )
        ).all()
    )
    for campground in campgrounds:
        if not may_poll(campground):
            continue
        scope = _inventory_window_scope(local_now.date(), campground)
        if scope is None:
            continue
        actions = reserve_california_inventory_window_plan(
            local_now.date(),
            scope,
        )

        retry_at = campground.next_retry_at
        if retry_at and _as_aware_utc(retry_at) > now_utc:
            retry_aware = _as_aware_utc(retry_at)
            inventory = tuple(
                action
                for action in actions
                if action.kind == ActionKind.INVENTORY_CHECK
            )
            local_only = tuple(
                action
                for action in actions
                if action.kind != ActionKind.INVENTORY_CHECK
            )
            limited_inventory = apply_rate_limit(
                inventory,
                RateLimitOverride(
                    provider=campground.provider,
                    observed_at=grace,
                    not_before=retry_aware,
                    reason="persisted provider backoff",
                    scope=scope,
                ),
            )
            # Authentication preflight is also network-bound. Drop it while
            # backoff is active, but keep an inventory retry at the boundary.
            local_only = filter_upcoming(local_only, retry_aware)
            actions = sort_actions((*local_only, *limited_inventory))

        rows.extend(
            persist_actions(
                session,
                filter_upcoming(actions, grace),
                now=now_utc,
            )
        )
    return rows


async def _job_materialize_schedule() -> None:
    """Persist explicit release jobs and today's county checks idempotently."""
    if not network_polling_enabled():
        return
    settings = get_settings()
    now = datetime.now(UTC)
    with session_scope() as session:
        if not acquire_scheduler_lease(
            session,
            _OWNER_ID,
            now=now,
            lease_for=timedelta(seconds=20),
            name="schedule_materializer",
        ):
            return
        try:
            recover_stale_running_checks(session, now=now)
            candidates = list(
                session.exec(
                    select(ReleaseCandidate).where(
                        ReleaseCandidate.status == "pending"
                    )
                ).all()
            )
            for candidate in candidates:
                try:
                    materialize_release_candidate(
                        session,
                        candidate,
                        now=now,
                        include_routine=True,
                    )
                except (LookupError, ValueError):
                    logger.exception(
                        "release schedule materialization failed candidate=%s",
                        candidate.id,
                    )

            _materialize_inventory_window_checks(
                session,
                now=now,
                timezone_name=settings.timezone,
            )

            prefs = session.get(Preferences, 1)
            if not prefs:
                return
            local_now = now.astimezone(ZoneInfo(settings.timezone))
            day = local_now.date()
            grace = local_now - timedelta(seconds=75)
            campgrounds = list(
                session.exec(
                    select(Campground)
                    .where(Campground.enabled == True)  # noqa: E712
                ).all()
            )
            for campground in campgrounds:
                if campground.provider not in _COUNTY_PROVIDERS:
                    continue
                if not may_poll(campground):
                    continue
                for friday in _target_fridays(settings, prefs):
                    scope = ScanScope(
                        provider=campground.provider,
                        park_ids=(campground.external_id,),
                        arrival_date=friday,
                        departure_date=friday + timedelta(days=3),
                    )
                    actions = county_daily_plan(
                        day,
                        friday,
                        scope,
                        saturday_night_enabled=getattr(
                            prefs, "monitor_1_night", True
                        ),
                    )
                    persist_actions(
                        session,
                        filter_upcoming(actions, grace),
                        now=now,
                    )
        finally:
            release_scheduler_lease(
                session,
                _OWNER_ID,
                name="schedule_materializer",
            )


def _check_nights(check: ScheduledCheck) -> list[date]:
    nights: list[date] = []
    current = check.arrival_date
    while current < check.departure_date:
        nights.append(current)
        current += timedelta(days=1)
    return nights


def _coalesce_scoped_backoff_checks(
    session,
    check: ScheduledCheck,
    *,
    retry_at: datetime,
    now: datetime,
) -> int:
    """Skip superseded scoped checks so one retry owns the backoff boundary."""

    retry_db = _as_aware_utc(retry_at).replace(tzinfo=None)
    updated_at = _as_aware_utc(now).replace(tzinfo=None)
    statement = (
        update(ScheduledCheck)
        .where(ScheduledCheck.status == "pending")
        .where(ScheduledCheck.kind == ActionKind.INVENTORY_CHECK.value)
        .where(ScheduledCheck.provider == check.provider)
        .where(
            ScheduledCheck.campground_external_id
            == check.campground_external_id
        )
        .where(ScheduledCheck.arrival_date == check.arrival_date)
        .where(ScheduledCheck.departure_date == check.departure_date)
        .where(ScheduledCheck.due_at <= retry_db)
        .values(
            status="skipped",
            last_error="superseded by provider backoff",
            updated_at=updated_at,
            completed_at=updated_at,
        )
    )
    result = session.execute(statement)
    session.commit()
    session.expire_all()
    return int(result.rowcount or 0)


def _materialize_county_transition_followups(
    session,
    check: ScheduledCheck,
    run: ScanRun,
    *,
    now: datetime | None = None,
) -> list[ScheduledCheck]:
    """Add a bounded follow-up burst only for transitions in this scan."""

    if check.provider not in _COUNTY_PROVIDERS or run.finished_at is None:
        return []
    started_at = _as_aware_utc(run.started_at).replace(tzinfo=None)
    finished_at = _as_aware_utc(run.finished_at).replace(tzinfo=None)
    transitions = list(
        session.exec(
            select(AvailabilityEpisode)
            .where(AvailabilityEpisode.provider == check.provider)
            .where(
                AvailabilityEpisode.campground_external_id
                == check.campground_external_id
            )
            .where(AvailabilityEpisode.start_date < check.departure_date)
            .where(AvailabilityEpisode.end_date > check.arrival_date)
            .where(
                or_(
                    and_(
                        AvailabilityEpisode.opened_at >= started_at,
                        AvailabilityEpisode.opened_at <= finished_at,
                    ),
                    and_(
                        AvailabilityEpisode.closed_at.is_not(None),
                        AvailabilityEpisode.closed_at >= started_at,
                        AvailabilityEpisode.closed_at <= finished_at,
                    ),
                )
            )
        ).all()
    )
    transition_times = [
        value
        for episode in transitions
        for value in (episode.opened_at, episode.closed_at)
        if value is not None and started_at <= value <= finished_at
    ]
    if not transition_times:
        return []

    latest = max(transition_times)
    scope_kwargs = {
        "provider": check.provider,
        "park_ids": (check.campground_external_id,),
        "arrival_date": check.arrival_date,
        "departure_date": check.departure_date,
    }
    if check.search_variants:
        scope_kwargs["search_variants"] = tuple(check.search_variants)
    scope = ScanScope(**scope_kwargs)
    plan = transition_cadence(_as_aware_utc(latest), scope)
    reference = _as_aware_utc(now or run.finished_at)
    return persist_actions(
        session,
        filter_upcoming(plan, reference),
        now=reference,
    )


def _candidate_for_check(session, check: ScheduledCheck) -> Optional[ReleaseCandidate]:
    return session.exec(
        select(ReleaseCandidate)
        .where(ReleaseCandidate.provider == check.provider)
        .where(
            ReleaseCandidate.campground_external_id
            == check.campground_external_id
        )
        .where(ReleaseCandidate.start_date == check.arrival_date)
        .where(ReleaseCandidate.end_date == check.departure_date)
        .where(ReleaseCandidate.status == "pending")
        .order_by(col(ReleaseCandidate.expected_release_at).asc())
    ).first()


async def _execute_owner_warning(session, check: ScheduledCheck) -> None:
    candidate = _candidate_for_check(session, check)
    if not candidate:
        return
    from backend.app.services.notification_outbox import enqueue_notification

    local_due = check.due_at.replace(tzinfo=UTC).astimezone(PACIFIC_TIME)
    lead = 30 if local_due.hour == 7 and local_due.minute == 30 else 5
    enqueue_notification(
        session,
        idempotency_key=f"release-warning:{candidate.id}:{lead}m",
        channel="telegram",
        kind="release_warning",
        payload={
            "title": "CANCELLATION FOUND",
            "body": (
                f"{candidate.park_name}\n"
                f"Site: {candidate.campsite_name or candidate.campsite_id}\n"
                f"Dates: {candidate.start_date} to {candidate.end_date}\n"
                f"Expected release: {candidate.expected_release_at.isoformat()}Z\n"
                f"Prepare now — about {lead} minutes remain."
            ),
            "action_url": candidate.booking_url,
            "action_label": "Prepare",
            "disable_preview": False,
        },
    )
    if lead == 30:
        candidate.warned_30m_at = datetime.now(UTC).replace(tzinfo=None)
    else:
        candidate.warned_5m_at = datetime.now(UTC).replace(tzinfo=None)
    candidate.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(candidate)
    session.commit()


async def _execute_auth_preflight(session, check: ScheduledCheck) -> None:
    from backend.app.services.human_actions import (
        apply_auth_verification,
        ensure_human_action,
    )
    from backend.app.services.provider_auth import (
        ensure_provider_login,
        native_verification_is_fresh,
        provider_login_url,
    )

    # If the owner verified this provider in the real browser recently, trust
    # that. A headless re-check cannot see OAuth/Okta sessions that live only
    # in the native Chrome profile, and failing it here would re-raise a
    # sign-in action the owner already completed.
    if native_verification_is_fresh(check.provider):
        logger.info(
            "auth preflight skipped for %s: owner-verified in native browser",
            check.provider,
        )
        return

    result = await ensure_provider_login(check.provider)
    apply_auth_verification(session, check.provider, result)
    if result.get("ok"):
        return
    campground = session.exec(
        select(Campground)
        .where(Campground.provider == check.provider)
        .where(Campground.external_id == check.campground_external_id)
    ).first()
    if not campground:
        return
    ensure_human_action(
        session,
        provider=campground.provider,
        campground_external_id=campground.external_id,
        campground_name=campground.campground_name,
        action_type="sign_in",
        title="Sign in needed",
        detail=(
            "The watcher could not confirm a signed-in session. Open the "
            "browser, sign in there, then verify — monitoring keeps running "
            "meanwhile."
        ),
        action_url=provider_login_url(check.provider) or campground.booking_url,
    )


async def _execute_inventory_check(session, check: ScheduledCheck) -> str:
    campground = session.exec(
        select(Campground)
        .where(Campground.provider == check.provider)
        .where(Campground.external_id == check.campground_external_id)
    ).first()
    if not campground:
        return "missing campground"
    if not may_poll(campground):
        return "provider polling is not permitted"
    now = datetime.now(UTC).replace(tzinfo=None)
    if campground.next_retry_at and campground.next_retry_at > now:
        return f"rate limited until {campground.next_retry_at.isoformat()}Z"
    run = await run_coordinated_scan(
        session,
        only_provider=check.provider,
        only_campground_id=campground.id,
        scoped_nights=_check_nights(check),
    )
    if run is None:
        return "scan coordinator busy"
    if run.status in {"ok", "partial"}:
        _materialize_county_transition_followups(
            session,
            check,
            run,
        )
        return ""
    return run.notes or "; ".join(run.errors or []) or run.status


async def _job_execute_scheduled() -> None:
    """Claim and execute one due scoped action under a cross-process lease."""
    if not network_polling_enabled():
        return
    now = datetime.now(UTC)
    with session_scope() as session:
        if not acquire_scheduler_lease(
            session,
            _OWNER_ID,
            now=now,
            lease_for=_EXECUTION_LEASE,
        ):
            return
        check: Optional[ScheduledCheck] = None
        try:
            recover_stale_running_checks(session, now=now)
            check = claim_next_due_check(
                session,
                _OWNER_ID,
                now=now,
                lease_for=_EXECUTION_LEASE,
            )
            if not check:
                return
            if check.kind == ActionKind.OWNER_WARNING.value:
                await _execute_owner_warning(session, check)
                mark_check_done(session, check, _OWNER_ID)
            elif check.kind == ActionKind.AUTH_PREFLIGHT.value:
                await _execute_auth_preflight(session, check)
                mark_check_done(session, check, _OWNER_ID)
            elif check.kind == ActionKind.INVENTORY_CHECK.value:
                error = await _execute_inventory_check(session, check)
                if not error:
                    mark_check_done(session, check, _OWNER_ID)
                elif "not permitted" in error or "missing campground" in error:
                    mark_check_skipped(
                        session,
                        check,
                        _OWNER_ID,
                        reason=error,
                    )
                else:
                    retry_at = None
                    campground = session.exec(
                        select(Campground)
                        .where(Campground.provider == check.provider)
                        .where(
                            Campground.external_id
                            == check.campground_external_id
                        )
                    ).first()
                    if campground and campground.next_retry_at:
                        retry_at = campground.next_retry_at
                    if retry_at is not None:
                        _coalesce_scoped_backoff_checks(
                            session,
                            check,
                            retry_at=retry_at,
                            now=now,
                        )
                        mark_check_failed(
                            session,
                            check,
                            _OWNER_ID,
                            error=error,
                            retry_at=retry_at,
                        )
                    else:
                        mark_check_failed(
                            session,
                            check,
                            _OWNER_ID,
                            error=error,
                            retry_delay=timedelta(seconds=5),
                        )
            else:
                mark_check_skipped(
                    session,
                    check,
                    _OWNER_ID,
                    reason=f"unsupported scheduled action {check.kind}",
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("scheduled action failed check=%s", getattr(check, "id", None))
            if check:
                mark_check_failed(
                    session,
                    check,
                    _OWNER_ID,
                    error=str(exc)[:2000],
                    retry_delay=timedelta(seconds=30),
                )
        finally:
            release_scheduler_lease(session, _OWNER_ID)


async def _job_notification_outbox() -> None:
    if not _telegram_configured():
        return
    from backend.app.services.notification_outbox import process_due_notifications

    with session_scope() as session:
        result = await process_due_notifications(session)
    if result.selected:
        logger.info(
            "notification outbox selected=%s sent=%s retried=%s failed=%s",
            result.selected,
            result.sent,
            result.retried,
            result.failed,
        )


async def _job_verification_browser_cleanup() -> None:
    """Close abandoned private browser processes without affecting actions."""
    from backend.app.services.verification_browser import verification_browser

    closed = await verification_browser.close_idle(max_idle_seconds=900)
    if closed:
        logger.info("closed %s idle verification browser session(s)", closed)


async def _job_scheduler_heartbeat() -> None:
    """Prove the scheduler is actually executing jobs, not merely registered."""
    from backend.app.services.watchdog import write_heartbeat

    with session_scope() as session:
        write_heartbeat(session)


_maintenance_lock = asyncio.Lock()


async def _job_maintenance() -> None:
    """Bounded retention, log rotation, daily backup, disk health."""
    if _maintenance_lock.locked():
        return
    async with _maintenance_lock:
        from backend.app.services.maintenance import run_maintenance

        try:
            summary = await asyncio.to_thread(run_maintenance)
        except Exception:  # noqa: BLE001
            logger.exception("storage maintenance failed")
            return
        pruned = {
            key: value
            for key, value in summary.items()
            if isinstance(value, int) and value
        }
        logger.info(
            "maintenance done pruned=%s backup=%s disk_free_gb=%s db_mb=%s",
            pruned or "none",
            "yes" if summary.get("backup") else "no",
            summary.get("disk_free_gb"),
            summary.get("db_size_mb"),
        )


async def _job_daily_heartbeat() -> None:
    settings = get_settings()
    if not _telegram_configured(settings):
        return
    from backend.app.services.command_center import command_center_snapshot
    from backend.app.services.notification_outbox import enqueue_notification

    now = datetime.now(UTC)
    local_day = now.astimezone(ZoneInfo(settings.timezone)).date()
    with session_scope() as session:
        snapshot = command_center_snapshot(session)
        watcher = snapshot["watcher"]
        enqueue_notification(
            session,
            idempotency_key=f"daily-heartbeat:{local_day.isoformat()}",
            channel="telegram",
            kind="daily_heartbeat",
            payload={
                "title": "Campsite Watch heartbeat",
                "body": (
                    f"State: {watcher['label']}\n"
                    f"Last success: {watcher['last_success_at'] or 'none'}\n"
                    f"Next check: {watcher['next_check_at'] or 'not scheduled'}\n"
                    f"Human action: {'yes' if snapshot['human_action'] else 'none'}"
                ),
            },
            now=now,
        )
        session.commit()


async def _job_daily_digest() -> None:
    if _digest_lock.locked():
        return
    async with _digest_lock:
        settings = get_settings()
        if not settings.openai_daily_digest and not _telegram_configured(settings):
            return
        logger.info("daily digest starting")
        try:
            from backend.app.services.daily_digest import run_daily_digest

            with session_scope() as session:
                result = await run_daily_digest(session)
            logger.info(
                "daily digest done ok=%s chars=%s",
                result.get("ok"),
                result.get("chars"),
            )
        except Exception:  # noqa: BLE001
            logger.exception("daily digest failed")


def start_scheduler() -> AsyncIOScheduler:
    global _scheduler
    settings = get_settings()
    if _scheduler and _scheduler.running:
        return _scheduler
    sched = AsyncIOScheduler(timezone=settings.timezone)
    live_polling = network_polling_enabled()
    telegram_ready = _telegram_configured(settings)
    if live_polling:
        sched.add_job(
            _job_scan,
            "interval",
            seconds=settings.routine_scan_interval_seconds,
            id="campsite_scan",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # Fire shortly after startup only when stored live proofs are stale.
        # A quick restart otherwise waits for the normal interval, avoiding a
        # redundant provider burst that can itself trigger anti-abuse walls.
        if _startup_scan_needed(settings):
            sched.add_job(
                _job_startup_scan,
                "date",
                id="campsite_scan_startup",
                replace_existing=True,
            )
        else:
            logger.info(
                "startup inventory scan skipped; all live parks were verified "
                "within the routine interval"
            )
        sched.add_job(
            _job_materialize_schedule,
            "interval",
            seconds=60,
            id="schedule_materializer",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        sched.add_job(
            _job_materialize_schedule,
            "date",
            id="schedule_materializer_startup",
            replace_existing=True,
        )
        sched.add_job(
            _job_execute_scheduled,
            "interval",
            seconds=1,
            id="scheduled_check_executor",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
    else:
        logger.info("live scan scheduler disabled: no permitted polling providers configured")

    sched.add_job(
        _job_verification_browser_cleanup,
        "interval",
        seconds=60,
        id="verification_browser_cleanup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    # Always scheduled: the process watchdog reads this beat and exits the
    # process when the scheduler stops executing jobs while HTTP still lives.
    sched.add_job(
        _job_scheduler_heartbeat,
        "interval",
        seconds=60,
        id="scheduler_heartbeat",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    if getattr(settings, "maintenance_enabled", True):
        sched.add_job(
            _job_maintenance,
            "interval",
            seconds=max(
                300, getattr(settings, "maintenance_interval_seconds", 3600)
            ),
            id="storage_maintenance",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        sched.add_job(
            _job_maintenance,
            "date",
            id="storage_maintenance_startup",
            replace_existing=True,
        )

    if telegram_ready:
        sched.add_job(
            _job_notification_outbox,
            "interval",
            seconds=1,
            id="telegram_outbox",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    # Daily Telegram summary (default 08:00 local / America/Los_Angeles)
    hour = int(getattr(settings, "openai_daily_digest_hour", 8) or 8)
    if telegram_ready:
        sched.add_job(
            _job_daily_heartbeat,
            CronTrigger(hour=hour, minute=0, timezone=settings.timezone),
            id="daily_heartbeat",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
    if settings.openai_daily_digest or telegram_ready:
        sched.add_job(
            _job_daily_digest,
            CronTrigger(hour=hour, minute=5, timezone=settings.timezone),
            id="daily_digest",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        logger.info("daily digest scheduled hour=%s tz=%s", hour, settings.timezone)
    sched.start()
    _scheduler = sched
    logger.info(
        "scheduler started routine_interval=%ss live_polling=%s telegram=%s",
        settings.routine_scan_interval_seconds,
        live_polling,
        telegram_ready,
    )
    return sched


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
