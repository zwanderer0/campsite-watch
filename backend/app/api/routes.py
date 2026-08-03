"""FastAPI routes."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from pydantic import BaseModel
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlmodel import Session, col, select

from backend.app.core.config import get_settings
from backend.app.db.session import get_session
from backend.app.models.schemas import (
    AvailabilityStatus,
    Alert,
    AlertOut,
    AvailabilityEpisode,
    Campground,
    CampgroundUpdate,
    ConnectionEvent,
    ConnectionStatusOut,
    CoverageMode,
    HealthOut,
    HumanAction,
    HumanActionComplete,
    HumanActionStart,
    Opening,
    OpeningDismissRequest,
    OpeningOut,
    Preferences,
    PreferencesUpdate,
    ProviderStatusOut,
    ScanRun,
)
from backend.app.providers.base import ScanResult, SnapshotCompleteness
from backend.app.services.browser_session import fetch_with_captcha
from backend.app.services.alerting import send_test_alert
from backend.app.services.action_tokens import (
    ActionTokenError,
    issue_action_token,
    verify_action_token,
)
from backend.app.services.human_actions import (
    dashboard_action_url,
    is_private_inventory_check_action,
    private_inventory_check_url,
)
from backend.app.services.monitor import (
    ensure_seeded,
    matching_openings,
    opening_to_out,
    top_openings,
)
from backend.app.core.site_preferences import (
    campground_pick_summary,
    site_preference,
)
from backend.app.services.native_recreation_browser import (
    NATIVE_BROWSER_MANAGERS,
    OFFICIAL_URL as RECREATION_GOV_OFFICIAL_URL,
    RESERVE_CALIFORNIA_SPEC,
    SAN_MATEO_SPEC,
    NativeRecreationBrowserError,
    native_recreation_browser,
    native_reserve_california_browser,
    native_san_mateo_browser,
)
from backend.app.services.polling_policy import disabled_reason, may_poll
from backend.app.services.ranking import fingerprint
from backend.app.services.scan_coordinator import run_coordinated_scan
from backend.app.services.search_window import generate_weekend_windows
from backend.app.services.verification_browser import (
    VerificationBrowserError,
    verification_browser,
)

router = APIRouter()
logger = logging.getLogger(__name__)


def _solve_url_for(r: Campground) -> str:
    """Best URL for human CAPTCHA / recovery (clickable in UI + Telegram)."""
    attrs = r.attributes or {}
    if r.provider == "san_mateo":
        return (
            attrs.get("itinio_url")
            or r.booking_url
            or "https://secure.itinio.com/sanmateo/memorial-park"
        )
    if r.provider == "reserve_california":
        return r.booking_url or "https://www.reservecalifornia.com/"
    if r.provider == "recreation_gov":
        return r.booking_url or f"https://www.recreation.gov/camping/campgrounds/{r.external_id}"
    if r.provider == "santa_clara":
        return r.booking_url or "https://gooutsideandplay.org/"
    if r.provider == "reserve_america":
        return r.booking_url or "https://www.reserveamerica.com/"
    return r.booking_url or ""


def _official_alert_setup_url(r: Campground) -> str:
    """Best owner-facing page for configuring a provider notification."""
    if r.provider == "reserve_america":
        from backend.app.services.reserveamerica_links import (
            reserveamerica_overview_url,
        )

        return reserveamerica_overview_url(r)
    return _solve_url_for(r)


def _effective_connection_state(r: Campground) -> str:
    """Do not present a clean page probe as live inventory health."""
    raw = getattr(r, "connection_state", None) or "unknown"
    if may_poll(r):
        return raw
    # Stored health may come from an older configuration or a page-only probe.
    # Once a park leaves the active polling schedule, UP/DOWN no longer
    # describes a connection the watcher is maintaining.
    return "manual"


def _effective_last_scan_status(r: Campground) -> str:
    """Separate an old scan receipt from current schedule coverage."""
    if may_poll(r):
        return r.last_scan_status
    return "not_scheduled"


def _monitoring_summary(r: Campground) -> dict[str, Any]:
    """Translate provider mechanics into the decision the owner needs."""
    if not r.enabled:
        return {
            "state": "disabled",
            "label": "Monitoring disabled",
            "detail": "This park is not included in checks or alerts.",
            "can_alert_telegram": False,
        }

    if may_poll(r):
        return {
            "state": "live_polling",
            "label": "Live inventory checks",
            "detail": (
                "This park is on the active polling schedule and matching openings "
                "can trigger Telegram."
            ),
            "can_alert_telegram": True,
        }

    if r.coverage_mode == CoverageMode.OFFICIAL_ALERTS.value:
        if r.official_alert_configured:
            return {
                "state": "official_alert_verified",
                "label": "Official alert verified",
                "detail": (
                    f"The watcher found {r.official_alert_match_count} matching "
                    "notification"
                    f"{'' if r.official_alert_match_count == 1 else 's'} in your "
                    "ReserveAmerica account."
                ),
                "can_alert_telegram": False,
            }
        if r.official_alert_last_checked_at:
            return {
                "state": "setup_required",
                "label": "No active official alert found",
                "detail": (
                    "The last browser verification did not find a matching "
                    "ReserveAmerica notification for this park."
                ),
                "can_alert_telegram": False,
            }
        return {
            "state": "setup_required",
            "label": "Set up provider alert",
            "detail": (
                "Open ReserveAmerica, configure its availability alert for this park "
                "and your dates, then run the browser verification."
            ),
            "can_alert_telegram": False,
        }

    if (
        r.provider in {"san_mateo", "santa_clara"}
        or r.coverage_mode == CoverageMode.MANUAL_CAPTCHA.value
    ):
        action = _action_needed(r)
        if action == "solve_captcha":
            return {
                "state": "human_action_required",
                "label": "Human verification needed",
                "detail": (
                    "Complete the provider's verification yourself. This portal does "
                    "not currently expose a complete automatic inventory result."
                ),
                "can_alert_telegram": False,
            }
        return {
            "state": "human_assisted",
            "label": "Human-assisted only",
            "detail": (
                "The official page can be opened in the private browser, but this "
                "park is not on the automatic inventory schedule."
            ),
            "can_alert_telegram": False,
        }

    return {
        "state": "not_scheduled",
        "label": "Not on live schedule",
        "detail": (
            "Automatic inventory checks and Telegram alerts are off for this park: "
            f"{disabled_reason(r.provider)}. Signing in alone does not enable monitoring; "
            "a permitted inventory source and watcher allowlist change are required."
        ),
        "can_alert_telegram": False,
    }


def _private_action_payload(action: HumanAction) -> dict[str, Any]:
    token = issue_action_token(action.id)
    return {
        **action.model_dump(),
        "action_token": token,
        "dashboard_action_url": dashboard_action_url(action.id, token),
        "browser_url": f"/api/human-actions/{action.id}/browser",
    }


def _authorized_human_action(
    session: Session,
    action_id: str,
    token: str,
) -> HumanAction:
    try:
        verify_action_token(token, expected_action_id=action_id)
    except ActionTokenError as exc:
        raise HTTPException(
            401,
            "Invalid or expired human-action token",
            headers={"WWW-Authenticate": "ActionToken"},
        ) from exc
    action = session.get(HumanAction, action_id)
    if not action:
        raise HTTPException(404, "human action not found")
    return action


def _provided_action_token(
    query_token: Optional[str],
    header_token: Optional[str],
) -> str:
    """Prefer the non-logged header while keeping query compatibility."""
    for candidate in (header_token, query_token):
        if isinstance(candidate, str) and candidate:
            return candidate
    return ""


def _narrow_verification_nights() -> list[date]:
    settings = get_settings()
    windows = generate_weekend_windows(
        weekend_count=1,
        horizon_days=8,
        tz_name=settings.timezone,
        monitor_1_night=True,
        monitor_2_night=False,
        monitor_3_night=False,
        monitor_anytime_booking=True,
    )
    nights = sorted({night for window in windows for night in window.night_dates()})
    return nights[:1]


async def _run_provider_auth_action_validation(
    session: Session,
    action: HumanAction,
) -> dict[str, Any]:
    """Verify a saved sign-in session and resolve only on positive evidence."""
    from backend.app.services.human_actions import apply_auth_verification
    from backend.app.services.provider_auth import ensure_provider_login

    # The owner-controlled browser has already submitted the form and saved its
    # storage state. Re-submitting credentials here can immediately create a new
    # challenge and overwrite the solved session, so this pass is read-only.
    result = await ensure_provider_login(action.provider, validate_only=True)
    apply_auth_verification(session, action.provider, result)
    return {
        "attempted": True,
        "status": "ok" if result.get("ok") else "sign_in_required",
        "detail": (
            "Fresh account check confirmed the saved signed-in session."
            if result.get("ok")
            else "The fresh account check is still signed out or awaiting human verification."
        ),
    }


async def _run_independent_human_action_validation(
    session: Session,
    campground: Optional[Campground],
) -> dict[str, Any]:
    """Run one fresh monitor-session check after the owner's browser step.

    Normal inventory sources remain behind ``may_poll``. County sources are
    deliberately human-only for recurring work, but the owner-triggered
    finish action may perform one page probe with the session they just saved.
    That proves only completion of the private page handoff; it never creates
    availability or enables automatic monitoring.
    """
    if not campground or campground.id is None:
        return {
            "attempted": False,
            "status": "unavailable",
            "detail": "No configured campground is attached to this action.",
        }
    if not may_poll(campground):
        if campground.provider in {"san_mateo", "santa_clara"}:
            return await _run_human_only_session_probe(session, campground)
        return {
            "attempted": False,
            "status": "not_permitted",
            "detail": disabled_reason(campground.provider),
        }
    nights = _narrow_verification_nights()
    if not nights:
        return {
            "attempted": False,
            "status": "unavailable",
            "detail": "No narrow verification date could be generated.",
        }
    run = await run_coordinated_scan(
        session,
        only_provider=campground.provider,
        only_campground_id=campground.id,
        force=True,
        scoped_nights=nights,
    )
    if run is None:
        return {
            "attempted": False,
            "status": "busy",
            "detail": "Another permitted monitor check is already running.",
        }
    return {
        "attempted": True,
        "status": run.status,
        "scan_run_id": run.id,
        "scoped_nights": [night.isoformat() for night in nights],
        "detail": (
            "Independent monitor validation completed."
            if run.status == "ok"
            else "Independent monitor validation did not confirm recovery."
        ),
    }


async def _run_human_only_session_probe(
    session: Session,
    campground: Campground,
) -> dict[str, Any]:
    """Reload a human-only county page once with saved cookies.

    This closes an owner-initiated private-check action after the monitor proves
    that the saved browser session can still load the official page. It never
    enumerates inventory, changes the provider's recurring polling permission,
    or solves a human challenge.
    """
    url = _solve_url_for(campground)
    try:
        from backend.app.services.verification_browser import validate_action_url

        validate_action_url(campground.provider, url)
    except VerificationBrowserError as exc:
        return {
            "attempted": False,
            "status": "invalid_url",
            "detail": str(exc),
        }

    session_name = {
        "san_mateo": "san_mateo_shared",
        "santa_clara": "auth_santa_clara",
    }.get(campground.provider)
    if not session_name:
        return {
            "attempted": False,
            "status": "not_permitted",
            "detail": disabled_reason(campground.provider),
        }

    probe = await fetch_with_captcha(
        url,
        session_name=session_name,
        wait_ms=750,
    )
    status = int(probe.status or 0)
    ok = bool(probe.ok and 200 <= status < 400)
    notes = "; ".join(
        [
            (
                "owner-triggered independent saved-session probe; "
                "official page loaded with owner-saved session"
                if ok
                else "owner-triggered independent saved-session probe"
            ),
            *(probe.notes or []),
        ]
    )
    result = ScanResult(
        campground_external_id=campground.external_id,
        provider=campground.provider,
        ok=ok,
        error=None if ok else (probe.error or f"verification HTTP {status}"),
        # This is a one-time page/session probe, not an inventory result.
        # Keep county parks in truthful human-assisted coverage even when the
        # owner successfully completes the private page check.
        coverage_mode=CoverageMode.MANUAL_CAPTCHA.value,
        notes=notes,
        scanned_at=datetime.utcnow(),
        snapshot_completeness=SnapshotCompleteness.PROBE.value,
        scoped_nights=[],
    )
    prefs = session.get(Preferences, 1)
    if not prefs:
        return {
            "attempted": False,
            "status": "unavailable",
            "detail": "Watcher preferences are not initialized.",
        }

    # Reuse the monitor's normal truth/health path. A probe contains no
    # SiteNight rows, so it cannot open or close any availability episode.
    from backend.app.services.monitor import _apply_scan_result

    _apply_scan_result(
        session,
        campground,
        result,
        prefs,
        alert_new=False,
        push_budget={"remaining": 0},
        requested_nights=[],
    )
    session.refresh(campground)
    return {
        "attempted": True,
        "status": "ok" if ok else "blocked",
        "detail": (
            "A fresh monitor browser loaded the official page with the saved session. "
            "This private check is complete; automatic inventory monitoring remains off."
            if ok
            else "The fresh monitor browser is still blocked; Action Needed remains."
        ),
    }


def _live_captcha_block(r: Campground) -> bool:
    """True only when the *latest scan* still hit a real WAF/CAPTCHA wall.

    San Mateo notes used to always say 'CAPTCHA possible', which made the UI
    show Action Needed even when the booking page loads fine in Chrome and in
    our Playwright session. Only hard failure markers count.
    """
    attrs = r.attributes or {}
    status = (r.last_scan_status or "").lower()
    if status == "ok":
        return False

    err = (r.last_error or "").lower()
    notes = str(attrs.get("last_scan_notes") or "").lower()

    if any(
        x in notes
        for x in (
            "past aws waf with saved session",
            "past aws waf wall",
            "no captcha wall",
            "connection healthy for monitoring",
            "owner_confirmed_no_wall",
            "live inventory obtained past",
        )
    ) and "still on waf" not in notes and "waf reappeared" not in notes:
        if "captcha_unsolved" not in err:
            return False

    hard_err = any(
        x in err
        for x in (
            "captcha_unsolved",
            "captcha_solver_not_configured",
            "aws_waf",
            "solver_failed",
            "aws_waf_props_missing",
        )
    )
    hard_notes = any(
        x in notes
        for x in (
            "human verification detected",
            "still on waf page",
            "waf reappeared",
            "aws waf captcha / human verification detected",
            "form path: still aws waf",
        )
    )
    if not (hard_err or hard_notes):
        return False

    state = (getattr(r, "connection_state", None) or "").lower()
    return status in {"error", "partial"} or state == "manual"


def _action_needed(r: Campground) -> str | None:
    state = getattr(r, "connection_state", None) or "unknown"
    attrs = r.attributes or {}
    if _live_captcha_block(r):
        return "solve_captcha"
    if not may_poll(r):
        # Do not turn an obsolete failure from a now-unscheduled adapter into a
        # current owner action. Official-alert setup and human verification are
        # represented by their dedicated monitoring states instead.
        return None
    if state == "down":
        return "connection_broken"
    if state == "degraded":
        return "degraded"
    err = (r.last_error or "").lower()
    if attrs.get("needs_attention") or (r.last_scan_status or "") == "error":
        if any(
            x in err
            for x in (
                "captcha_unsolved",
                "captcha_solver_not_configured",
                "aws_waf",
                "solver_failed",
            )
        ):
            return "solve_captcha"
        if "timeout" in err or "scan_timeout" in err:
            return "connection_broken"
        return None
    if "timeout" in err or "scan_timeout" in err:
        return "connection_broken"
    return None


def _cg_status(r: Campground) -> ProviderStatusOut:
    solve = _solve_url_for(r)
    action = _action_needed(r)
    monitoring = _monitoring_summary(r)
    return ProviderStatusOut(
        id=r.id,
        external_id=r.external_id,
        provider=r.provider,
        campground_name=r.campground_name,
        park_name=r.park_name,
        enabled=r.enabled,
        coverage_mode=r.coverage_mode,
        coverage_notes=r.coverage_notes,
        official_alert_supported=r.official_alert_supported,
        official_alert_configured=r.official_alert_configured,
        official_alert_verified_at=r.official_alert_verified_at,
        official_alert_last_checked_at=r.official_alert_last_checked_at,
        official_alert_match_count=r.official_alert_match_count,
        last_scan_at=r.last_scan_at,
        last_scan_status=_effective_last_scan_status(r),
        last_error=r.last_error,
        drive_minutes_from_94041=r.drive_minutes_from_94041,
        booking_url=r.booking_url,
        connection_state=_effective_connection_state(r),
        consecutive_failures=getattr(r, "consecutive_failures", 0) or 0,
        last_success_at=getattr(r, "last_success_at", None),
        last_recovery_at=getattr(r, "last_recovery_at", None),
        next_retry_at=getattr(r, "next_retry_at", None),
        solve_url=solve,
        recovery_url=solve,
        action_needed=action,
        monitoring_state=monitoring["state"],
        monitoring_label=monitoring["label"],
        monitoring_detail=monitoring["detail"],
        alert_setup_url=(
            _official_alert_setup_url(r)
            if r.official_alert_supported
            else None
        ),
        can_alert_telegram=monitoring["can_alert_telegram"],
    )


@router.get("/health", response_model=HealthOut)
def health(session: Session = Depends(get_session)) -> HealthOut:
    settings = get_settings()
    ensure_seeded(session)
    try:
        openings = session.exec(
            select(Opening)
            .where(Opening.is_available == True)  # noqa: E712
            .where(Opening.live_verified == True)  # noqa: E712
        ).all()
        last_inventory = session.exec(
            select(Opening)
            .where(Opening.is_available == True)  # noqa: E712
            .where(Opening.live_verified == True)  # noqa: E712
            .order_by(col(Opening.last_seen_at).desc())
        ).first()
        alerts = session.exec(select(Alert)).all()
        last = session.exec(select(ScanRun).order_by(col(ScanRun.started_at).desc())).first()
        cgs = session.exec(
            select(Campground).where(Campground.enabled == True)  # noqa: E712
        ).all()
        db_ok = True
    except Exception:  # noqa: BLE001
        openings, alerts, last, last_inventory, cgs, db_ok = [], [], None, None, [], False

    conns = [
        ConnectionStatusOut(
            provider=c.provider,
            campground_name=c.campground_name,
            connection_state=_effective_connection_state(c),
            last_scan_status=_effective_last_scan_status(c),
            last_scan_at=c.last_scan_at,
            last_success_at=getattr(c, "last_success_at", None),
            last_failure_at=getattr(c, "last_failure_at", None),
            last_recovery_at=getattr(c, "last_recovery_at", None),
            consecutive_failures=getattr(c, "consecutive_failures", 0) or 0,
            consecutive_successes=getattr(c, "consecutive_successes", 0) or 0,
            next_retry_at=getattr(c, "next_retry_at", None),
            last_error=c.last_error,
            coverage_mode=c.coverage_mode,
        )
        for c in cgs
    ]
    up = sum(1 for c in conns if c.connection_state == "up")
    down = sum(1 for c in conns if c.connection_state == "down")
    deg = sum(1 for c in conns if c.connection_state == "degraded")
    man = sum(1 for c in conns if c.connection_state == "manual")
    overall = "ok"
    if not db_ok or down:
        overall = "degraded" if up or man else "down"
    elif deg:
        overall = "degraded"

    try:
        from backend.app.services.maintenance import disk_status

        storage = disk_status()
    except Exception:  # noqa: BLE001
        storage = {}
    if not storage.get("storage_ok", True) and overall == "ok":
        overall = "degraded"

    return HealthOut(
        disk_free_gb=storage.get("disk_free_gb"),
        db_size_mb=storage.get("db_size_mb"),
        storage_ok=storage.get("storage_ok", True),
        status=overall,
        app=settings.app_name,
        timezone=settings.timezone,
        origin=f"{settings.origin_zip} ({settings.origin_city})",
        owner_email=settings.owner_email,
        db_ok=db_ok,
        last_scan_at=last.finished_at if last else None,
        inventory_last_verified_at=last_inventory.last_seen_at if last_inventory else None,
        openings_available=len(openings),
        alerts_total=len(alerts),
        connections_up=up,
        connections_down=down,
        connections_degraded=deg,
        connections_manual=man,
        live_data_only=True,
        connections=conns,
    )


@router.get("/command-center")
def command_center(session: Session = Depends(get_session)) -> dict:
    """Decision-first snapshot with episode-backed openings and freshness flags."""
    from backend.app.services.command_center import command_center_snapshot

    ensure_seeded(session)
    return command_center_snapshot(session)


@router.get("/connections")
def connections(session: Session = Depends(get_session)) -> dict:
    ensure_seeded(session)
    cgs = session.exec(
        select(Campground).where(Campground.enabled == True)  # noqa: E712
    ).all()
    statuses = [_cg_status(c) for c in cgs]
    events = session.exec(
        select(ConnectionEvent).order_by(col(ConnectionEvent.created_at).desc()).limit(50)
    ).all()
    action_needed = [
        {
            "campground_name": s.campground_name,
            "park_name": s.park_name,
            "provider": s.provider,
            "action_needed": s.action_needed,
            "connection_state": s.connection_state,
            "last_error": s.last_error,
            "solve_url": s.solve_url,
            "recovery_url": s.recovery_url or s.booking_url,
            "booking_url": s.booking_url,
            "label": {
                "solve_captcha": "Solve CAPTCHA / human check",
                "connection_broken": "Connection broken / timeout — open site / retry",
                "degraded": "Degraded — open site to verify",
                "manual_check": "Scan failed or incomplete — open site & verify inventory",
            }.get(s.action_needed or "", s.action_needed),
        }
        for s in statuses
        if s.action_needed
        and s.action_needed in {"solve_captcha", "connection_broken", "degraded", "manual_check"}
    ]
    return {
        "campgrounds": [s.model_dump() for s in statuses],
        "action_needed": action_needed,
        "recent_events": [
            {
                "provider": e.provider,
                "campground_name": e.campground_name,
                "from_state": e.from_state,
                "to_state": e.to_state,
                "reason": e.reason,
                "alerted": e.alerted,
                "created_at": e.created_at,
            }
            for e in events
        ],
    }


@router.get("/action-needed")
def action_needed(session: Session = Depends(get_session)) -> dict:
    return {"items": connections(session)["action_needed"]}


@router.post("/human-actions/start")
def begin_human_action(
    body: HumanActionStart,
    session: Session = Depends(get_session),
) -> dict:
    """Start or reuse a stable human handoff without claiming recovery."""
    from backend.app.services.human_actions import start_human_action

    ensure_seeded(session)
    cg = session.exec(
        select(Campground)
        .where(Campground.provider == body.provider)
        .where(Campground.external_id == body.campground_external_id)
    ).first()
    if cg:
        if not body.campground_name:
            body.campground_name = cg.campground_name
        if not body.action_url:
            body.action_url = _solve_url_for(cg)
    action = start_human_action(session, body)
    return {
        **_private_action_payload(action),
        "note": "Action started. Provider health changes only after an independent verification succeeds.",
    }


@router.post("/human-actions/{action_id}/complete")
def finish_human_action(
    action_id: str,
    body: Optional[HumanActionComplete] = None,
    session: Session = Depends(get_session),
) -> dict:
    """Finish private browsing or record a blocker awaiting verification."""
    from backend.app.services.human_actions import complete_human_action

    try:
        action = complete_human_action(
            session,
            action_id,
            detail=body.detail if body else None,
        )
    except KeyError:
        raise HTTPException(404, "human action not found") from None
    private_check = is_private_inventory_check_action(session, action)
    return {
        **action.model_dump(),
        "note": (
            "Private inventory check finished. It was never a system-health failure."
            if private_check
            else "Recorded. Health is unchanged until a permitted provider check verifies recovery."
        ),
    }


@router.post("/human-actions/{action_id}/start")
def begin_existing_human_action(
    action_id: str,
    session: Session = Depends(get_session),
) -> dict:
    """Record that the owner opened an existing handoff; health is unchanged."""
    from backend.app.services.human_actions import enqueue_human_action_notification

    action = session.get(HumanAction, action_id)
    if not action:
        raise HTTPException(404, "human action not found")
    if action.status == "verified":
        raise HTTPException(409, "human action is already verified")
    campground = session.exec(
        select(Campground)
        .where(Campground.provider == action.provider)
        .where(Campground.external_id == action.campground_external_id)
    ).first()
    if is_private_inventory_check_action(session, action, campground):
        if campground:
            action.action_url = private_inventory_check_url(
                campground,
                action.action_url,
            )
    action.status = "pending"
    action.updated_at = datetime.utcnow()
    action.verification_error = None
    session.add(action)
    enqueue_human_action_notification(session, action)
    session.commit()
    session.refresh(action)
    return {
        **_private_action_payload(action),
        "note": "Action opened. Provider health changes only after an independent verification succeeds.",
    }


@router.post("/human-actions/{action_id}/browser/start")
async def start_human_verification_browser(
    action_id: str,
    token: Optional[str] = None,
    session: Session = Depends(get_session),
    x_action_token: Optional[str] = Header(
        default=None,
        alias="X-Action-Token",
    ),
) -> dict:
    """Start a human-controlled browser on the action's official provider URL."""
    action = _authorized_human_action(
        session,
        action_id,
        _provided_action_token(token, x_action_token),
    )
    if action.status == "verified":
        raise HTTPException(409, "human action is already verified")
    if not action.action_url:
        raise HTTPException(400, "human action has no official verification URL")
    try:
        status = await verification_browser.start(
            action.id,
            action.provider,
            action.action_url,
        )
    except VerificationBrowserError as exc:
        code = 503 if "not installed" in str(exc).lower() else 400
        raise HTTPException(code, str(exc)) from exc
    return {
        **status,
        "action_status": action.status,
        "note": "You control this browser. No CAPTCHA is solved automatically.",
    }


