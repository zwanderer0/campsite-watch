"""Evidence-backed ReserveAmerica availability-notification verification.

This service checks the owner's authenticated ``Availability Notifications``
page only when explicitly requested.  It does not create alerts, enumerate
inventory, solve a CAPTCHA, or book anything.  Raw page HTML and account
credentials are never persisted.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable, Iterable

from sqlmodel import Session, select

from backend.app.core.config import get_settings
from backend.app.models.schemas import Campground, HumanAction
from backend.app.services.browser_session import _session_path, _write_private_json
from backend.app.services.human_actions import ACTIVE_STATUSES, ensure_human_action

NOTIFICATIONS_URL = (
    "https://www.reserveamerica.com/explore/my-account/notifications"
)
SIGN_IN_URL = "https://www.reserveamerica.com/signin"


class ReserveAmericaVerificationError(RuntimeError):
    """A safe, owner-actionable browser-verification failure."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class NotificationEvidence:
    facility_name: str
    status: str
    arrival_label: str
    nights: int
    notification_key: str


def _normalized_facility(value: str) -> str:
    value = re.sub(r",\s*CA\s*$", "", str(value or ""), flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def parse_notification_cards(
    raw_cards: Iterable[dict[str, Any]],
) -> list[NotificationEvidence]:
    """Validate sanitized DOM records and discard unrelated page rows."""

    evidence: list[NotificationEvidence] = []
    seen: set[tuple[str, str, str, int, str]] = set()
    for card in raw_cards:
        facility = " ".join(str(card.get("facility") or "").split())[:200]
        status = " ".join(str(card.get("status") or "").split()).lower()[:40]
        arrival = " ".join(str(card.get("arrival") or "").split())[:80]
        nights_text = str(card.get("nights") or "")
        notification_key = re.sub(
            r"[^a-zA-Z0-9_-]+",
            "",
            str(card.get("notification_key") or ""),
        )[:120]
        nights_match = re.search(r"\b(\d+)\s+Night", nights_text, re.IGNORECASE)
        if (
            not facility
            or status not in {"available", "unavailable"}
            or not arrival
            or not nights_match
        ):
            continue
        nights = int(nights_match.group(1))
        if nights < 1 or nights > 30:
            continue
        key = (facility.lower(), status, arrival.lower(), nights, notification_key)
        if key in seen:
            continue
        seen.add(key)
        evidence.append(
            NotificationEvidence(
                facility_name=facility,
                status=status,
                arrival_label=arrival,
                nights=nights,
                notification_key=notification_key,
            )
        )
    return evidence


async def collect_notification_cards() -> list[dict[str, Any]]:
    """Read sanitized notification-card fields from a saved owner session."""

    session_path = _session_path("auth_reserve_america")
    if not session_path.exists():
        raise ReserveAmericaVerificationError(
            "sign_in_required",
            "The monitor has no saved ReserveAmerica session.",
        )
    try:
        storage = json.loads(session_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ReserveAmericaVerificationError(
            "sign_in_required",
            "The saved ReserveAmerica session could not be loaded.",
        ) from exc

    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise ReserveAmericaVerificationError(
            "browser_unavailable",
            "Playwright is not installed.",
        ) from exc

    settings = get_settings()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=settings.reserveamerica_browser_headless
        )
        try:
            context = await browser.new_context(
                storage_state=storage,
                viewport={"width": 1280, "height": 900},
                locale="en-US",
            )
            page = await context.new_page()
            response = await page.goto(
                NOTIFICATIONS_URL,
                wait_until="domcontentloaded",
                timeout=90_000,
            )
            await page.wait_for_timeout(4_000)
            if response is not None and response.status == 403:
                raise ReserveAmericaVerificationError(
                    "browser_blocked",
                    "ReserveAmerica blocked this browser session.",
                )
            if "/signin" in page.url.lower():
                raise ReserveAmericaVerificationError(
                    "sign_in_required",
                    "The ReserveAmerica session has expired.",
                )
            sign_out = page.get_by_text("Sign Out", exact=True)
            heading = page.get_by_text("Availability Notifications", exact=True)
            if await sign_out.count() < 1 or await heading.count() < 1:
                raise ReserveAmericaVerificationError(
                    "verification_failed",
                    "The account page did not prove a signed-in notification session.",
                )

            cards = await page.locator("main").evaluate(
                """
                root => [...root.querySelectorAll(".default-header")]
                  .map(name => {
                    const facility = (name.textContent || "").trim();
                    const row = name.closest(".row");
                    if (!row || !facility || !/,\\s*CA\\s*$/i.test(facility)) return null;
                    const status = (
                      row.querySelector(".notification-bubble")?.textContent || ""
                    ).trim();
                    const details = [...row.querySelectorAll(".blue-dark-text")]
                      .map(node => (node.textContent || "").trim())
                      .filter(Boolean);
                    const panel = row.querySelector('[id^="notification-"]');
                    return {
                      facility,
                      status,
                      arrival: details.find(value => /\\b\\d{4}\\b/.test(value)) || "",
                      nights: details.find(value => /Night/i.test(value)) || "",
                      notification_key: panel?.id || "",
                    };
                  })
                  .filter(Boolean)
                """
            )
            state = await context.storage_state()
            _write_private_json(session_path, state)
            return list(cards or [])
        finally:
            await browser.close()


def _aliases(campground: Campground) -> set[str]:
    attrs = campground.attributes or {}
    values = [
        campground.campground_name,
        attrs.get("ra_query"),
        *(attrs.get("ra_alert_names") or []),
    ]
    return {
        normalized
        for value in values
        if (normalized := _normalized_facility(str(value or "")))
    }


def apply_notification_evidence(
    session: Session,
    evidence: list[NotificationEvidence],
    *,
    checked_at: datetime | None = None,
) -> dict[str, Any]:
    """Persist only exact park matches; clear stale self-asserted booleans."""

    checked_at = checked_at or datetime.utcnow()
    campgrounds = list(
        session.exec(
            select(Campground).where(Campground.provider == "reserve_america")
        ).all()
    )
    result_rows: list[dict[str, Any]] = []
    for campground in campgrounds:
        aliases = _aliases(campground)
        matches = [
            item
            for item in evidence
            if _normalized_facility(item.facility_name) in aliases
        ]
        campground.official_alert_last_checked_at = checked_at
        campground.official_alert_match_count = len(matches)
        campground.official_alert_configured = bool(matches)
        campground.official_alert_verified_at = checked_at if matches else None
        session.add(campground)
        result_rows.append(
            {
                "campground_id": campground.id,
                "external_id": campground.external_id,
                "campground_name": campground.campground_name,
                "verified": bool(matches),
                "match_count": len(matches),
                "availability_signals": sum(
                    item.status == "available" for item in matches
                ),
            }
        )

    # A successful account read independently resolves any prior sign-in handoff.
    actions = list(
        session.exec(
            select(HumanAction)
            .where(HumanAction.provider == "reserve_america")
            .where(HumanAction.action_type == "sign_in")
            .where(HumanAction.status.in_(ACTIVE_STATUSES))
        ).all()
    )
    for action in actions:
        action.status = "verified"
        action.verified_at = checked_at
        action.updated_at = checked_at
        action.verification_error = None
        session.add(action)
    session.commit()
    return {
        "ok": True,
        "checked_at": checked_at.isoformat() + "Z",
        "notification_count": len(evidence),
        "parks": result_rows,
    }


async def verify_reserveamerica_alerts(
    session: Session,
    *,
    collector: Callable[[], Awaitable[list[dict[str, Any]]]] = collect_notification_cards,
) -> dict[str, Any]:
    """Collect and apply provider-account evidence, or create one sign-in action."""

    try:
        raw_cards = await collector()
        evidence = parse_notification_cards(raw_cards)
        return apply_notification_evidence(session, evidence)
    except ReserveAmericaVerificationError as exc:
        campground = session.exec(
            select(Campground)
            .where(Campground.provider == "reserve_america")
            .order_by(Campground.id)
        ).first()
        if campground is not None:
            action = ensure_human_action(
                session,
                provider="reserve_america",
                campground_external_id=campground.external_id,
                campground_name="ReserveAmerica account",
                action_type="sign_in",
                title="Sign in to ReserveAmerica",
                detail=(
                    f"{exc.detail} Use the monitor's private browser; "
                    "the action clears only after a fresh account-page check succeeds."
                ),
                action_url=SIGN_IN_URL,
            )
            action_id = action.id
        else:
            action_id = None
        return {
            "ok": False,
            "code": exc.code,
            "detail": exc.detail,
            "requires_human": exc.code
            in {"sign_in_required", "browser_blocked", "verification_failed"},
            "human_action_id": action_id,
        }
