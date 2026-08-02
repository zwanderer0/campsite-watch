"""Scheduler-freshness watchdog.

The Docker healthcheck can only see that HTTP answers; a wedged event loop
job or a silently dead scheduler still serves 200s forever. The scheduler
therefore writes a heartbeat marker every minute, and an independent
watchdog task kills the whole process when that heartbeat goes stale —
`restart: unless-stopped` then brings up a fresh, working scheduler.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlmodel import Session

from backend.app.models.schemas import SystemMarker

HEARTBEAT_KEY = "scheduler:heartbeat"
# One missed beat is noise; fifteen minutes of silence is a wedged scheduler.
STALE_AFTER_SECONDS = 15 * 60
# Never self-kill during startup churn.
STARTUP_GRACE_SECONDS = 10 * 60
CHECK_INTERVAL_SECONDS = 5 * 60
# Distinct exit code so `docker inspect` / logs attribute the restart.
EXIT_CODE_STALE_SCHEDULER = 70


def write_heartbeat(session: Session, now: Optional[datetime] = None) -> None:
    now = now or datetime.utcnow()
    marker = session.get(SystemMarker, HEARTBEAT_KEY)
    if marker is None:
        marker = SystemMarker(key=HEARTBEAT_KEY, value=now.isoformat())
    else:
        marker.value = now.isoformat()
    session.add(marker)
    session.commit()


def heartbeat_age_seconds(
    session: Session, now: Optional[datetime] = None
) -> Optional[float]:
    """Seconds since the last heartbeat; None when none was ever written."""
    marker = session.get(SystemMarker, HEARTBEAT_KEY)
    if marker is None or not marker.value:
        return None
    try:
        last = datetime.fromisoformat(marker.value)
    except ValueError:
        return None
    now = now or datetime.utcnow()
    return max(0.0, (now - last).total_seconds())


def is_stale(age_seconds: Optional[float]) -> bool:
    return age_seconds is not None and age_seconds > STALE_AFTER_SECONDS
