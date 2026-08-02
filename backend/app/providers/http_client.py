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


async def _lock_for(provider_key: str) -> asyncio.Lock:
    async with _meta_lock:
        if provider_key not in _provider_locks:
            _provider_locks[provider_key] = asyncio.Lock()
        return _provider_locks[provider_key]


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
    lock = await _lock_for(provider_key)
    async with lock:
        last = _last_call.get(provider_key, 0.0)
        gap = settings.min_provider_gap_seconds - (time.monotonic() - last)
        if gap > 0:
            await asyncio.sleep(gap)
        _last_call[provider_key] = time.monotonic()

    base_headers = {
        "User-Agent": settings.user_agent,
        "Accept": "application/json, text/html, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if headers:
        base_headers.update(headers)

    # Request runs outside the rate lock so other providers aren't blocked
    # while this one waits on the network.
    async with httpx.AsyncClient(
        timeout=timeout or settings.request_timeout_seconds,
        follow_redirects=True,
        headers=base_headers,
    ) as client:
        return await client.request(method, url, json=json, params=params)
