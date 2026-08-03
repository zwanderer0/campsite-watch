"""Shared polite HTTP client with per-provider rate limits (parallel-safe)."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

import httpx

from backend.app.core.config import get_settings

# Per-provider last-call timestamp + lock so providers can run in parallel
# without one sleeping inside a global lock blocking everyone else.
_last_call: dict[str, float] = {}
_provider_locks: dict[str, asyncio.Lock] = {}
_meta_lock = asyncio.Lock()

# Set when a provider answers 429. Because these limiters are keyed on our IP,
# a rejection for one campground means every later request for that provider
# has to slow down too, not just the one that was refused.
_cooldown_until: dict[str, float] = {}


async def _lock_for(provider_key: str) -> asyncio.Lock:
    async with _meta_lock:
        if provider_key not in _provider_locks:
            _provider_locks[provider_key] = asyncio.Lock()
        return _provider_locks[provider_key]


# Recreation.gov throttles by IP. A 3s gap alone still drew a 429 on
# 2026-08-03, so pacing is now backed by the retry logic below: the gap keeps
# us under the limiter in the normal case, and the backoff recovers when we
# misjudge it. Other providers keep the global default.
PROVIDER_GAP_OVERRIDES: dict[str, float] = {
    "recreation_gov": 5.0,
}

# 429 means "slow down", not "this campground is broken". Retrying turns a
# throttle into a delay instead of a spurious degraded park on the dashboard.
RETRYABLE_STATUSES = frozenset({429, 503})
MAX_RETRIES = 3
BACKOFF_BASE_SECONDS = 5.0
MAX_BACKOFF_SECONDS = 120.0


def _provider_gap_seconds(provider_key: str, settings) -> float:
    return max(
        settings.min_provider_gap_seconds,
        PROVIDER_GAP_OVERRIDES.get(provider_key, 0.0),
    )


def _retry_delay_seconds(response: httpx.Response, attempt: int) -> float:
    """Prefer the server's own Retry-After; otherwise back off exponentially."""
    raw = response.headers.get("Retry-After")
    if raw:
        try:
            return min(max(float(raw.strip()), 0.0), MAX_BACKOFF_SECONDS)
        except ValueError:
            # Retry-After may be an HTTP-date, which we do not parse; the
            # exponential fallback below is a safe substitute.
            pass
    return min(BACKOFF_BASE_SECONDS * (2**attempt), MAX_BACKOFF_SECONDS)


async def _wait_for_turn(provider_key: str, settings) -> None:
    """Hold until this provider's politeness gap and any cooldown have passed."""
    lock = await _lock_for(provider_key)
    async with lock:
        ready_at = max(
            _last_call.get(provider_key, 0.0)
            + _provider_gap_seconds(provider_key, settings),
            _cooldown_until.get(provider_key, 0.0),
        )
        wait = ready_at - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _last_call[provider_key] = time.monotonic()


async def _apply_cooldown(provider_key: str, delay: float) -> None:
    lock = await _lock_for(provider_key)
    async with lock:
        _cooldown_until[provider_key] = max(
            _cooldown_until.get(provider_key, 0.0),
            time.monotonic() + delay,
        )


async def polite_request(
    method: str,
    url: str,
    *,
    provider_key: str,
    json: Any = None,
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
    timeout: Optional[float] = None,
) -> httpx.Response:
    settings = get_settings()

    base_headers = {
        "User-Agent": settings.user_agent,
        "Accept": "application/json, text/html, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if headers:
        base_headers.update(headers)

    attempt = 0
    while True:
        await _wait_for_turn(provider_key, settings)

        # Request runs outside the rate lock so other providers aren't blocked
        # while this one waits on the network.
        async with httpx.AsyncClient(
            timeout=timeout or settings.request_timeout_seconds,
            follow_redirects=True,
            headers=base_headers,
        ) as client:
            response = await client.request(method, url, json=json, params=params)

        if response.status_code not in RETRYABLE_STATUSES or attempt >= MAX_RETRIES:
            return response

        await _apply_cooldown(provider_key, _retry_delay_seconds(response, attempt))
        attempt += 1
