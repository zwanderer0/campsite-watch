"""Operational readiness for the NAS monitor.

The process is autonomous about its own health: it schedules permitted feeds,
backs off failing providers, records durable receipts, and alerts the owner.
It does not automate CAPTCHA completion, reservations, or portal access that
has not been explicitly enabled as a permitted feed.
"""
from __future__ import annotations

from typing import Any

from backend.app.core.config import get_settings
from backend.app.services.polling_policy import (
    disabled_reason,
    network_polling_enabled,
    permitted_provider_keys,
)
from backend.app.services.scan_coordinator import scan_in_progress
from backend.app.services.telegram import get_telegram


NEVER_BOOK_GUARANTEES = [
    "No reserve, hold, cart, checkout, or payment APIs are called.",
    "A booking link is an owner-operated handoff, never an automated action.",
    "CAPTCHA pages are surfaced as a human action; no solving service is invoked.",
    "Live polling stays off until explicitly enabled for permitted providers.",
]


def automation_status() -> dict[str, Any]:
    """Return a concise, decision-useful NAS readiness contract."""
    settings = get_settings()
    telegram = get_telegram()
    providers = sorted(permitted_provider_keys())
    live_polling = network_polling_enabled()

    blockers: list[str] = []
    warnings: list[str] = []
    if not live_polling:
        blockers.append(
            "No permitted live feed is enabled. Set ENABLE_NETWORK_POLLING=true and "
            "PERMITTED_POLLING_PROVIDERS only after documenting authorization/feed terms."
        )
    if not telegram.configured:
        warnings.append("Telegram is not configured; only local file receipts will be produced.")
    if settings.macos_notify and settings.full_automation:
        warnings.append("Disable MACOS_NOTIFY on the NAS; use Telegram plus the durable file receipt.")

    ready = live_polling and telegram.configured
    return {
        "mode": "permitted_polling" if live_polling else "safe_dashboard_only",
        "ready": ready,
        "scan_in_progress": scan_in_progress(),
        "never_book": True,
        "never_book_guarantees": NEVER_BOOK_GUARANTEES,
        "checks": {
            "network_polling_enabled": settings.enable_network_polling,
            "permitted_polling_providers": providers,
            "telegram_configured": telegram.configured,
            "browser_headless": settings.browser_headless,
            "macos_notify_off_on_nas": not settings.macos_notify,
            "human_verification_only": True,
        },
        "blockers": blockers,
        "warnings": warnings,
        "failure_model": {
            "self_heal": [
                "Only one scan is admitted at a time; duplicate Scheduler/API/bot requests are rejected.",
                "An interrupted scan record is reconciled at startup and before the next run.",
                "Provider failures use exponential backoff; a success emits a RECOVERED alert.",
                "Docker restarts the process and preserves SQLite plus alert receipts on its volume.",
            ],
            "you_must_act": [
                "Complete human verification in the official browser page when a CAPTCHA blocks a source.",
                "Restore permission/configuration when a live provider is intentionally disabled.",
                "Investigate a DOWN alert only if it does not recover on its own.",
            ],
        },
        "loop": {
            "routine_scan_interval_seconds": settings.routine_scan_interval_seconds,
            "active_opening_freshness_seconds": settings.scan_interval_seconds,
            "providers": providers,
            "on_opening": "dedupe → rank → Telegram + durable file receipt → owner books manually",
            "on_connection_down": "backoff → alert → retry → RECOVERED alert",
            "on_human_verification": "Action Needed + Telegram official-link handoff",
            "when_polling_disabled": disabled_reason(),
        },
    }
