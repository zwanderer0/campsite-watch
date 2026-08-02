"""One in-process admission gate for scheduled, API, and bot-triggered scans."""
from __future__ import annotations

import asyncio
from datetime import date
from typing import Optional

from sqlmodel import Session

from backend.app.models.schemas import ScanRun
from backend.app.services.monitor import run_scan

_scan_lock = asyncio.Lock()


def scan_in_progress() -> bool:
    return _scan_lock.locked()


async def run_coordinated_scan(
    session: Session,
    *,
    only_provider: Optional[str] = None,
    only_campground_id: Optional[int] = None,
    force: bool = False,
    scoped_nights: Optional[list[date]] = None,
) -> Optional[ScanRun]:
    """Run exactly one scan per API process; return ``None`` if one is active."""
    if _scan_lock.locked():
        return None
    async with _scan_lock:
        return await run_scan(
            session,
            only_provider=only_provider,
            only_campground_id=only_campground_id,
            force=force,
            scoped_nights=scoped_nights,
        )