@router.get("/human-actions/{action_id}/browser/frame")
async def human_verification_browser_frame(
    action_id: str,
    token: Optional[str] = None,
    session: Session = Depends(get_session),
    x_action_token: Optional[str] = Header(
        default=None,
        alias="X-Action-Token",
    ),
) -> Response:
    """Return the current private browser frame without caching it."""
    _authorized_human_action(
        session,
        action_id,
        _provided_action_token(token, x_action_token),
    )
    try:
        frame = await verification_browser.screenshot(action_id)
    except VerificationBrowserError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(
        content=frame,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store, private",
            "Pragma": "no-cache",
        },
    )


@router.post("/human-actions/{action_id}/browser/input")
async def human_verification_browser_input(
    action_id: str,
    event: dict[str, Any],
    token: Optional[str] = None,
    session: Session = Depends(get_session),
    x_action_token: Optional[str] = Header(
        default=None,
        alias="X-Action-Token",
    ),
) -> dict:
    """Relay bounded pointer/keyboard input from the owner to the private browser."""
    _authorized_human_action(
        session,
        action_id,
        _provided_action_token(token, x_action_token),
    )
    try:
        return await verification_browser.input(action_id, event)
    except (TypeError, ValueError, VerificationBrowserError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/human-actions/{action_id}/browser/finish")
async def finish_human_verification_browser(
    action_id: str,
    token: Optional[str] = None,
    session: Session = Depends(get_session),
    x_action_token: Optional[str] = Header(
        default=None,
        alias="X-Action-Token",
    ),
) -> dict:
    """Save the monitor session, then independently validate when permitted."""
    action = _authorized_human_action(
        session,
        action_id,
        _provided_action_token(token, x_action_token),
    )
    try:
        browser_result = await verification_browser.finish(action_id)
    except VerificationBrowserError as exc:
        # ``finish`` closes the live browser before independent validation. If
        # validation leaves an action awaiting verification, a retry from the
        # still-rendered UI used to fail with a permanent 409. Reuse the saved
        # session for that retry; a never-finished pending action must still
        # reopen its browser instead of claiming progress.
        if (
            "verification browser session is not running" not in str(exc).lower()
            or action.status != "awaiting_verification"
            or action.completed_at is None
        ):
            raise HTTPException(409, str(exc)) from exc
        browser_result = {
            "saved": False,
            "provider": action.provider,
            "final_url": action.action_url,
            "challenge_still_visible": None,
            "verification_required": True,
            "reused_saved_session": True,
        }

    from backend.app.services.human_actions import complete_human_action

    action = complete_human_action(session, action.id)
    campground = session.exec(
        select(Campground)
        .where(Campground.provider == action.provider)
        .where(Campground.external_id == action.campground_external_id)
    ).first()

    # The final browser frame can remain on stale challenge HTML after the
    # provider has issued a valid cookie/token. Always reload once in a fresh
    # monitor context before deciding whether the action is still blocked.
    try:
        validation = (
            await _run_provider_auth_action_validation(session, action)
            if action.action_type == "sign_in"
            else await _run_independent_human_action_validation(
                session,
                campground,
            )
        )
    except Exception:  # noqa: BLE001
        # The owner's completed browser session has already been saved. Keep
        # that recoverable progress and return a stable action-needed response
        # instead of leaking an internal validation exception as HTTP 500.
        logger.exception(
            "Post-browser validation failed for human action %s",
            action.id,
        )
        validation = {
            "attempted": True,
            "status": "validation_error",
            "detail": (
                "The saved browser session could not be checked. Reopen or retry "
                "verification; your saved session was preserved."
            ),
        }
    session.refresh(action)
    if action.status != "verified":
        action.verification_error = validation["detail"]
        action.updated_at = datetime.utcnow()
        session.add(action)
        session.commit()
        session.refresh(action)
    if campground:
        session.refresh(campground)
    return {
        **browser_result,
        "action": action.model_dump(),
        "verified": action.status == "verified",
        "healthy": bool(
            action.status == "verified"
            and campground
            and campground.connection_state == "up"
        ),
        "status": action.status,
        "action_needed": action.status != "verified",
        "provider_state": campground.connection_state if campground else "unknown",
        "validation": validation,
        "note": (
            (
                "Private check completed. This park remains human-assisted "
                "and is not automatically inventory-monitored."
                if campground
                and campground.provider in {"san_mateo", "santa_clara"}
                else "Recovery verified by an independent permitted monitor check."
            )
            if action.status == "verified"
            else "Action Needed remains until an independent permitted monitor check succeeds."
        ),
    }


# Sign-in style actions use the account flow; San Mateo has no account, so
# its CAPTCHA/manual-verification actions are also completed in native Chrome.
_NATIVE_ACTION_TYPES = {
    "recreation_gov": {"sign_in"},
    "reserve_california": {"sign_in"},
    "san_mateo": {"sign_in", "solve_captcha", "human_verification"},
}


def _require_native_recreation_sign_in(action: HumanAction) -> None:
    allowed = _NATIVE_ACTION_TYPES.get(action.provider, set())
    if action.provider not in NATIVE_BROWSER_MANAGERS or action.action_type not in allowed:
        raise HTTPException(
            400,
            "Native Chrome is available only for Recreation.gov, "
            "ReserveCalifornia, and San Mateo human actions.",
        )
    if action.status == "verified":
        raise HTTPException(409, "human action is already verified")


def _native_manager_and_url(provider: str) -> tuple[Any, str]:
    # Resolved through module globals at call time so tests can monkeypatch
    # the per-provider manager objects.
    if provider == "reserve_california":
        return native_reserve_california_browser, RESERVE_CALIFORNIA_SPEC.official_url
    if provider == "san_mateo":
        return native_san_mateo_browser, SAN_MATEO_SPEC.official_url
    return native_recreation_browser, RECREATION_GOV_OFFICIAL_URL


@router.post("/human-actions/{action_id}/native-browser/start")
async def start_native_recreation_browser(
    action_id: str,
    token: Optional[str] = None,
    session: Session = Depends(get_session),
    x_action_token: Optional[str] = Header(
        default=None,
        alias="X-Action-Token",
    ),
) -> dict[str, Any]:
    """Open normal system Chrome for an owner-completed Recreation.gov challenge."""
    action = _authorized_human_action(
        session,
        action_id,
        _provided_action_token(token, x_action_token),
    )
    _require_native_recreation_sign_in(action)
    manager, official_url = _native_manager_and_url(action.provider)
    try:
        result = await manager.start(
            action.id,
            action.provider,
            official_url,
        )
    except NativeRecreationBrowserError as exc:
        return {
            "opened": False,
            "provider": action.provider,
            "browser": "native_chrome",
            "verified": False,
            "validation": {
                "status": "browser_unavailable",
                "detail": str(exc),
            },
            "note": "The embedded private browser remains available as a fallback.",
        }
    except Exception:  # noqa: BLE001
        return {
            "opened": False,
            "provider": action.provider,
            "browser": "native_chrome",
            "verified": False,
            "validation": {
                "status": "browser_unavailable",
                "detail": "The dedicated Chrome window could not be opened.",
            },
            "note": "The embedded private browser remains available as a fallback.",
        }
    live_view_url = get_settings().dashboard_novnc_url or None
    return {
        **result,
        "live_view_url": live_view_url,
        "note": (
            "The browser is open on the watcher machine. Open the live view "
            "to see and drive it, complete the CAPTCHA or sign-in there, then "
            "come back and press Finish & verify."
            if live_view_url
            else "Complete the CAPTCHA or sign-in yourself in the visible "
            "Chrome window, then return here and press Finish & verify."
        ),
    }


@router.post("/human-actions/{action_id}/native-browser/finish")
async def finish_native_recreation_browser(
    action_id: str,
    token: Optional[str] = None,
    session: Session = Depends(get_session),
    x_action_token: Optional[str] = Header(
        default=None,
        alias="X-Action-Token",
    ),
) -> dict[str, Any]:
    """Verify the owner's live Chrome context without starting another login."""
    action = _authorized_human_action(
        session,
        action_id,
        _provided_action_token(token, x_action_token),
    )
    _require_native_recreation_sign_in(action)
    manager, _ = _native_manager_and_url(action.provider)
    try:
        result = await manager.finish(action.id)
        validation = result["validation"]
    except NativeRecreationBrowserError as exc:
        result = {"verified": False}
        validation = {
            "status": "browser_unavailable",
            "detail": str(exc),
        }
    except Exception:  # noqa: BLE001
        result = {"verified": False}
        validation = {
            "status": "browser_unavailable",
            "detail": (
                "The visible Chrome session could not be verified. "
                "Keep it open and try Finish again."
            ),
        }

    now = datetime.utcnow()
    if result.get("verified"):
        # Same-context positive account evidence is authoritative here. Do not
        # run the headless validate-only login, which can trigger a new CAPTCHA.
        action.status = "verified"
        action.completed_at = action.completed_at or now
        action.verified_at = now
        action.verification_error = None
    elif action.status != "verified":
        action.status = "awaiting_verification"
        action.completed_at = action.completed_at or now
        action.verified_at = None
        action.verification_error = str(validation["detail"])[:2000]
    action.updated_at = now
    session.add(action)
    session.commit()
    session.refresh(action)

    verified = action.status == "verified"
    return {
        "verified": verified,
        "status": action.status,
        "action_needed": not verified,
        "validation": validation,
        "live_view_url": get_settings().dashboard_novnc_url or None,
        "note": (
            "Sign-in was verified in the same visible Chrome context and the "
            "session was saved."
            if verified
            else (
                "Chrome remains open. Complete the visible provider step and "
                "press Finish & verify again."
            )
        ),
    }


@router.get("/human-actions")
def list_human_actions(
    active_only: bool = True,
    session: Session = Depends(get_session),
) -> list[dict]:
    stmt = select(HumanAction).order_by(col(HumanAction.started_at).desc())
    if active_only:
        stmt = stmt.where(
            HumanAction.status.in_(["pending", "awaiting_verification"])
        )
    return [row.model_dump() for row in session.exec(stmt).all()]


@router.post("/action-needed/{provider}/{external_id}/mark-solved")
def mark_captcha_solved(
    provider: str,
    external_id: str,
    session: Session = Depends(get_session),
) -> dict:
    """Record a human handoff without pretending browser cookies were imported.

    A browser opened from the dashboard has a different cookie jar from the
    monitor.  Therefore this acknowledgement never marks the provider healthy
    or clears an actual CAPTCHA state; only a later permitted scan can do that.
    """
    ensure_seeded(session)
    # Match by external_id, campground name, or fuzzy Azalea/Sequoia keys
    cg = session.exec(
        select(Campground)
        .where(Campground.provider == provider)
        .where(Campground.external_id == external_id)
    ).first()
    if not cg:
        name_guess = external_id.replace("_", " ")
        cg = session.exec(
            select(Campground)
            .where(Campground.provider == provider)
            .where(Campground.campground_name == name_guess)
        ).first()
    if not cg and provider == "san_mateo":
        # UI sometimes posts campground_name-derived tokens
        key = external_id.lower()
        for row in session.exec(select(Campground).where(Campground.provider == "san_mateo")).all():
            blob = f"{row.external_id} {row.campground_name}".lower()
            if key in blob or any(p in blob for p in key.split("_") if len(p) > 3):
                cg = row
                break
    if not cg:
        raise HTTPException(404, "campground not found")

    from backend.app.services.human_actions import (
        complete_human_action,
        ensure_human_action,
    )

    action = ensure_human_action(
        session,
        provider=cg.provider,
        campground_external_id=cg.external_id,
        campground_name=cg.campground_name,
        action_type="human_verification",
        title="Human verification required",
        detail=cg.last_error or "Owner opened the official verification page.",
        action_url=_solve_url_for(cg),
    )
    action = complete_human_action(session, action.id)

    # Record the handoff for this park (and twin SMC loop if either flat).
    targets = [cg]
    if provider == "san_mateo":
        targets = list(
            session.exec(select(Campground).where(Campground.provider == "san_mateo")).all()
        )

    cleared: list[str] = []
    for row in targets:
        attrs = dict(row.attributes or {})
        attrs["owner_completed_human_check_at"] = datetime.utcnow().isoformat() + "Z"
        row.attributes = attrs
        session.add(row)
        cleared.append(row.campground_name)
    session.commit()

    from backend.app.services.activity_log import append

    append(
        f"owner completed human verification handoff for {', '.join(cleared)}",
        park=cg.campground_name,
        provider=provider,
        level="info",
    )
    return {
        "ok": True,
        "campground": cg.campground_name,
        "cleared": cleared,
        "connection_state": cg.connection_state,
        "human_action_id": action.id,
        "human_action_status": action.status,
        "note": (
            "Acknowledged. The monitor does not receive your browser cookies, so its status "
            "will change only after a permitted monitor scan succeeds."
        ),
    }


@router.get("/preferences", response_model=Preferences)
def get_preferences(session: Session = Depends(get_session)) -> Preferences:
    ensure_seeded(session)
    prefs = session.get(Preferences, 1)
    assert prefs
    return prefs


@router.put("/preferences", response_model=Preferences)
def update_preferences(
    body: PreferencesUpdate,
    session: Session = Depends(get_session),
) -> Preferences:
    ensure_seeded(session)
    prefs = session.get(Preferences, 1)
    assert prefs
    data = body.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(prefs, k, v)
    prefs.updated_at = datetime.utcnow()
    session.add(prefs)
    session.commit()
    session.refresh(prefs)
    return prefs


@router.post("/preferences/apply-expert")
def apply_expert_preferences(session: Session = Depends(get_session)) -> Preferences:
    """Reset prefs to expert/community cancel-monitor profile (Bay Area 2024–2026)."""
    from backend.app.core.expert_criteria import EXPERT_PREFS

    ensure_seeded(session)
    prefs = session.get(Preferences, 1)
    assert prefs
    for k, v in EXPERT_PREFS.items():
        if hasattr(prefs, k):
            setattr(prefs, k, v)
    prefs.updated_at = datetime.utcnow()
    session.add(prefs)
    session.commit()
    session.refresh(prefs)
    return prefs


@router.get("/criteria/expert")
def expert_criteria_info() -> dict:
    from backend.app.core.expert_criteria import (
        BASE_SCAN_INTERVAL_SECONDS,
        EXPERT_PREFS,
        NEAR_TRIP_DAYS,
        RELEASE_HOUR_PT,
        TIER_A_PARKS,
        TIER_B_PARKS,
        TIER_C_PARKS,
    )

    return {
        "prefs": EXPERT_PREFS,
        "tier_a": sorted(TIER_A_PARKS),
        "tier_b": sorted(TIER_B_PARKS),
        "tier_c": sorted(TIER_C_PARKS),
        "near_trip_days": NEAR_TRIP_DAYS,
        "release_hour_pt": RELEASE_HOUR_PT,
        "base_scan_interval_seconds": BASE_SCAN_INTERVAL_SECONDS,
        "notes": [
            "Monitor 1n+2n+3n; short min stay catches more ReserveCalifornia cancels.",
            "Saturday night is scarcest; Fri–Sun preferred product.",
            "Filters sparingly: soft fire-ring/shade/redwoods; group OK; hard exclude RV-only/cabin.",
            "Urgency highest within ~14 days of arrival; RCA unlocks often ~08:00 PT.",
            "Portola: poll all facilities (628/629/626/625) — family + walk-in + group.",
            "You book manually via official link — never auto-reserve.",
        ],
    }


@router.get("/campgrounds", response_model=list[ProviderStatusOut])
def list_campgrounds(session: Session = Depends(get_session)) -> list[ProviderStatusOut]:
    ensure_seeded(session)
    rows = session.exec(
        select(Campground).order_by(Campground.provider, Campground.campground_name)
    ).all()
    return [_cg_status(r) for r in rows]


@router.patch("/campgrounds/{campground_id}", response_model=ProviderStatusOut)
def patch_campground(
    campground_id: int,
    body: CampgroundUpdate,
    session: Session = Depends(get_session),
) -> ProviderStatusOut:
    cg = session.get(Campground, campground_id)
    if not cg:
        raise HTTPException(404, "campground not found")
    data = body.model_dump(exclude_unset=True)
    if data.get("official_alert_configured") is True:
        raise HTTPException(
            409,
            "Official alerts can only be enabled by provider-account verification.",
        )
    for k, v in data.items():
        setattr(cg, k, v)
    session.add(cg)
    session.commit()
    session.refresh(cg)
    return _cg_status(cg)


@router.get("/openings", response_model=list[OpeningOut])
def list_openings(
    limit: int = 50,
    sort: str = "rank",
    session: Session = Depends(get_session),
) -> list[OpeningOut]:
    """sort=rank (recommendation) | sort=soonest (closest start_date first)."""
    ensure_seeded(session)
    sort_key = sort if sort in {"rank", "soonest"} else "rank"
    rows = top_openings(session, limit=limit, sort=sort_key)
    return [OpeningOut.model_validate(opening_to_out(session, r)) for r in rows]


@router.get("/recommendations")
def recommendations(
    limit: int = 40,
    session: Session = Depends(get_session),
) -> dict:
    """Dual view: ranked recommendations + soonest-first timeline."""
    ensure_seeded(session)
    ranked = top_openings(session, limit=limit, sort="rank")
    soonest = top_openings(session, limit=limit, sort="soonest")
    return {
        "engine": "expert_criteria + rank_score",
        "note": (
            "Ranked = best match for your prefs (near-trip, Saturday, redwoods, drive). "
            "Soonest = closest arrival dates first so you see what's bookable next. "
            "Engine is not stuck while scan progress/heartbeats keep updating."
        ),
        "ranked": [opening_to_out(session, r) for r in ranked],
        "soonest": [opening_to_out(session, r) for r in soonest],
        "counts": {"ranked": len(ranked), "soonest": len(soonest)},
    }


BROWSE_SITE_LIMIT_PER_PARK = 40
BROWSE_STAY_LIMIT_PER_SITE = 12


def _next_available_night(session: Session, cg: Campground) -> Optional[dict]:
    """Earliest night this park currently shows as available, matching or not.

    Weekend-shaped matches drive alerts, but a park whose only free nights are
    midweek should still say so instead of looking mysteriously empty.
    """
    from backend.app.models.schemas import Observation

    row = session.exec(
        select(Observation)
        .where(Observation.provider == cg.provider)
        .where(Observation.campground_external_id == cg.external_id)
        .where(Observation.status == "available")
        .where(Observation.night_date >= date.today())
        .order_by(col(Observation.night_date).asc())
    ).first()
    if not row:
        return None
    return {
        "night": row.night_date.isoformat(),
        "weekday": row.night_date.strftime("%a"),
        "campsite_name": row.campsite_name or row.campsite_id,
    }


@router.get("/inventory/by-park")
def inventory_by_park(session: Session = Depends(get_session)) -> list[dict]:
    """Each park → bounded sites/stays with weekday labels + deep book links.

    Openings are grouped before applying limits. This guarantees that every
    campground with a current preference-matching opening is represented even
    when another provider has thousands of higher-ranked stays.
    """
    ensure_seeded(session)
    rows = matching_openings(session)
    all_cg = session.exec(
        select(Campground)
        .where(Campground.enabled == True)  # noqa: E712
        .order_by(
            Campground.drive_minutes_from_94041, Campground.campground_name
        )
    ).all()

    # Provider facility names are not catalog park names.  ReserveCalifornia,
    # for example, reports "Portola Campground (sites ...)" for an opening
    # whose configured park is "Portola Redwoods".  External ID is the stable
    # park identity; an exact name fallback is used only when that ID is absent
    # and the catalog match is unambiguous.
    catalog_by_external: dict[tuple[str, str], list[Campground]] = {}
    catalog_by_name: dict[tuple[str, str], list[Campground]] = {}
    for campground in all_cg:
        external_id = (campground.external_id or "").strip()
        if external_id:
            catalog_by_external.setdefault(
                (campground.provider, external_id), []
            ).append(campground)
        catalog_by_name.setdefault(
            (campground.provider, campground.campground_name), []
        ).append(campground)

    def catalog_key(campground: Campground) -> tuple[str, str, str]:
        if campground.id is not None:
            return ("catalog_id", campground.provider, str(campground.id))
        external_id = (campground.external_id or "").strip()
        if external_id:
            return ("catalog_external", campground.provider, external_id)
        return ("catalog_name", campground.provider, campground.campground_name)

    def campground_for(opening: Opening) -> Campground | None:
        external_id = (opening.campground_external_id or "").strip()
        if external_id:
            matches = catalog_by_external.get((opening.provider, external_id), [])
            return matches[0] if len(matches) == 1 else None
        matches = catalog_by_name.get(
            (opening.provider, opening.campground_name), []
        )
        return matches[0] if len(matches) == 1 else None

    def opening_key(
        opening: Opening, campground: Campground | None
    ) -> tuple[str, str, str]:
        if campground is not None:
            return catalog_key(campground)
        external_id = (opening.campground_external_id or "").strip()
        if external_id:
            return ("opening_external", opening.provider, external_id)
        return ("opening_name", opening.provider, opening.campground_name)

    by_park: dict[tuple[str, str, str], dict] = {}
    browse_preferences = session.get(Preferences, 1)

    for op in rows:
        cg_row = campground_for(op)
        key = opening_key(op, cg_row)
        if key not in by_park:
            st = _cg_status(
                cg_row
                or Campground(
                    provider=op.provider,
                    external_id=op.campground_external_id,
                    park_name=op.park_name,
                    campground_name=op.campground_name,
                    booking_url=op.booking_url,
                )
            )
            by_park[key] = {
                "provider": op.provider,
                "campground_external_id": (
                    cg_row.external_id if cg_row else op.campground_external_id
                ),
                "park_name": cg_row.park_name if cg_row else op.park_name,
                "campground_name": (
                    cg_row.campground_name if cg_row else op.campground_name
                ),
                "drive_minutes_from_94041": (
                    cg_row.drive_minutes_from_94041 if cg_row else None
                ),
                "origin_label": "Mountain View, CA",
                "booking_url": st.booking_url or op.booking_url,
                "solve_url": st.solve_url,
                "action_needed": st.action_needed,
                "connection_state": st.connection_state,
                "coverage_mode": st.coverage_mode,
                "sites": {},
                "_matching_site_keys": set(),
                "_matching_stay_count": 0,
            }
        attrs = op.site_attributes or {}
        facility_name = str(
            attrs.get("facility_name")
            or attrs.get("campground_name")
            or op.campground_name
            or ""
        ).strip()
        facility_id = str(attrs.get("facility_id") or "").strip()
        facility_identity = (
            f"id:{facility_id}"
            if facility_id
            else f"name:{facility_name.casefold()}"
        )
        campsite_identity = op.campsite_id or op.campsite_name
        site_key = (facility_identity, campsite_identity)
        block = by_park[key]
        block["_matching_site_keys"].add(site_key)
        block["_matching_stay_count"] += 1
        sites = block["sites"]
        if (
            site_key not in sites
            and len(sites) >= BROWSE_SITE_LIMIT_PER_PARK
        ):
            continue
        if (
            site_key in sites
            and len(sites[site_key]["stays"]) >= BROWSE_STAY_LIMIT_PER_SITE
        ):
            continue

        enriched = opening_to_out(
            session,
            op,
            campground=cg_row,
            preferences=browse_preferences,
        )
        if site_key not in sites:
            preference = site_preference(
                op.provider,
                op.campground_external_id,
                op.campsite_name or "",
                op.campsite_id or "",
            )
            sites[site_key] = {
                "campsite_id": op.campsite_id,
                "campsite_name": op.campsite_name or op.campsite_id,
                "facility_id": facility_id or None,
                "facility_name": facility_name or None,
                "access": enriched.get("access"),
                "has_fire_ring": enriched.get("has_fire_ring"),
                "tags": enriched.get("tags") or [],
                "owner_rank": preference["rank"],
                "owner_avoid": preference["avoid"],
                "stays": [],
            }
        sites[site_key]["stays"].append(
            {
                "start_date": op.start_date.isoformat(),
                "end_date": op.end_date.isoformat(),
                "nights": op.nights,
                "stay_label": enriched.get("stay_label"),
                "day_labels": enriched.get("day_labels") or [],
                "event_type": op.event_type,
                "rank_score": op.rank_score,
                "price_total": op.price_total,
                "alerted": op.alerted,
                "booking_url": _booking_url_for_stay(
                    str(enriched.get("booking_url") or op.booking_url),
                    op.start_date,
                    op.nights,
                ),
                "booking_note": enriched.get("booking_note"),
            }
        )

    out: list[dict] = []

    for cg in all_cg:
        key = catalog_key(cg)
        st = _cg_status(cg)
        if key in by_park:
            block = by_park[key]
            total_matching_site_count = len(
                block.pop("_matching_site_keys", set())
            )
            total_matching_stay_count = int(
                block.pop("_matching_stay_count", 0)
            )
            site_list = sorted(
                block["sites"].values(),
                key=lambda s: (
                    bool(s.get("owner_avoid")),
                    s.get("owner_rank") if s.get("owner_rank") is not None else 9999,
                    s["campsite_name"],
                ),
            )
            for s in site_list:
                # Closest dates first within each site
                s["stays"] = sorted(s.get("stays") or [], key=lambda st: st.get("start_date") or "")
                s["stays"] = sorted(s["stays"], key=lambda t: t["start_date"])
                day_set: dict[str, str] = {}
                for st_row in s["stays"]:
                    for lab in st_row.get("day_labels") or []:
                        day_set[lab] = lab
                s["available_days"] = sorted(day_set.keys())
                s["available_day_labels"] = s["available_days"]
            block["sites"] = site_list
            block["site_count"] = len(site_list)
            block["total_matching_site_count"] = total_matching_site_count
            block["total_matching_stay_count"] = total_matching_stay_count
            block["sites_truncated"] = (
                total_matching_site_count > len(site_list)
            )
            block["stays_truncated"] = total_matching_stay_count > sum(
                len(site.get("stays") or []) for site in site_list
            )
            block["has_availability"] = True
            block["connection_state"] = st.connection_state
            block["action_needed"] = st.action_needed
            block["solve_url"] = st.solve_url
            block["last_scan_status"] = st.last_scan_status
            block["last_error"] = st.last_error
            block["coverage_mode"] = st.coverage_mode
            block["owner_picks"] = campground_pick_summary(
                cg.provider, cg.external_id
            )
            block["next_available"] = _next_available_night(session, cg)
            out.append(block)
        else:
            out.append(
                {
                    "provider": cg.provider,
                    "campground_external_id": cg.external_id,
                    "park_name": cg.park_name,
                    "campground_name": cg.campground_name,
                    "drive_minutes_from_94041": cg.drive_minutes_from_94041,
                    "origin_label": "Mountain View, CA",
                    "booking_url": cg.booking_url,
                    "solve_url": st.solve_url,
                    "action_needed": st.action_needed,
                    "connection_state": st.connection_state,
                    "coverage_mode": cg.coverage_mode,
                    "last_scan_status": st.last_scan_status,
                    "last_error": cg.last_error,
                    "sites": [],
                    "site_count": 0,
                    "total_matching_site_count": 0,
                    "total_matching_stay_count": 0,
                    "sites_truncated": False,
                    "stays_truncated": False,
                    "has_availability": False,
                    "owner_picks": campground_pick_summary(
                        cg.provider, cg.external_id
                    ),
                    "next_available": _next_available_night(session, cg),
                }
            )

    # Do not silently drop a live opening if its provider ID is not yet present
    # in the catalog.  Such blocks retain their provider identity and remain
    # distinct from catalog parks until configuration catches up.
    catalog_keys = {catalog_key(campground) for campground in all_cg}
    for key, block in by_park.items():
        if key in catalog_keys:
            continue
        total_matching_site_count = len(
            block.pop("_matching_site_keys", set())
        )
        total_matching_stay_count = int(
            block.pop("_matching_stay_count", 0)
        )
        site_list = sorted(block["sites"].values(), key=lambda s: s["campsite_name"])
        for site in site_list:
            site["stays"] = sorted(
                site.get("stays") or [],
                key=lambda stay: stay.get("start_date") or "",
            )
            day_set = {
                label: label
                for stay in site["stays"]
                for label in (stay.get("day_labels") or [])
            }
            site["available_days"] = sorted(day_set)
            site["available_day_labels"] = site["available_days"]
        block["sites"] = site_list
        block["site_count"] = len(site_list)
        block["total_matching_site_count"] = total_matching_site_count
        block["total_matching_stay_count"] = total_matching_stay_count
        block["sites_truncated"] = total_matching_site_count > len(site_list)
        block["stays_truncated"] = total_matching_stay_count > sum(
            len(site.get("stays") or []) for site in site_list
        )
        block["has_availability"] = True
        block.setdefault("last_scan_status", "unknown")
        block.setdefault("last_error", None)
        out.append(block)
    return out


@router.get("/activity")
def activity(limit: int = 120) -> dict:
    from backend.app.services.activity_log import snapshot

    return snapshot(limit=limit)


@router.post("/openings/dismiss")
def dismiss_opening_stable(
    body: OpeningDismissRequest,
    session: Session = Depends(get_session),
) -> dict:
    """Dismiss by stable fingerprint so refreshes cannot target the wrong row."""
    op = session.exec(
        select(Opening).where(Opening.fingerprint == body.fingerprint)
    ).first()
    if not op:
        raise HTTPException(404, "opening not found")
    op.dismissed = True
    session.add(op)
    session.commit()
    return {"ok": True, "id": op.id, "fingerprint": op.fingerprint}


@router.post("/openings/{opening_id}/dismiss")
def dismiss_opening(opening_id: int, session: Session = Depends(get_session)) -> dict:
    op = session.get(Opening, opening_id)
    if not op:
        raise HTTPException(404, "opening not found")
    op.dismissed = True
    session.add(op)
    session.commit()
    return {"ok": True, "id": opening_id, "fingerprint": op.fingerprint}


@router.post("/openings/{opening_id}/episodes/{episode_number}/dismiss")
def dismiss_opening_episode(
    opening_id: int,
    episode_number: int,
    session: Session = Depends(get_session),
) -> dict:
    """Dismiss exactly the availability episode shown by the command center."""
    op = session.get(Opening, opening_id)
    if not op:
        raise HTTPException(404, "opening not found")
    episode = session.exec(
        select(AvailabilityEpisode)
        .where(AvailabilityEpisode.opening_fingerprint == op.fingerprint)
        .where(AvailabilityEpisode.episode_number == episode_number)
    ).first()
    if not episode:
        raise HTTPException(404, "availability episode not found")
    if episode.state != "open":
        raise HTTPException(409, "availability episode is no longer open")
    op.dismissed = True
    session.add(op)
    session.commit()
    return {
        "ok": True,
        "id": opening_id,
        "fingerprint": op.fingerprint,
        "episode_number": episode_number,
    }


@router.get("/alerts", response_model=list[AlertOut])
def list_alerts(limit: int = 50, session: Session = Depends(get_session)) -> list[AlertOut]:
    rows = session.exec(
        select(Alert).order_by(col(Alert.created_at).desc()).limit(limit)
    ).all()
    return [AlertOut.model_validate(r, from_attributes=True) for r in rows]


@router.post("/alerts/test")
def test_alert(session: Session = Depends(get_session)) -> dict:
    ensure_seeded(session)
    prefs = session.get(Preferences, 1)
    assert prefs
    results = send_test_alert(session, prefs.owner_email)
    return {
        "ok": any(r.success for r in results),
        "recipient": prefs.owner_email,
        "channels": [
            {
                "channel": r.channel,
                "success": r.success,
                "receipt": r.receipt,
                "error": r.error,
            }
            for r in results
        ],
    }


@router.post("/scan")
async def trigger_scan(
    provider: Optional[str] = None,
    session: Session = Depends(get_session),
) -> dict:
    run = await run_coordinated_scan(session, only_provider=provider, force=True)
    if run is None:
        raise HTTPException(409, "A scan is already running; follow its progress in Activity Log.")
    return {
        "id": run.id,
        "status": run.status,
        "campgrounds_scanned": run.campgrounds_scanned,
        "openings_found": run.openings_found,
        "alerts_sent": run.alerts_sent,
        "errors": run.errors,
        "notes": run.notes,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


@router.get("/scans")
def list_scans(limit: int = 20, session: Session = Depends(get_session)) -> list[dict]:
    rows = session.exec(
        select(ScanRun).order_by(col(ScanRun.started_at).desc()).limit(limit)
    ).all()
    return [
        {
            "id": r.id,
            "status": r.status,
            "started_at": r.started_at,
            "finished_at": r.finished_at,
            "campgrounds_scanned": r.campgrounds_scanned,
            "openings_found": r.openings_found,
            "alerts_sent": r.alerts_sent,
            "errors": r.errors,
            "notes": r.notes,
        }
        for r in rows
    ]


@router.get("/chat/status")
def chat_status() -> dict:
    from backend.app.services.nl_chat import openai_configured

    settings = get_settings()
    return {
        "configured": openai_configured(),
        "model": settings.openai_model,
        "daily_digest": settings.openai_daily_digest,
        "daily_digest_hour": settings.openai_daily_digest_hour,
        "max_completion_tokens": settings.openai_max_completion_tokens,
        "note": (
            "NL chat answers from live DB inventory only (soonest + ranked). "
            "Never books. Uses gpt-4o-mini by default to save tokens."
        ),
    }


@router.post("/chat")
async def chat_nl(
    body: dict,
    session: Session = Depends(get_session),
) -> dict:
    """Natural language search over live openings inventory."""
    from backend.app.services.nl_chat import chat

    message = str(body.get("message") or body.get("q") or "").strip()
    history = body.get("history") if isinstance(body.get("history"), list) else []
    ensure_seeded(session)
    return await chat(session, message, history=history)


@router.post("/digest/run")
async def digest_run_now(session: Session = Depends(get_session)) -> dict:
    """Send daily digest to Telegram immediately (manual test)."""
    from backend.app.services.daily_digest import run_daily_digest

    ensure_seeded(session)
    return await run_daily_digest(session)


@router.get("/telegram/status")
async def telegram_status() -> dict:
    from backend.app.services.telegram import get_telegram

    settings = get_settings()
    tg = get_telegram()
    me = await tg.get_me() if settings.telegram_bot_token else {"ok": False}
    return {
        "configured": tg.configured,
        "enabled": settings.telegram_enabled,
        "chat_id_set": bool(settings.telegram_chat_id),
        "token_set": bool(settings.telegram_bot_token),
        "poll_commands": settings.telegram_poll_commands,
        "bot": me.get("result") if me.get("ok") else None,
        "error": None if me.get("ok") or not settings.telegram_bot_token else me,
        "setup": (
            "1) Telegram → @BotFather → /newbot → copy token to TELEGRAM_BOT_TOKEN\n"
            "2) Message your bot once\n"
            "3) Open https://api.telegram.org/bot<TOKEN>/getUpdates → find chat.id\n"
            "4) Set TELEGRAM_CHAT_ID and restart API"
        ),
        "captcha_note": (
            "Telegram pings with a clickable solve URL when CAPTCHA blocks inventory."
        ),
    }


@router.post("/telegram/test")
async def telegram_test(session: Session = Depends(get_session)) -> dict:
    from backend.app.services.alerting import deliver_system_alert
    from backend.app.services.telegram import get_telegram

    tg = get_telegram()
    if not tg.configured:
        raise HTTPException(400, "Telegram not configured")
    results = deliver_system_alert(
        session,
        recipient=get_settings().owner_email,
        subject="[Campsite Watch] Telegram test",
        body=(
            "Campsite Watch Telegram test. Openings, DOWN/RECOVERED, "
            "and human-action links land here."
        ),
        kind="telegram_test",
    )
    telegram_rows = [row for row in results if row.channel == "telegram"]
    return {
        "ok": any(row.success for row in telegram_rows),
        "channels": [
            {
                "channel": row.channel,
                "success": row.success,
                "receipt": row.receipt,
                "error": row.error,
            }
            for row in results
        ],
    }


@router.get("/captcha/status")
def captcha_status() -> dict:
    return {
        "configured": False,
        "mode": "human_verification_required",
        "note": (
            "CAPTCHA gates require a human browser handoff. The dashboard and Telegram "
            "provide the official link and record the action; they do not automate a solve."
        ),
    }


@router.get("/automation")
def automation() -> dict:
    from backend.app.services.automation import automation_status

    return automation_status()


@router.post("/captcha/auto-solve")
async def captcha_auto_solve(session: Session = Depends(get_session)) -> dict:
    raise HTTPException(
        410,
        "Automated CAPTCHA solving is disabled. Open the official link and complete human verification yourself.",
    )


@router.get("/search-windows")
def search_windows(session: Session = Depends(get_session)) -> list[dict]:
    settings = get_settings()
    ensure_seeded(session)
    prefs = session.get(Preferences, 1)
    windows = generate_weekend_windows(
        weekend_count=settings.weekend_count,
        horizon_days=settings.horizon_days,
        tz_name=settings.timezone,
        monitor_1_night=getattr(prefs, "monitor_1_night", True) if prefs else True,
        monitor_2_night=getattr(prefs, "monitor_2_night", True) if prefs else True,
        monitor_3_night=getattr(prefs, "monitor_3_night", True) if prefs else True,
        monitor_anytime_booking=getattr(prefs, "monitor_anytime_booking", True)
        if prefs
        else True,
    )
    return [
        {
            "start": w.start.isoformat(),
            "end": w.end.isoformat(),
            "nights": w.nights,
            "label": w.label,
        }
        for w in windows
    ]


@router.get("/auth/status")
def provider_auth_status() -> dict:
    from backend.app.services.provider_auth import auth_status

    return {"providers": auth_status()}


@router.post("/auth/refresh")
async def provider_auth_refresh(
    session: Session = Depends(get_session),
) -> dict:
    from backend.app.services.human_actions import (
        apply_auth_verification,
        ensure_human_action,
    )
    from backend.app.services.provider_auth import (
        ensure_provider_logins,
        provider_login_url,
    )

    ensure_seeded(session)
    results = await ensure_provider_logins()
    action_ids: dict[str, str] = {}
    for provider, result in results.items():
        apply_auth_verification(session, provider, result)
        if result.get("ok") or not result.get("requires_human"):
            continue
        campground = session.exec(
            select(Campground)
            .where(Campground.provider == provider)
            .order_by(Campground.id)
        ).first()
        if campground is None:
            continue
        label = {
            "reserve_california": "ReserveCalifornia",
            "recreation_gov": "Recreation.gov",
            "santa_clara": "Santa Clara County",
            "reserve_america": "ReserveAmerica",
        }.get(provider, provider)
        action = ensure_human_action(
            session,
            provider=provider,
            campground_external_id=campground.external_id,
            campground_name=f"{label} account",
            action_type="sign_in",
            title=f"Sign in to {label}",
            detail=(
                "Stored credentials were submitted, but the provider requires "
                "a human verification step. Complete it in the private browser; "
                "the action clears only after a fresh signed-in check succeeds."
            ),
            action_url=provider_login_url(provider) or campground.booking_url,
        )
        action_ids[provider] = action.id
    return {
        "ok": all(bool(result.get("ok")) for result in results.values()),
        "results": results,
        "human_action_ids": action_ids,
    }


@router.post("/official-alerts/{campground_id}/mark-configured")
def mark_official_alert(campground_id: int, session: Session = Depends(get_session)) -> dict:
    cg = session.get(Campground, campground_id)
    if not cg:
        raise HTTPException(404, "campground not found")
    if not cg.official_alert_supported:
        raise HTTPException(400, "official alerts not supported for this campground")
    raise HTTPException(
        410,
        "Self-confirmation was removed. Run ReserveAmerica browser verification.",
    )


@router.post("/official-alerts/reserve-america/verify")
async def verify_reserveamerica_official_alerts(
    session: Session = Depends(get_session),
) -> dict:
    """Verify configured alerts from the authenticated provider account page."""
    from backend.app.services.reserveamerica_alert_verifier import (
        verify_reserveamerica_alerts,
    )

    ensure_seeded(session)
    return await verify_reserveamerica_alerts(session)


def _booking_url_for_stay(url: str, start: date, nights: int) -> str:
    """Point a provider link at THIS stay's dates, not whichever scan made it.

    A stored booking_url carries the dates of the scan window that discovered
    the site, which is often a different weekend. Rewriting the known date
    parameters lands the owner on the exact scenario they tapped.
    Recreation.gov campsite URLs take no date parameters, so they pass through.
    """
    if not url:
        return url
    parsed = urlparse(url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    iso = start.isoformat()
    changed = False
    for key in ("arrivalDate", "availStartDate", "startDate"):
        if key in params:
            params[key] = [iso]
            changed = True
    if "lengthOfStay" in params:
        params["lengthOfStay"] = [str(max(1, nights))]
        changed = True
    if "date" in params:  # ReserveCalifornia
        params["date"] = [iso]
        changed = True
    if "night" in params:
        params["night"] = [str(max(1, nights))]
        changed = True
    if not changed:
        return url
    return urlunparse(parsed._replace(query=urlencode(params, doseq=True)))


@router.get("/best-sites")
def best_sites(session: Session = Depends(get_session)) -> dict:
    """Owner's hand-ranked sites, answering: which of the good ones are open?

    Every ranked site appears whether or not it is currently bookable, so an
    empty result still tells the owner where their favourites stand.
    """
    from backend.app.core.site_preferences import SITE_PREFERENCES
    from backend.app.models.schemas import Observation

    ensure_seeded(session)
    campgrounds = {
        (c.provider, c.external_id): c
        for c in session.exec(
            select(Campground).where(Campground.enabled == True)  # noqa: E712
        ).all()
    }
    open_rows = session.exec(
        select(Opening)
        .where(Opening.is_available == True)  # noqa: E712
        .where(Opening.live_verified == True)  # noqa: E712
        .where(Opening.dismissed == False)  # noqa: E712
    ).all()

    parks: list[dict] = []
    for (provider, external_id), prefs in SITE_PREFERENCES.items():
        campground = campgrounds.get((provider, external_id))
        if campground is None:
            continue
        park_openings = [
            op
            for op in open_rows
            if op.provider == provider
            and op.campground_external_id == external_id
        ]
        sites: list[dict] = []
        for position, token in enumerate(prefs["order"], start=1):
            matches = [
                op
                for op in park_openings
                if site_preference(
                    provider, external_id, op.campsite_name or "", op.campsite_id or ""
                )["rank"]
                == position
            ]
            stays = sorted(
                (
                    {
                        "start_date": op.start_date.isoformat(),
                        "end_date": op.end_date.isoformat(),
                        "nights": op.nights,
                        "booking_url": _booking_url_for_stay(
                            op.booking_url, op.start_date, op.nights
                        ),
                        "rank_score": op.rank_score,
                    }
                    for op in matches
                ),
                key=lambda row: row["start_date"],
            )
            next_night = None
            if not stays:
                row = session.exec(
                    select(Observation)
                    .where(Observation.provider == provider)
                    .where(Observation.campground_external_id == external_id)
                    .where(Observation.status == "available")
                    .where(Observation.night_date >= date.today())
                    .order_by(col(Observation.night_date).asc())
                ).first()
                # Only report a next-free night for this exact site.
                if row is not None and site_preference(
                    provider, external_id, row.campsite_name or "", row.campsite_id or ""
                )["rank"] == position:
                    next_night = {
                        "night": row.night_date.isoformat(),
                        "weekday": row.night_date.strftime("%a"),
                    }
            sites.append(
                {
                    "rank": position,
                    "site": token,
                    "available": bool(stays),
                    "stays": stays[:6],
                    "next_available": next_night,
                }
            )
        parks.append(
            {
                "provider": provider,
                "campground_external_id": external_id,
                "campground_name": campground.campground_name,
                "park_name": campground.park_name,
                "drive_minutes": campground.drive_minutes_from_94041,
                "connection_state": campground.connection_state,
                "summary": prefs["summary"],
                "avoid": list(prefs["avoid"]),
                "sites": sites,
                "available_count": sum(1 for s in sites if s["available"]),
            }
        )

    parks.sort(
        key=lambda p: (
            -p["available_count"],
            p["drive_minutes"] if p["drive_minutes"] is not None else 999,
            p["campground_name"],
        )
    )
    return {
        "parks": parks,
        "total_ranked_sites": sum(len(p["sites"]) for p in parks),
        "available_ranked_sites": sum(p["available_count"] for p in parks),
    }


class OpeningRecheck(BaseModel):
    provider: str
    campground_external_id: str
    campsite_id: str = ""
    campsite_name: str = ""
    start_date: date
    end_date: date


@router.post("/openings/recheck")
async def recheck_opening(
    body: OpeningRecheck,
    session: Session = Depends(get_session),
) -> dict:
    """Re-scan one site's exact nights right now, before the owner books.

    Cancellation inventory turns over fast, so a row that was true at the last
    cycle can be gone. This performs a narrowly scoped live scan and reports
    what the provider says at this moment.
    """
    campground = session.exec(
        select(Campground)
        .where(Campground.provider == body.provider)
        .where(Campground.external_id == body.campground_external_id)
    ).first()
    if campground is None:
        raise HTTPException(404, "campground not found")
    if not may_poll(campground):
        return {
            "checked": False,
            "reason": disabled_reason(body.provider)
            or "live polling is not permitted for this provider",
        }

    nights: list[date] = []
    cursor = body.start_date
    while cursor < body.end_date:
        nights.append(cursor)
        cursor += timedelta(days=1)
    if not nights:
        raise HTTPException(400, "end_date must be after start_date")

    # Ask the provider directly instead of going through the scan
    # coordinator: routine scans hold the global admission lock for many
    # minutes, and an owner standing at the booking page cannot wait for it.
    # This is a handful of requests for one site, still rate-limited by the
    # per-provider politeness gap.
    from backend.app.providers.registry import get_provider

    try:
        result = await get_provider(body.provider).scan(campground, nights)
    except Exception as exc:  # noqa: BLE001
        return {
            "checked": False,
            "reason": f"provider check failed: {type(exc).__name__}",
        }
    if not result.ok:
        return {
            "checked": False,
            "reason": (result.error or "provider did not answer")[:200],
        }

    wanted_site = (body.campsite_id or "").strip().casefold()
    wanted_name = (body.campsite_name or "").strip().casefold()
    nights_open = {
        sn.night_date
        for sn in (result.site_nights or [])
        if sn.status == AvailabilityStatus.AVAILABLE.value
        and (
            (wanted_site and (sn.campsite_id or "").strip().casefold() == wanted_site)
            or (
                wanted_name
                and (sn.campsite_name or "").strip().casefold() == wanted_name
            )
        )
    }
    still_available = all(night in nights_open for night in nights)
    return {
        "checked": True,
        "still_available": still_available,
        "nights_confirmed": len(nights_open & set(nights)),
        "nights_requested": len(nights),
        "checked_at": datetime.utcnow().isoformat() + "Z",
        "detail": (
            "Confirmed open at the provider just now."
            if still_available
            else "The provider no longer shows this site open for every night."
        ),
    }


@router.get("/dispersed")
def dispersed(max_drive_hours: float = 4.5) -> dict:
    """First-come and dispersed camping areas, ranked by campfire freedom.

    These places take no reservations, so there is nothing to monitor for
    cancellations; what matters is the current fire order. Statuses carry a
    verification date and the district phone because an agency order can
    change without notice and a summary page can contradict its own signed
    order.
    """
    from backend.app.core.dispersed_areas import VERIFIED_ON, dispersed_areas

    areas = dispersed_areas(max_drive_hours)
    return {
        "areas": areas,
        "verified_on": VERIFIED_ON,
        "fire_allowed_count": sum(
            1
            for a in areas
            if a["fire_status"] in ("wood_fire_allowed_dispersed", "conditional")
        ),
        "disclaimer": (
            "Planning aid only. A campfire permit never overrides a local "
            "order, and an existing fire ring does not prove a fire is legal "
            "today. Confirm your exact coordinates with the ranger district "
            "before lighting anything."
        ),
    }
