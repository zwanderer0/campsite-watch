"""Explicit guardrail for live provider polling.

The monitor can always present saved data, local receipts, health, and the
human-action queue.  Network polling is a separate, opt-in capability and is
never inferred from stored credentials or a booking account.
"""
from __future__ import annotations

from backend.app.core.config import get_settings
from backend.app.models.schemas import Campground, CoverageMode

# Providers whose inventory sits behind a human-verification gate that the
# owner has NOT arranged a lawful automated path for. Santa Clara's camping
# search was verified public on 2026-07-28 (no login, no CAPTCHA). San Mateo
# (Itinio) is CAPTCHA-gated, but the owner personally solves the CAPTCHA via
# the native Chrome handoff and the scanner then reuses that owner-solved
# session; when the wall returns, scans truthfully fail and re-raise the
# human action instead of ever bypassing the challenge.
HUMAN_ONLY_PROVIDERS: set[str] = set()


def permitted_provider_keys() -> set[str]:
    settings = get_settings()
    return {
        value.strip().lower()
        for value in (settings.permitted_polling_providers or "").split(",")
        if value.strip()
    }


def permitted_campground_ids() -> set[str]:
    settings = get_settings()
    return {
        value.strip()
        for value in (settings.permitted_polling_campgrounds or "").split(",")
        if value.strip()
    }


def network_polling_enabled() -> bool:
    settings = get_settings()
    return bool(settings.enable_network_polling and permitted_provider_keys())


def may_poll(campground: Campground) -> bool:
    """Whether this configured campground may make a live provider request."""
    allowed_campgrounds = permitted_campground_ids()
    attrs = campground.attributes or {}
    official_alert_only = (
        campground.coverage_mode == CoverageMode.OFFICIAL_ALERTS.value
        and not bool(attrs.get("permit_recurring_poll"))
    )
    return (
        campground.provider.lower() not in HUMAN_ONLY_PROVIDERS
        and not official_alert_only
        and network_polling_enabled()
        and campground.provider.lower() in permitted_provider_keys()
        and (
            not allowed_campgrounds
            or campground.external_id in allowed_campgrounds
        )
    )


def disabled_reason(provider: str | None = None) -> str:
    settings = get_settings()
    if provider and provider.lower() in HUMAN_ONLY_PROVIDERS:
        return f"{provider} requires human verification and is not an automated polling source"
    if not settings.enable_network_polling:
        return "network polling is disabled (ENABLE_NETWORK_POLLING=false)"
    allowed = permitted_provider_keys()
    if provider and provider.lower() not in allowed:
        return f"{provider} is not listed in PERMITTED_POLLING_PROVIDERS"
    if not allowed:
        return "no providers are listed in PERMITTED_POLLING_PROVIDERS"
    if permitted_campground_ids():
        return "campground is not listed in PERMITTED_POLLING_CAMPGROUNDS"
    return "network polling is not permitted for this provider"
