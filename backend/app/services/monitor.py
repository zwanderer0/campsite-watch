"""Core monitor: scan all enabled campgrounds, detect, alert."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Optional

from sqlmodel import Session, col, select

# noqa: keep typing

from backend.app.core.catalog import seed_campgrounds
from backend.app.core.config import get_settings
from backend.app.core.expert_criteria import EXPERT_PREFS, looks_rv_only
from backend.app.models.schemas import (
    AvailabilityEpisode,
    Campground,
    Opening,
    Preferences,
    ScanRun,
)
from backend.app.providers.base import ScanResult
from backend.app.providers.registry import get_provider
from backend.app.services import activity_log
from backend.app.services.alerting import deliver_alert
from backend.app.services.connection_health import should_scan_now, update_connection_health
from backend.app.services.polling_policy import disabled_reason, may_poll
from backend.app.services.release_candidates import (
    mark_matching_candidates_released,
    record_explicit_release_candidates,
)
from backend.app.services.detection import build_openings_from_nights, persist_observations
from backend.app.services.human_actions import (
    apply_scan_verification,
    ensure_human_action,
)
from backend.app.services.search_window import generate_weekend_windows

logger = logging.getLogger("campsite_watch.monitor")


def _fresh_episode_fingerprints(
    session: Session,
    campground: Campground,
    scanned_at: datetime,
) -> set[str]:
    """Return openings whose current availability episode began this scan."""
    cutoff = scanned_at - timedelta(seconds=1)
    rows = session.exec(
        select(AvailabilityEpisode.opening_fingerprint)
        .where(AvailabilityEpisode.provider == campground.provider)
        .where(
            AvailabilityEpisode.campground_external_id
            == campground.external_id
        )
        .where(AvailabilityEpisode.state == "open")
        .where(AvailabilityEpisode.opened_at >= cutoff)
    ).all()
    return {str(row) for row in rows}


def ensure_seeded(session: Session) -> None:
    settings = get_settings()
    prefs = session.get(Preferences, 1)
    if not prefs:
        # Expert/community cancel-monitor profile (see expert_criteria.py)
        ep = dict(EXPERT_PREFS)
        prefs = Preferences(
            id=1,
            adults=ep["adults"],
            vehicles=ep["vehicles"],
            equipment=ep["equipment"],
            site_type=ep["site_type"],
            max_drive_minutes=ep["max_drive_minutes"],
            prefer_saturday_night=ep["prefer_saturday_night"],
            prefer_fri_sun=ep["prefer_fri_sun"],
            prefer_drive_in=ep["prefer_drive_in"],
            walk_in_allowed=ep["walk_in_allowed"],
            prefer_fire_ring=ep["prefer_fire_ring"],
            exclude_group=ep["exclude_group"],
            exclude_horse=ep["exclude_horse"],
            exclude_bike_only=ep["exclude_bike_only"],
            exclude_rv_only=ep["exclude_rv_only"],
            exclude_accessible_only=ep["exclude_accessible_only"],
            exclude_cabin=ep["exclude_cabin"],
            exclude_yurt=ep["exclude_yurt"],
            monitor_1_night=ep["monitor_1_night"],
            monitor_2_night=ep["monitor_2_night"],
            monitor_3_night=ep["monitor_3_night"],
            monitor_anytime_booking=ep["monitor_anytime_booking"],
            alert_on_new_opening=ep["alert_on_new_opening"],
            alert_on_connection_break=ep["alert_on_connection_break"],
            prefer_redwoods=ep["prefer_redwoods"],
            prefer_shaded=ep["prefer_shaded"],
            origin_zip=ep["origin_zip"],
            origin_label=ep["origin_label"],
            owner_email=settings.owner_email,
        )
        session.add(prefs)
        session.commit()
    else:
        # Ensure new preference columns have sensible defaults on old DBs
        changed = False
        for attr, default in (
            ("monitor_1_night", True),
            ("monitor_2_night", True),
            ("monitor_3_night", True),
            ("monitor_anytime_booking", True),
            ("alert_on_new_opening", True),
            ("alert_on_connection_break", True),
            ("prefer_redwoods", True),
            ("prefer_shaded", True),
            ("origin_label", "Mountain View, CA"),
        ):
            if getattr(prefs, attr, None) is None:
                setattr(prefs, attr, default)
                changed = True
        # Owner wants group sites: force-align with expert profile once
        if getattr(prefs, "exclude_group", True) is True:
            prefs.exclude_group = False
            changed = True
        if changed:
            session.add(prefs)
            session.commit()

    by_name = {
        (c.provider, c.campground_name): c
        for c in session.exec(select(Campground)).all()
    }
    for row in seed_campgrounds():
        key = (row["provider"], row["campground_name"])
        existing_row = by_name.get(key)
        if existing_row:
            existing_row.external_id = row["external_id"]
            existing_row.park_name = row["park_name"]
            existing_row.coverage_mode = row["coverage_mode"]
            existing_row.coverage_notes = row["coverage_notes"]
            existing_row.booking_url = row["booking_url"]
            existing_row.drive_minutes_from_94041 = row.get("drive_minutes_from_94041")
            existing_row.attributes = row.get("attributes") or {}
            existing_row.official_alert_supported = row.get(
                "official_alert_supported", False
            )
            session.add(existing_row)
            continue
        session.add(
            Campground(
                provider=row["provider"],
                external_id=row["external_id"],
                park_name=row["park_name"],
                campground_name=row["campground_name"],
                enabled=True,
                coverage_mode=row["coverage_mode"],
                coverage_notes=row["coverage_notes"],
                booking_url=row["booking_url"],
                drive_minutes_from_94041=row.get("drive_minutes_from_94041"),
                attributes=row.get("attributes") or {},
                official_alert_supported=row.get("official_alert_supported", False),
            )
        )
    session.commit()


def reconcile_stale_scan_runs(session: Session, *, process_restarted: bool = False) -> int:
    """Mark scans interrupted by a process restart instead of leaving them running forever.

    During normal operation the age cutoff protects an active scan. At application
    startup, every persisted ``running`` row belongs to the previous process and is
    therefore safe to close immediately.
    """
    settings = get_settings()
    cutoff = datetime.utcnow() - timedelta(seconds=max(60, settings.scan_stale_after_seconds))
    statement = select(ScanRun).where(ScanRun.status == "running")
    if not process_restarted:
        statement = statement.where(ScanRun.started_at < cutoff)
    stale = list(session.exec(statement).all())
    if not stale:
        return 0
    now = datetime.utcnow()
    for run in stale:
        run.status = "interrupted"
        run.finished_at = now
        run.errors = [*(run.errors or []), "scan interrupted before completion; recovered on restart"]
        run.notes = (run.notes + "; recovered_stale_run=true").strip("; ")
        session.add(run)
    session.commit()
    activity_log.append(f"recovered {len(stale)} interrupted scan record(s)", level="warn")
    return len(stale)


def _cg_snapshot(cg: Campground) -> Campground:
    """Detached-ish copy safe for async network work outside the session."""
    return Campground(
        id=cg.id,
        provider=cg.provider,
        external_id=cg.external_id,
        park_name=cg.park_name,
        campground_name=cg.campground_name,
        enabled=cg.enabled,
        coverage_mode=cg.coverage_mode,
        coverage_notes=cg.coverage_notes,
        booking_url=cg.booking_url,
        drive_minutes_from_94041=cg.drive_minutes_from_94041,
        attributes=dict(cg.attributes or {}),
        official_alert_supported=cg.official_alert_supported,
        connection_state=cg.connection_state,
    )


async def _network_scan_one(
    cg: Campground,
    night_dates: list[date],
    *,
    timeout_s: float,
) -> tuple[int, str, str, ScanResult]:
    """HTTP-only scan for one campground (no DB). Hard timeout so Portola can't freeze forever."""
    cg_id = int(cg.id or 0)
    name = cg.campground_name
    provider_key = cg.provider
    activity_log.mark_park_active(name)
    activity_log.append(
        f"→ start {name} ({provider_key})",
        park=name,
        provider=provider_key,
    )

    def _progress(msg: str) -> None:
        activity_log.heartbeat(msg, park=name, provider=provider_key)

    try:
        provider = get_provider(provider_key)

        async def _call() -> ScanResult:
            # RCA accepts optional progress=; others ignore unknown kwargs via scan signature
            if provider_key == "reserve_california":
                return await provider.scan(cg, night_dates, progress=_progress)  # type: ignore[call-arg]
            return await provider.scan(cg, night_dates)

        result = await asyncio.wait_for(_call(), timeout=timeout_s)
    except asyncio.TimeoutError:
        result = ScanResult(
            campground_external_id=cg.external_id,
            provider=provider_key,
            ok=False,
            site_nights=[],
            error=f"scan_timeout after {int(timeout_s)}s — needs attention",
            notes="timeout; inventory incomplete for this cycle",
            scanned_at=datetime.utcnow(),
        )
        activity_log.append(
            f"  → TIMEOUT {name} after {int(timeout_s)}s",
            park=name,
            provider=provider_key,
            level="error",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("network scan failed %s", name)
        result = ScanResult(
            campground_external_id=cg.external_id,
            provider=provider_key,
            ok=False,
            site_nights=[],
            error=str(exc)[:2000],
            notes="exception during provider.scan",
            scanned_at=datetime.utcnow(),
        )
        activity_log.append(
            f"  → exception: {exc}",
            park=name,
            provider=provider_key,
            level="error",
        )
    return cg_id, name, provider_key, result


async def _scan_provider_group(
    provider_key: str,
    cgs: list[Campground],
    night_dates: list[date],
    *,
    timeout_s: float,
    done_counter: dict[str, int],
    total: int,
    counter_lock: asyncio.Lock,
) -> list[tuple[int, str, str, ScanResult]]:
    """Within a provider: sequential campgrounds (rate-limit friendly). Providers run in parallel."""
    out: list[tuple[int, str, str, ScanResult]] = []
    activity_log.append(
        f"provider {provider_key}: {len(cgs)} park(s) in parallel lane",
        provider=provider_key,
    )
    for cg in cgs:
        item = await _network_scan_one(cg, night_dates, timeout_s=timeout_s)
        out.append(item)
        async with counter_lock:
            done_counter["n"] += 1
            n = done_counter["n"]
        activity_log.mark_park_done(item[1], index=n)
        activity_log.set_scan_progress(
            in_progress=True,
            park=item[1],
            index=n,
            total=total,
            mode="parallel_by_provider",
        )
        avail_n = sum(1 for sn in (item[3].site_nights or []) if sn.status == "available")
        probe_n = sum(
            1
            for sn in (item[3].site_nights or [])
            if (sn.site_attributes or {}).get("probe")
        )
        note = ""
        if probe_n and avail_n == 0:
            note = " · portal probe only (no structured inventory)"
        activity_log.append(
            f"  → {'ok' if item[3].ok else 'FAIL'} {item[1]} · "
            f"{len(item[3].site_nights or [])} night-rows · {avail_n} available"
            f"{note}"
            + (f" · err={(item[3].error or '')[:100]}" if item[3].error else ""),
            park=item[1],
            provider=provider_key,
            level="error" if not item[3].ok else "info",
        )
        if not item[3].ok:
            activity_log.append(
                f"  ⚠ ACTION: {item[1]} needs attention — {item[3].error or 'scan failed'}",
                park=item[1],
                provider=provider_key,
                level="warn",
            )
    return out


def _apply_scan_result(
    session: Session,
    cg: Campground,
    result: ScanResult,
    prefs: Preferences,
    *,
    alert_new: bool,
    push_budget: dict[str, int],
    requested_nights: list[date],
) -> tuple[int, int, Optional[str]]:
    """Persist one network result. Returns (openings_count, alerts_count, error_or_none).

    push_budget tracks remaining Telegram/macos pushes for this scan so we never
    spam 200+ alerts (or deadlock the event loop for minutes).
    """
    settings = get_settings()
    max_scan = int(settings.max_push_alerts_per_scan)
    max_park = int(settings.max_push_alerts_per_park)
    openings_found = 0
    alerts_sent = 0
    err: Optional[str] = None

    cg.last_scan_at = result.scanned_at or datetime.utcnow()
    cg.last_scan_status = "ok" if result.ok else "error"
    if result.ok:
        cg.last_error = result.error
    else:
        cg.last_error = result.error
    attrs = dict(cg.attributes or {})
    if result.notes:
        attrs["last_scan_notes"] = result.notes
    if result.ok:
        attrs.pop("owner_marked_captcha_solved", None)
    elif "captcha" in (result.error or "").lower() or "captcha" in (result.notes or "").lower():
        attrs.pop("owner_marked_captcha_solved", None)
    if not result.ok:
        attrs["needs_attention"] = True
        attrs["attention_reason"] = (result.error or "scan failed")[:500]
    else:
        attrs.pop("needs_attention", None)
        attrs.pop("attention_reason", None)
    cg.attributes = attrs
    session.add(cg)
    session.commit()

    blocked_markers = (
        "captcha",
        "human verification",
        "human_verification",
        "waf",
        "sign in",
        "sign-in",
    )
    scan_text = f"{result.error or ''} {result.notes or ''}".lower()
    still_blocked = any(marker in scan_text for marker in blocked_markers)
    if result.ok and not still_blocked:
        # A successful live inventory read IS the "fresh independent check"
        # the verification actions promise to wait for: clear any pending
        # CAPTCHA/verification rows for this campground so the owner is not
        # re-asked for a wall that no longer exists. A run that succeeded but
        # still reports a wall in its notes is NOT proof — clearing there
        # would recreate the action on the next scan, looping the owner.
        from backend.app.models.schemas import HumanAction

        pending_actions = session.exec(
            select(HumanAction)
            .where(HumanAction.provider == cg.provider)
            .where(HumanAction.campground_external_id == cg.external_id)
            .where(
                col(HumanAction.action_type).in_(
                    ("human_verification", "solve_captcha")
                )
            )
            .where(
                col(HumanAction.status).in_(
                    ("pending", "awaiting_verification")
                )
            )
        ).all()
        if pending_actions:
            now_naive = datetime.utcnow()
            for action in pending_actions:
                action.status = "verified"
                action.verified_at = now_naive
                action.completed_at = action.completed_at or now_naive
                action.verification_error = None
                action.detail = (
                    "Cleared automatically: a fresh live inventory read "
                    "succeeded for this park."
                )
                action.updated_at = now_naive
                session.add(action)
            session.commit()

    update_connection_health(session, cg, result, prefs)
    session.refresh(cg)

    result_blob = f"{result.error or ''} {result.notes or ''}".lower()
    if any(
        marker in result_blob
        for marker in (
            "captcha_unsolved",
            "captcha_solver_not_configured",
            "human verification detected",
            "still on waf",
            "waf reappeared",
        )
    ):
        action_url = (
            (cg.attributes or {}).get("itinio_url")
            or cg.booking_url
            or ""
        )
        ensure_human_action(
            session,
            provider=cg.provider,
            campground_external_id=cg.external_id,
            campground_name=cg.campground_name,
            action_type="human_verification",
            title="Human verification required",
            detail=(result.error or result.notes or "Complete the official human check.")[:2000],
            action_url=action_url,
        )
    apply_scan_verification(session, cg, result)

    if result.site_nights:
        persist_observations(session, result.site_nights, result.scanned_at)
        record_explicit_release_candidates(
            session,
            cg,
            result.site_nights,
            result.scanned_at,
            timezone=settings.timezone,
        )
    if result.site_nights or result.snapshot_completeness == "complete":
        openings = build_openings_from_nights(
            session,
            cg,
            result.site_nights,
            prefs,
            result.scanned_at,
            snapshot_completeness=result.snapshot_completeness,
            scoped_nights=result.scoped_nights or requested_nights,
        )
        openings = [o for o in openings if getattr(o, "live_verified", True)]
        mark_matching_candidates_released(session, openings, result.scanned_at)
        openings_found = len(openings)
        if openings:
            activity_log.append(
                f"  → {len(openings)} usable stay(s) matched criteria",
                park=cg.campground_name,
                provider=cg.provider,
            )
        # Best first for limited push budget
        fresh_fingerprints = _fresh_episode_fingerprints(
            session,
            cg,
            result.scanned_at or cg.last_scan_at or datetime.utcnow(),
        )
        candidates = [
            op
            for op in openings
            if not op.alerted
            and not op.dismissed
            and op.is_available
            and op.nights >= 1
            and op.live_verified
            and alert_new
            # Never drain an old first-scan backlog into later Telegram cycles.
            # A closed-and-returned site opens a new episode and is eligible
            # again, while a continuously open suppressed alternative remains
            # visible in Browse without becoming notification spam.
            and op.fingerprint in fresh_fingerprints
            # Sunday-only singles are plentiful and rarely what the owner
            # wants; they stay visible in Browse but never buzz the phone.
            and not (op.nights == 1 and op.start_date.weekday() == 6)
        ]
        if settings.alert_only_owner_picks:
            # Push only the sites the owner actually wants (their hand-ranked
            # pick list per campground). Everything else still appears in
            # Browse and the dashboard — it just doesn't buzz the phone.
            from backend.app.core.site_preferences import site_preference

            ranked_candidates = [
                op
                for op in candidates
                if site_preference(
                    op.provider,
                    op.campground_external_id,
                    op.campsite_name or "",
                    op.campsite_id or "",
                )["rank"]
                is not None
            ]
            if ranked_candidates:
                candidates = ranked_candidates
            elif settings.alert_only_owner_picks_strict:
                candidates = []
        candidates.sort(key=lambda o: float(o.rank_score or 0), reverse=True)
        park_pushed = 0
        skipped_push = 0
        for op in candidates:
            # Persist the exact official date/site link before any channel
            # formats the alert.  The raw provider row may only contain a
            # generic park page.
            enriched = opening_to_out(session, op)
            booking_url = str(enriched.get("booking_url") or "")
            if booking_url and booking_url != op.booking_url:
                op.booking_url = booking_url
                session.add(op)
            can_push = (
                push_budget.get("remaining", 0) > 0 and park_pushed < max_park
            )
            if can_push:
                deliver_alert(session, op, prefs.owner_email)
                push_budget["remaining"] = max(0, push_budget.get("remaining", 0) - 1)
                park_pushed += 1
                alerts_sent += 1
                activity_log.append(
                    f"  🔔 alert {op.campsite_name} {op.start_date}→{op.end_date} ({op.nights}n) "
                    f"rank={op.rank_score:.0f}",
                    park=cg.campground_name,
                    level="alert",
                )
                # An opening becomes alerted only after delivery has either
                # succeeded or produced a durable retry intent.
                op.alerted = True
                op.alerted_at = datetime.utcnow()
                session.add(op)
                session.commit()
            else:
                skipped_push += 1
        if skipped_push:
            activity_log.append(
                f"  → {skipped_push} additional new match(es) remain visible in Browse; "
                f"not queued for repeated Telegram delivery "
                f"(push budget {max_park}/park, {max_scan}/scan)",
                park=cg.campground_name,
                level="info",
            )

    if result.error and not result.ok:
        err = f"{cg.campground_name}: {result.error}"
    return openings_found, alerts_sent, err


async def run_scan(
    session: Session,
    *,
    only_provider: Optional[str] = None,
    only_campground_id: Optional[int] = None,
    force: bool = False,
    scoped_nights: Optional[list[date]] = None,
) -> ScanRun:
    settings = get_settings()
    ensure_seeded(session)
    reconcile_stale_scan_runs(session)
    prefs = session.get(Preferences, 1)
    assert prefs is not None

    run = ScanRun(started_at=datetime.utcnow(), status="running")
    session.add(run)
    session.commit()
    session.refresh(run)
    activity_log.append("scan started", level="info")
    activity_log.set_scan_progress(
        in_progress=True, park=None, index=0, total=0, mode="parallel_by_provider"
    )

    stmt = select(Campground).where(Campground.enabled == True)  # noqa: E712
    if only_provider:
        stmt = stmt.where(Campground.provider == only_provider)
    if only_campground_id:
        stmt = stmt.where(Campground.id == only_campground_id)
    selected = list(session.exec(stmt).all())
    blocked = [cg for cg in selected if not may_poll(cg)]
    backoff_skipped = [
        cg for cg in selected if may_poll(cg) and not force and not should_scan_now(cg)
    ]
    campgrounds = [
        cg
        for cg in selected
        if may_poll(cg) and (force or should_scan_now(cg))
    ]
    total = len(campgrounds)

    if blocked:
        by_reason: dict[str, int] = defaultdict(int)
        for cg in blocked:
            by_reason[disabled_reason(cg.provider)] += 1
        activity_log.append(
            "live scan skipped for "
            + ", ".join(f"{count} park(s): {reason}" for reason, count in by_reason.items()),
            level="info",
        )
    if backoff_skipped:
        activity_log.append(
            f"backoff active for {len(backoff_skipped)} park(s); healthy providers continue",
            level="info",
        )
    if not campgrounds:
        run.finished_at = datetime.utcnow()
        run.status = "skipped"
        permitted_count = len(selected) - len(blocked)
        reason = (
            disabled_reason(only_provider) if permitted_count == 0 else "all permitted providers are in backoff"
        )
        run.notes = (
            f"selected={len(selected)} permitted={permitted_count} due=0; {reason}"
        )
        session.add(run)
        session.commit()
        activity_log.append("scan skipped — no permitted provider is due", level="info")
        activity_log.set_scan_progress(
            in_progress=False, park=None, index=0, total=0, status=run.status
        )
        return run

    if scoped_nights is not None:
        night_dates = sorted(set(scoped_nights))
        windows = []
    else:
        windows = generate_weekend_windows(
            weekend_count=settings.weekend_count,
            horizon_days=settings.horizon_days,
            tz_name=settings.timezone,
            monitor_1_night=getattr(prefs, "monitor_1_night", True),
            monitor_2_night=getattr(prefs, "monitor_2_night", True),
            monitor_3_night=getattr(prefs, "monitor_3_night", True),
            monitor_anytime_booking=getattr(prefs, "monitor_anytime_booking", True),
        )
        night_dates = sorted({d for w in windows for d in w.night_dates()})
    timeout_s = float(settings.campground_scan_timeout_seconds)

    by_provider: dict[str, list[Campground]] = defaultdict(list)
    for cg in campgrounds:
        by_provider[cg.provider].append(_cg_snapshot(cg))

    activity_log.set_scan_progress(
        in_progress=True,
        park=None,
        index=0,
        total=total,
        mode="parallel_by_provider",
        active_parks=[],
    )
    activity_log.append(
        f"probing {total} campgrounds across {len(by_provider)} providers in parallel · "
        f"{len(night_dates)} inventory nights · timeout/park={int(timeout_s)}s · "
        f"facility_concurrency={settings.facility_concurrency} · "
        f"1n/2n/3n={getattr(prefs,'monitor_1_night',True)}/"
        f"{getattr(prefs,'monitor_2_night',True)}/{getattr(prefs,'monitor_3_night',True)}",
        level="info",
    )

    done_counter = {"n": 0}
    counter_lock = asyncio.Lock()
    # Network phase: providers concurrent; DB untouched
    group_results = await asyncio.gather(
        *[
            _scan_provider_group(
                pkey,
                cgs,
                night_dates,
                timeout_s=timeout_s,
                done_counter=done_counter,
                total=total,
                counter_lock=counter_lock,
            )
            for pkey, cgs in by_provider.items()
        ]
    )

    # DB phase: sequential writes (SQLite-safe)
    errors: list[str] = []
    openings_found = 0
    alerts_sent = 0
    scanned = 0
    alert_new = getattr(prefs, "alert_on_new_opening", True)
    push_budget = {"remaining": int(settings.max_push_alerts_per_scan)}
    activity_log.append(
        f"persisting results + ranking openings… "
        f"(push budget {push_budget['remaining']} Telegram/macos)"
    )

    for batch in group_results:
        for cg_id, cg_name, _pkey, result in batch:
            scanned += 1
            cg = session.get(Campground, cg_id)
            if not cg:
                errors.append(f"{cg_name}: missing campground row")
                continue
            try:
                o_n, a_n, err = _apply_scan_result(
                    session,
                    cg,
                    result,
                    prefs,
                    alert_new=alert_new,
                    push_budget=push_budget,
                    requested_nights=night_dates,
                )
                openings_found += o_n
                alerts_sent += a_n
                if err:
                    errors.append(err)
            except Exception as exc:  # noqa: BLE001
                logger.exception("persist failed %s", cg_name)
                try:
                    session.rollback()
                except Exception:  # noqa: BLE001
                    pass
                errors.append(f"{cg_name}: persist {exc}")
                activity_log.append(
                    f"  → persist exception {cg_name}: {exc}",
                    park=cg_name,
                    level="error",
                )

    run.finished_at = datetime.utcnow()
    run.status = "ok" if not errors else ("partial" if scanned else "error")
    run.campgrounds_scanned = scanned
    run.openings_found = openings_found
    run.alerts_sent = alerts_sent
    run.errors = errors
    run.notes = (
        f"nights={len(night_dates)} windows={len(windows)} "
        f"parallel_providers={len(by_provider)} timeout_s={int(timeout_s)}"
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    activity_log.append(
        f"scan finished status={run.status} openings={openings_found} alerts={alerts_sent} "
        f"errors={len(errors)}",
        level="info" if run.status == "ok" else "warn",
    )
    if errors:
        activity_log.append(
            f"⚠ {len(errors)} park(s) need attention — see Action Needed banner",
            level="warn",
        )
    activity_log.set_scan_progress(
        in_progress=False, park=None, index=total, total=total, status=run.status
    )
    return run


def _opening_excluded_by_prefs(op: Opening, prefs: Preferences) -> bool:
    blob = " ".join(
        [
            op.campsite_name or "",
            op.campsite_id or "",
            str((op.site_attributes or {}).get("unit_type") or ""),
            str((op.site_attributes or {}).get("facility_name") or ""),
            str((op.site_attributes or {}).get("name") or ""),
            str((op.site_attributes or {}).get("access") or ""),
        ]
    ).lower()
    if prefs.exclude_bike_only and any(
        x in blob for x in ("bike only", "bike-only", "bicycle", "bike in", "bike-in")
    ):
        return True
    if prefs.exclude_group and "group" in blob:
        return True
    if prefs.exclude_horse and ("horse" in blob or "equestrian" in blob):
        return True
    if prefs.exclude_cabin and "cabin" in blob:
        return True
    if prefs.exclude_yurt and "yurt" in blob:
        return True
    if prefs.exclude_rv_only and looks_rv_only(blob):
        return True
    return False


def matching_openings(
    session: Session,
    *,
    sort: str = "rank",
    limit: Optional[int] = None,
) -> list[Opening]:
    """Return current preference-matching openings in a stable order.

    ``limit=None`` intentionally reads every current match. This is used by
    the park-grouped Browse response, which applies its own per-park bounds so
    a high-volume provider cannot consume a global cap.
    """
    from backend.app.services.search_window import stay_length_allowed
    from backend.app.services.detection import prefs_to_dict

    prefs = session.get(Preferences, 1)
    if sort == "soonest":
        order = (col(Opening.start_date).asc(), col(Opening.rank_score).desc())
    else:
        order = (col(Opening.rank_score).desc(), col(Opening.start_date).asc())
    stmt = (
        select(Opening)
        .where(Opening.is_available == True)  # noqa: E712
        .where(Opening.dismissed == False)  # noqa: E712
        .order_by(*order)
    )
    if limit is not None:
        # Preserve the existing recommendation-query oversampling so
        # preference filtering can still fill most requested slots.
        stmt = stmt.limit(limit * 5)
    rows = list(session.exec(stmt).all())
    if prefs:
        pd = prefs_to_dict(prefs)
        rows = [
            r
            for r in rows
            if not _opening_excluded_by_prefs(r, prefs)
            and stay_length_allowed(r.nights, pd)
        ]
    return rows if limit is None else rows[:limit]


def top_openings(
    session: Session,
    limit: int = 50,
    *,
    sort: str = "rank",
) -> list[Opening]:
    """Return a globally ranked subset for recommendation surfaces."""
    return matching_openings(session, sort=sort, limit=limit)


def opening_to_out(
    session: Session,
    op: Opening,
    *,
    campground: Optional[Campground] = None,
    preferences: Optional[Preferences] = None,
) -> dict:
    """Enrich opening with distance from Mountain View + criteria fields."""
    from backend.app.services.presentation import (
        booking_link,
        days_in_stay,
        fire_ring_value,
        format_day_short,
        site_tags,
        stay_label,
    )

    cg = campground
    if not cg:
        cg = session.exec(
            select(Campground)
            .where(Campground.provider == op.provider)
            .where(Campground.external_id == op.campground_external_id)
        ).first()
        if not cg:
            cg = session.exec(
                select(Campground)
                .where(Campground.provider == op.provider)
                .where(Campground.campground_name == op.campground_name)
            ).first()
    attrs = op.site_attributes or {}
    fr = fire_ring_value(attrs)
    prefs = preferences or session.get(Preferences, 1)
    book = booking_link(
        provider=op.provider,
        booking_url=op.booking_url,
        campground_external_id=op.campground_external_id,
        campsite_id=op.campsite_id,
        campsite_name=op.campsite_name,
        start=op.start_date,
        end=op.end_date,
        attributes=attrs,
        campground_attributes=(cg.attributes if cg else None) or {},
    )
    day_list = days_in_stay(op.start_date, op.nights)
    return {
        "id": op.id,
        "fingerprint": op.fingerprint,
        "provider": op.provider,
        "campground_external_id": op.campground_external_id,
        "park_name": op.park_name,
        "campground_name": op.campground_name,
        "catalog_campground_name": cg.campground_name if cg else op.campground_name,
        "facility_name": (
            attrs.get("facility_name")
            or attrs.get("campground_name")
            or op.campground_name
        ),
        "campsite_id": op.campsite_id,
        "campsite_name": op.campsite_name,
        "start_date": op.start_date,
        "end_date": op.end_date,
        "nights": op.nights,
        "price_total": op.price_total,
        "site_attributes": attrs,
        "booking_url": book["url"],
        "booking_note": book["note"],
        "link_quality": book.get("quality"),
        "rank_score": op.rank_score,
        "rank_reason": op.rank_reason,
        "event_type": op.event_type,
        "first_seen_at": op.first_seen_at,
        "last_seen_at": op.last_seen_at,
        "is_available": op.is_available,
        "dismissed": op.dismissed,
        "alerted": op.alerted,
        "alerted_at": op.alerted_at,
        "drive_minutes_from_94041": cg.drive_minutes_from_94041 if cg else None,
        "origin_label": getattr(prefs, "origin_label", None) or "Mountain View, CA",
        "has_fire_ring": fr,
        "access": attrs.get("access"),
        "live_verified": getattr(op, "live_verified", True),
        "stay_label": stay_label(op.start_date, op.end_date, op.nights),
        "day_labels": [format_day_short(d) for d in day_list],
        "tags": site_tags(attrs, op.campsite_name or ""),
    }
