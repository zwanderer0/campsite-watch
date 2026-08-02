"""Truthful human-action lifecycle for CAPTCHA/login handoffs."""
from __future__ import annotations

from datetime import datetime
from typing import Optional
from urllib.parse import urlencode, urlparse

from sqlmodel import Session, col, select

from backend.app.core.config import get_settings
from backend.app.models.schemas import Campground, HumanAction, HumanActionStart
from backend.app.providers.base import ScanResult
from backend.app.services.action_tokens import issue_action_token
from backend.app.services.polling_policy import may_poll

ACTIVE_STATUSES = {"pending", "awaiting_verification"}
PRIVATE_INVENTORY_CHECK_ACTION_TYPE = "private_inventory_check"
MANUAL_COUNTY_PROVIDERS = {"san_mateo", "santa_clara"}
SANTA_CLARA_PRIVATE_INVENTORY_URL = (
    "https://gooutsideandplay.org/reservation/camping/"
)
_PRIVATE_CHECK_DETAIL_MARKERS = (
    "inspect availability yourself",
    "does not enable automatic inventory or telegram alerts",
)


def _manual_county_campground(campground: Optional[Campground]) -> bool:
    return bool(
        campground
        and campground.provider in MANUAL_COUNTY_PROVIDERS
        and not may_poll(campground)
    )


def _legacy_private_inventory_check_fields(
    *,
    action_type: str,
    title: str,
    detail: str,
    campground: Optional[Campground],
) -> bool:
    """Recognize the old dashboard-created county browsing handoff.

    Provider-generated CAPTCHA actions also use ``human_verification``. Require
    the exact owner-check title plus both distinctive UI detail markers so a
    real provider failure never becomes non-blocking by accident.
    """
    if action_type != "human_verification" or not _manual_county_campground(
        campground
    ):
        return False
    expected_title = f"check {campground.campground_name}".strip().casefold()
    normalized_detail = " ".join((detail or "").split()).casefold()
    return (
        (title or "").strip().casefold() == expected_title
        and all(marker in normalized_detail for marker in _PRIVATE_CHECK_DETAIL_MARKERS)
    )


def is_private_inventory_check_action(
    session: Session,
    action: HumanAction,
    campground: Optional[Campground] = None,
) -> bool:
    """Whether an active row is owner-requested browsing, not a blocker."""
    if action.action_type == PRIVATE_INVENTORY_CHECK_ACTION_TYPE:
        return True
    if campground is None:
        campground = session.exec(
            select(Campground)
            .where(Campground.provider == action.provider)
            .where(Campground.external_id == action.campground_external_id)
        ).first()
    return _legacy_private_inventory_check_fields(
        action_type=action.action_type,
        title=action.title,
        detail=action.detail,
        campground=campground,
    )


def private_inventory_check_url(
    campground: Campground,
    requested_url: str = "",
) -> str:
    """Return the exact owner-facing manual inventory page."""
    if campground.provider == "santa_clara":
        return SANTA_CLARA_PRIVATE_INVENTORY_URL
    return requested_url or campground.booking_url


def dashboard_action_url(action_id: str, token: str) -> str:
    """Build a tokenized link to the private dashboard, never to a solver."""
    base = (get_settings().dashboard_base_url or "").strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    query = urlencode({"verify_action": action_id, "token": token})
    return f"{base}/?{query}"


def enqueue_human_action_notification(
    session: Session,
    action: HumanAction,
) -> None:
    """Queue exactly one Telegram handoff for this action when configured."""
    if is_private_inventory_check_action(session, action):
        # This is a browsing session the owner explicitly requested, not a
        # watcher failure. It must not create a HUMAN ACTION NEEDED alert.
        return
    settings = get_settings()
    if not (
        settings.telegram_enabled
        and settings.telegram_bot_token
        and settings.telegram_chat_id
    ):
        return

    from backend.app.services.notification_outbox import enqueue_notification

    token = issue_action_token(action.id)
    private_url = dashboard_action_url(action.id, token)
    if not private_url:
        return
    enqueue_notification(
        session,
        idempotency_key=f"human-action:{action.id}:telegram:v1",
        channel="telegram",
        kind="human_verification_required",
        payload={
            "chat_id": settings.telegram_chat_id,
            "text": (
                "HUMAN ACTION NEEDED\n\n"
                f"{action.title}\n"
                f"{action.campground_name or action.provider}\n\n"
                "Open the private dashboard and complete the provider's check yourself. "
                "The watcher stays in Action Needed until an independent permitted "
                "monitor check succeeds."
            ),
            "action_url": private_url,
            "action_label": "Open private verification",
            "disable_preview": True,
        },
    )


def ensure_human_action(
    session: Session,
    *,
    provider: str,
    campground_external_id: str,
    campground_name: str,
    action_type: str = "human_verification",
    title: str = "Human verification required",
    detail: str = "",
    action_url: str = "",
) -> HumanAction:
    """Return the active handoff or start one; never changes connection health."""
    existing = session.exec(
        select(HumanAction)
        .where(HumanAction.provider == provider)
        .where(HumanAction.campground_external_id == campground_external_id)
        .where(HumanAction.action_type == action_type)
        .where(HumanAction.status.in_(ACTIVE_STATUSES))
        .order_by(col(HumanAction.started_at).desc())
    ).first()
    now = datetime.utcnow()
    if existing:
        if detail:
            existing.detail = detail
        if action_url:
            existing.action_url = action_url
        existing.updated_at = now
        session.add(existing)
        enqueue_human_action_notification(session, existing)
        session.commit()
        session.refresh(existing)
        return existing

    action = HumanAction(
        provider=provider,
        campground_external_id=campground_external_id,
        campground_name=campground_name,
        action_type=action_type,
        status="pending",
        title=title,
        detail=detail,
        action_url=action_url,
        started_at=now,
        updated_at=now,
    )
    session.add(action)
    enqueue_human_action_notification(session, action)
    session.commit()
    session.refresh(action)
    return action


