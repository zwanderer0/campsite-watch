"""Decision-first API projection for the primary dashboard."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

from sqlmodel import Session, col, select

from backend.app.core.config import get_settings
from backend.app.models.schemas import (
    AvailabilityEpisode,
    Campground,
    CoverageMode,
    HumanAction,
    Opening,
    Preferences,
    ReleaseCandidate,
    ScheduledCheck,
)
from backend.app.services.human_actions import (
    ACTIVE_STATUSES,
    PRIVATE_INVENTORY_CHECK_ACTION_TYPE,
    is_private_inventory_check_action,
    private_inventory_check_url,
)
from backend.app.services.polling_policy import may_poll, network_polling_enabled
from backend.app.services.scan_coordinator import scan_in_progress


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _freshness_seconds(campground: Optional[Campground]) -> int:
    settings = get_settings()
    attrs = (campground.attributes if campground else None) or {}
    configured = attrs.get("expected_cadence_seconds")
    try:
        # An already-open site needs a tighter trust window than the quiet
        # background cadence. `scan_interval_seconds` is the active-opening
        # verification SLA; campground metadata can override it.
        cadence = int(configured) if configured is not None else int(settings.scan_interval_seconds)
    except (TypeError, ValueError):
        cadence = int(settings.scan_interval_seconds)
    return max(120, cadence * 2)


def _split_match_reason(reason: str) -> tuple[list[str], list[str]]:
    positives: list[str] = []
    tradeoffs: list[str] = []
    for item in (part.strip() for part in (reason or "").split(";")):
        if not item:
            continue
        if "(-" in item or any(
            marker in item.lower()
            for marker in ("no saturday", "exceeds", "less preferred", "lower")
        ):
            tradeoffs.append(item)
        else:
            positives.append(item)
    return positives, tradeoffs


def _tent_suitable(attrs: dict[str, Any]) -> Optional[bool]:
    blob = " ".join(
        str(attrs.get(key) or "")
        for key in ("unit_type", "campsite_type", "name", "facility_name")
    ).lower()
    if any(value in blob for value in ("rv only", "cabin", "yurt", "equestrian", "horse")):
        return False
    if any(value in blob for value in ("tent", "standard", "family", "group")):
        return True
    return None


def _match_level(score: float) -> str:
    if score >= 70:
        return "Excellent"
    if score >= 40:
        return "Good"
    return "Possible"


def _opening_summary(
    session: Session,
    opening: Opening,
    episode: AvailabilityEpisode,
    campground: Optional[Campground],
    *,
    now: datetime,
) -> dict[str, Any]:
    # Local import avoids coupling monitor startup to this read projection.
    from backend.app.services.monitor import opening_to_out

    enriched = opening_to_out(session, opening)
    attrs = opening.site_attributes or {}
    reasons, tradeoffs = _split_match_reason(opening.rank_reason)
    freshness = _freshness_seconds(campground)
    overdue = (now - opening.last_seen_at).total_seconds() > freshness
    return {
        "opening_id": opening.id,
        "episode_number": episode.episode_number,
        "fingerprint": opening.fingerprint,
        "provider": opening.provider,
        "park_name": opening.park_name,
        "campground_name": opening.campground_name,
        "campsite_id": opening.campsite_id,
        "campsite_name": opening.campsite_name or opening.campsite_id,
        "start_date": opening.start_date.isoformat(),
        "end_date": opening.end_date.isoformat(),
        "nights": opening.nights,
        "booking_url": enriched.get("booking_url") or opening.booking_url,
        "link_quality": enriched.get("link_quality") or "unknown",
        "match_level": _match_level(float(opening.rank_score or 0)),
        "match_reasons": reasons,
        "tradeoffs": tradeoffs,
        "drive_minutes": (
            campground.drive_minutes_from_94041 if campground else None
        ),
        "tent_suitable": _tent_suitable(attrs),
        "fire_ring": enriched.get("has_fire_ring"),
        "access_type": enriched.get("access"),
        "detected_at": _iso(episode.opened_at),
        "last_verified_at": _iso(opening.last_seen_at),
        "verification_overdue": overdue,
        "rank_score": opening.rank_score,
        "stay_label": enriched.get("stay_label"),
        "day_labels": enriched.get("day_labels") or [],
    }


def _human_action_summary(
    action: Optional[HumanAction],
    campground: Optional[Campground],
    *,
    action_type: Optional[str] = None,
    action_url: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    if not action:
        return None
    projected_action_type = action_type or action.action_type
    return {
        "id": action.id,
        "campground_id": campground.id if campground else None,
        "provider": action.provider,
        "park_name": (
            campground.park_name if campground else action.campground_name
        ),
        "campground_external_id": action.campground_external_id,
        "campground_name": action.campground_name,
        "kind": projected_action_type,
        "action_type": projected_action_type,
        "status": action.status,
        "title": action.title,
        "detail": action.detail,
        "action_url": action_url if action_url is not None else action.action_url,
        # Always advertise the live browser view so the owner can reach it
        # before pressing "Open normal Chrome" — the window may already be
        # open from a previous attempt or from the scanner.
        "live_view_url": get_settings().dashboard_novnc_url or None,
        "created_at": _iso(action.started_at),
        "started_at": _iso(action.started_at),
        "completed_at": _iso(action.completed_at),
        "verified_at": _iso(action.verified_at),
        "verification_error": action.verification_error,
    }


def _official_alert_setup_url(campground: Campground) -> str:
    """Return the most specific official setup page available for this park."""
    if campground.provider == "reserve_america":
        from backend.app.services.reserveamerica_links import (
            reserveamerica_overview_url,
        )

        return reserveamerica_overview_url(campground)
    return campground.booking_url


def _official_alert_action(campground: Campground) -> dict[str, Any]:
    """Project one unresolved, explicitly recordable provider-alert setup."""
    return {
        "id": f"official-alert:{campground.id}",
        "campground_id": campground.id,
        "provider": campground.provider,
        "park_name": campground.park_name,
        "campground_external_id": campground.external_id,
        "campground_name": campground.campground_name,
        "kind": "official_alert_setup",
        "action_type": "official_alert_setup",
        "status": "pending",
        "title": f"Set up the official alert for {campground.campground_name}",
        "detail": (
            "Open the provider page, configure the alert for your dates, "
            "then run Check ReserveAmerica now. This task clears only after "
            "the watcher verifies the provider account page."
        ),
        "action_url": _official_alert_setup_url(campground),
        "created_at": None,
        "started_at": None,
        "completed_at": None,
        "verified_at": None,
        "verification_error": None,
    }


def _release_summary(
    candidate: Optional[ReleaseCandidate],
) -> Optional[dict[str, Any]]:
    if not candidate:
        return None
    return {
        "id": candidate.id,
        "provider": candidate.provider,
        "park_name": candidate.park_name,
        "campground_name": candidate.campground_name,
        "campsite_id": candidate.campsite_id,
        "campsite_name": candidate.campsite_name or candidate.campsite_id,
        "start_date": candidate.start_date.isoformat(),
        "end_date": candidate.end_date.isoformat(),
        "status": candidate.status,
        "expected_release_at": _iso(candidate.expected_release_at),
        "detected_at": _iso(candidate.detected_at),
        "booking_url": candidate.booking_url,
        "evidence": candidate.evidence,
    }


def command_center_snapshot(session: Session) -> dict[str, Any]:
    settings = get_settings()
    now = datetime.utcnow()
    polling = network_polling_enabled()
    campgrounds = list(session.exec(select(Campground)).all())
    campground_by_key = {
        (row.provider, row.external_id): row for row in campgrounds
    }
    active_actions = list(
        session.exec(
            select(HumanAction)
            .where(HumanAction.status.in_(ACTIVE_STATUSES))
            .order_by(col(HumanAction.started_at).desc())
        ).all()
    )
    private_action_rows: list[tuple[HumanAction, Optional[Campground]]] = []
    blocking_action_rows: list[tuple[HumanAction, Optional[Campground]]] = []
    for action in active_actions:
        campground = campground_by_key.get(
            (action.provider, action.campground_external_id)
        )
        target = (
            private_action_rows
            if is_private_inventory_check_action(session, action, campground)
            else blocking_action_rows
        )
        target.append((action, campground))

    active_action = blocking_action_rows[0][0] if blocking_action_rows else None
    actions = [
        summary
        for action, campground in blocking_action_rows
        if (
            summary := _human_action_summary(
                action,
                campground,
            )
        )
        is not None
    ]
    private_checks = [
        summary
        for action, campground in private_action_rows
        if (
            summary := _human_action_summary(
                action,
                campground,
                action_type=PRIVATE_INVENTORY_CHECK_ACTION_TYPE,
                action_url=(
                    private_inventory_check_url(
                        campground,
                        action.action_url,
                    )
                    if campground
                    else action.action_url
                ),
            )
        )
        is not None
    ]
    actions.extend(
        _official_alert_action(campground)
        for campground in sorted(
            campgrounds,
            key=lambda row: (
                row.park_name.lower(),
                row.campground_name.lower(),
                row.id or 0,
            ),
        )
        if (
            campground.enabled
            and campground.id is not None
            # A verified live inventory watcher is the primary signal. An
            # optional provider-side notification must not remain as a
            # blocking owner task once this park is actively polled.
            and not may_poll(campground)
            and campground.coverage_mode == CoverageMode.OFFICIAL_ALERTS.value
            and campground.official_alert_supported
            and not campground.official_alert_configured
        )
    )
    monitored = [row for row in campgrounds if row.enabled and may_poll(row)]
    last_success = max(
        (row.last_success_at for row in monitored if row.last_success_at),
        default=None,
    )
    next_job = (
        session.exec(
            select(ScheduledCheck)
            .where(ScheduledCheck.status == "pending")
            .order_by(col(ScheduledCheck.due_at).asc())
        ).first()
        if polling
        else None
    )
    if next_job:
        next_check_at = next_job.due_at
        cadence_mode = next_job.cadence_mode
    elif polling and last_success:
        next_check_at = last_success + timedelta(
            seconds=settings.routine_scan_interval_seconds
        )
        cadence_mode = "routine"
    else:
        next_check_at = None
        cadence_mode = "polling_disabled" if not polling else "routine"

    any_down = any(
        row.connection_state in {"down", "degraded"} for row in monitored
    )
    freshest_limit = max(120, int(settings.routine_scan_interval_seconds) * 2)
    stale = (
        not last_success
        or (now - last_success).total_seconds() > freshest_limit
    )
    if scan_in_progress():
        state, label = "working", "Watcher checking now"
        detail = "A permitted inventory check is currently running."
    elif not polling:
        state, label = "dashboard_only", "Watcher not polling"
        detail = "Saved browsing remains available; no permitted live feed is enabled."
    elif any_down:
        state, label = "degraded", "Watcher needs attention"
        detail = "At least one permitted source is degraded or down."
    elif stale:
        state, label = "stale", "Watcher verification overdue"
        detail = "No permitted source has verified inventory within its expected cadence."
    else:
        state, label = "healthy", "Watcher working"
        detail = "Permitted sources are checking on schedule."

    episodes = list(
        session.exec(
            select(AvailabilityEpisode).where(
                AvailabilityEpisode.state == "open"
            )
        ).all()
    )
    episode_by_fp = {episode.opening_fingerprint: episode for episode in episodes}
    eligible: list[tuple[Opening, AvailabilityEpisode, Campground]] = []
    if polling:
        openings = list(
            session.exec(
                select(Opening)
                .where(Opening.is_available == True)  # noqa: E712
                .where(Opening.dismissed == False)  # noqa: E712
                .where(Opening.live_verified == True)  # noqa: E712
                .order_by(col(Opening.rank_score).desc(), col(Opening.start_date).asc())
            ).all()
        )
        for opening in openings:
            episode = episode_by_fp.get(opening.fingerprint)
            campground = campground_by_key.get(
                (opening.provider, opening.campground_external_id)
            )
            if not episode or not campground or not may_poll(campground):
                continue
            eligible.append((opening, episode, campground))

    primary = (
        _opening_summary(
            session,
            eligible[0][0],
            eligible[0][1],
            eligible[0][2],
            now=now,
        )
        if eligible
        else None
    )
    release = session.exec(
        select(ReleaseCandidate)
        .where(ReleaseCandidate.status == "pending")
        .order_by(col(ReleaseCandidate.expected_release_at).asc())
    ).first()
    telegram_ready = bool(
        settings.telegram_enabled
        and settings.telegram_bot_token
        and settings.telegram_chat_id
    )
    return {
        "watcher": {
            "state": state,
            "label": label,
            "last_success_at": _iso(last_success),
            "next_check_at": _iso(next_check_at),
            "cadence_mode": cadence_mode,
            "telegram_ready": telegram_ready,
            "detail": detail,
        },
        "primary_opening": primary,
        "other_match_count": max(0, len(eligible) - 1),
        "release_candidate": _release_summary(release),
        "actions": actions,
        "action_count": len(actions),
        "private_checks": private_checks,
        "private_check_count": len(private_checks),
        "human_action": _human_action_summary(
            active_action,
            campground_by_key.get(
                (
                    active_action.provider,
                    active_action.campground_external_id,
                )
            )
            if active_action
            else None,
        ),
    }