def start_human_action(session: Session, body: HumanActionStart) -> HumanAction:
    campground = session.exec(
        select(Campground)
        .where(Campground.provider == body.provider)
        .where(Campground.external_id == body.campground_external_id)
    ).first()
    requested_private_check = (
        body.action_type == PRIVATE_INVENTORY_CHECK_ACTION_TYPE
        or _legacy_private_inventory_check_fields(
            action_type=body.action_type,
            title=body.title,
            detail=body.detail,
            campground=campground,
        )
    )
    if requested_private_check:
        # Reuse an active legacy UI-created row instead of creating a second
        # action merely because the new API uses a more truthful action_type.
        candidates = list(
            session.exec(
                select(HumanAction)
                .where(HumanAction.provider == body.provider)
                .where(
                    HumanAction.campground_external_id
                    == body.campground_external_id
                )
                .where(HumanAction.status.in_(ACTIVE_STATUSES))
                .order_by(col(HumanAction.started_at).desc())
            ).all()
        )
        existing = next(
            (
                candidate
                for candidate in candidates
                if is_private_inventory_check_action(
                    session,
                    candidate,
                    campground,
                )
            ),
            None,
        )
        action_url = (
            private_inventory_check_url(campground, body.action_url)
            if campground
            else body.action_url
        )
        if existing:
            existing.title = body.title or existing.title
            existing.detail = body.detail or existing.detail
            existing.action_url = action_url or existing.action_url
            existing.updated_at = datetime.utcnow()
            session.add(existing)
            session.commit()
            session.refresh(existing)
            return existing
        return ensure_human_action(
            session,
            provider=body.provider,
            campground_external_id=body.campground_external_id,
            campground_name=body.campground_name,
            action_type=PRIVATE_INVENTORY_CHECK_ACTION_TYPE,
            title=body.title,
            detail=body.detail,
            action_url=action_url,
        )
    return ensure_human_action(
        session,
        provider=body.provider,
        campground_external_id=body.campground_external_id,
        campground_name=body.campground_name,
        action_type=body.action_type,
        title=body.title,
        detail=body.detail,
        action_url=body.action_url,
    )


def complete_human_action(
    session: Session,
    action_id: str,
    *,
    detail: Optional[str] = None,
) -> HumanAction:
    """Finish manual browsing or wait for independent blocker verification."""
    action = session.get(HumanAction, action_id)
    if not action:
        raise KeyError(action_id)
    now = datetime.utcnow()
    if action.status != "verified":
        private_check = is_private_inventory_check_action(session, action)
        action.status = "verified" if private_check else "awaiting_verification"
        action.completed_at = action.completed_at or now
        action.verified_at = now if private_check else None
        if detail:
            action.detail = detail
        action.updated_at = now
        action.verification_error = None
        session.add(action)
        session.commit()
        session.refresh(action)
    return action


def apply_scan_verification(
    session: Session,
    campground: Campground,
    result: ScanResult,
) -> list[HumanAction]:
    """Resolve active actions only when the source itself verifies recovery."""
    actions = list(
        session.exec(
            select(HumanAction)
            .where(HumanAction.provider == campground.provider)
            .where(HumanAction.campground_external_id == campground.external_id)
            .where(HumanAction.status.in_(ACTIVE_STATUSES))
        ).all()
    )
    if not actions:
        return []

    blob = f"{result.error or ''} {result.notes or ''}".lower()
    still_blocked = any(
        marker in blob
        for marker in (
            "captcha_unsolved",
            "captcha_solver_not_configured",
            "human verification detected",
            "still on waf",
            "waf reappeared",
        )
    )
    now = result.scanned_at or datetime.utcnow()
    for action in actions:
        # A reachable page or successful public inventory request is not proof
        # that the watcher's private browser is authenticated. Sign-in actions
        # are resolved only by provider-auth validation.
        if action.action_type == "sign_in":
            continue
        if result.ok and not still_blocked:
            action.status = "verified"
            action.verified_at = now
            action.verification_error = None
        elif action.status == "awaiting_verification":
            action.verification_error = (
                result.error or "Provider verification has not succeeded yet."
            )[:2000]
        action.updated_at = now
        session.add(action)
    session.commit()
    return actions


def apply_auth_verification(
    session: Session,
    provider: str,
    result: dict,
) -> list[HumanAction]:
    """Resolve sign-in handoffs only after a fresh positive account check."""
    actions = list(
        session.exec(
            select(HumanAction)
            .where(HumanAction.provider == provider)
            .where(HumanAction.action_type == "sign_in")
            .where(HumanAction.status.in_(ACTIVE_STATUSES))
        ).all()
    )
    if not actions:
        return []
    now = datetime.utcnow()
    ok = bool(result.get("ok"))
    detail = str(result.get("detail") or "Sign-in verification did not succeed.")
    for action in actions:
        if ok:
            action.status = "verified"
            action.verified_at = now
            action.verification_error = None
        elif action.status == "awaiting_verification":
            action.verification_error = detail[:2000]
        action.updated_at = now
        session.add(action)
    session.commit()
    return actions


def latest_active_human_action(session: Session) -> Optional[HumanAction]:
    return session.exec(
        select(HumanAction)
        .where(HumanAction.status.in_(ACTIVE_STATUSES))
        .order_by(col(HumanAction.started_at).desc())
    ).first()
