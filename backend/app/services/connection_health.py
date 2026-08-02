"""24/7 connection health: detect down, alert, recover/reconnect."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlmodel import Session, select

from backend.app.models.schemas import (
    Campground,
    ConnectionEvent,
    ConnectionState,
    CoverageMode,
    Preferences,
)
from backend.app.providers.base import ScanResult, SnapshotCompleteness
from backend.app.services.alerting import deliver_system_alert

logger = logging.getLogger("campsite_watch.health")

# After this many consecutive hard failures → DOWN (dashboard state)
FAILURE_THRESHOLD = 2
# After this many consecutive successes from DOWN → recovered alert
RECOVERY_THRESHOLD = 1
# ...but only NOTIFY the owner once a park has been failing this long.
# Providers blip and the watcher self-heals; only a real, lasting outage is
# worth a phone buzz. 24 h per the owner's instruction (2026-07-30).
SUSTAINED_OUTAGE_ALERT_SECONDS = 24 * 3600
# Exponential backoff caps (seconds)
BACKOFF_BASE = 60
BACKOFF_MAX = 1800


def _is_manual_mode(coverage_mode: str) -> bool:
    return coverage_mode in {
        CoverageMode.MANUAL_CAPTCHA.value,
        CoverageMode.OFFICIAL_ALERTS.value,
    }


def classify_result(cg: Campground, result: ScanResult) -> str:
    """Map a scan result to connection state (no fake inventory)."""
    err = (result.error or "").lower()
    notes = (result.notes or "").lower()
    probe_only = (
        result.snapshot_completeness == SnapshotCompleteness.PROBE.value
        and not result.site_nights
    )
    captcha_block = (
        "captcha" in err
        or "captcha" in notes
        or "waf" in err
        or "human verification" in notes
        or result.coverage_mode == CoverageMode.MANUAL_CAPTCHA.value
    )

    # A human-only or official-alert source is not a live inventory connection
    # merely because its landing page loaded. It may be UP only when a real,
    # structured inventory result was obtained.
    past_captcha = (
        "past aws waf" in notes
        or "captcha_solved=true" in notes
        or "live inventory" in notes
        or bool(result.site_nights)
    )
    if captcha_block and not past_captcha and not result.ok:
        return ConnectionState.MANUAL.value
    # A successful landing-page/reachability probe is useful diagnostic
    # evidence, but it is not a healthy live inventory connection. Keep future
    # probe-only results out of the UP bucket even for a nominally local/hybrid
    # adapter.
    if probe_only and result.ok:
        return ConnectionState.MANUAL.value
    if _is_manual_mode(cg.coverage_mode) or _is_manual_mode(result.coverage_mode):
        if (
            result.ok
            and bool(result.site_nights)
            and result.coverage_mode == CoverageMode.LOCAL_POLLING.value
        ):
            return ConnectionState.UP.value
        if "timeout" in err or "connection" in err or "dns" in err:
            return ConnectionState.DOWN.value
        return ConnectionState.MANUAL.value

    if result.ok and not result.error:
        return ConnectionState.UP.value
    if result.ok and result.error:
        return ConnectionState.DEGRADED.value
    return ConnectionState.DOWN.value


def compute_next_retry(consecutive_failures: int, now: Optional[datetime] = None) -> datetime:
    now = now or datetime.utcnow()
    exp = min(BACKOFF_MAX, BACKOFF_BASE * (2 ** max(0, consecutive_failures - 1)))
    return now + timedelta(seconds=exp)


def update_connection_health(
    session: Session,
    cg: Campground,
    result: ScanResult,
    prefs: Preferences,
) -> Optional[ConnectionEvent]:
    """Update campground connection fields; alert on DOWN and RECOVERED transitions."""
    now = result.scanned_at or datetime.utcnow()
    prev = cg.connection_state or ConnectionState.UNKNOWN.value
    new_state = classify_result(cg, result)
    event: Optional[ConnectionEvent] = None

    if new_state in {ConnectionState.UP.value, ConnectionState.MANUAL.value}:
        # How long this park had been failing, measured before the success
        # timestamp is overwritten — decides whether the owner was ever told.
        outage_seconds = (
            (now - cg.last_success_at).total_seconds()
            if cg.last_success_at
            else 0.0
        )
        cg.consecutive_successes = (cg.consecutive_successes or 0) + 1
        cg.consecutive_failures = 0
        cg.last_success_at = now
        cg.next_retry_at = None
        # Recovery: was DOWN/DEGRADED → UP/MANUAL
        if prev in {ConnectionState.DOWN.value, ConnectionState.DEGRADED.value} and (
            cg.consecutive_successes >= RECOVERY_THRESHOLD
        ):
            cg.connection_state = new_state
            cg.last_recovery_at = now
            event = ConnectionEvent(
                provider=cg.provider,
                campground_name=cg.campground_name,
                campground_external_id=cg.external_id,
                from_state=prev,
                to_state=new_state,
                reason=f"Recovered/reconnected. notes={result.notes or ''}"[:2000],
                alerted=False,
                created_at=now,
            )
            session.add(event)
            session.commit()
            session.refresh(event)
            # Only announce recovery from an outage the owner was actually
            # notified about; otherwise this is chatter about a self-healed
            # blip. The event row is still recorded either way.
            if outage_seconds < SUSTAINED_OUTAGE_ALERT_SECONDS:
                event.alerted = False
                session.add(event)
                session.commit()
                session.refresh(event)
                return event
            deliver_system_alert(
                session,
                recipient=prefs.owner_email,
                subject=(
                    f"[Campsite Watch] RECOVERED · {cg.campground_name} "
                    f"({cg.provider}) is {new_state.upper()}"
                ),
                body=(
                    f"Connection recovered for {cg.park_name} / {cg.campground_name}.\n"
                    f"Provider: {cg.provider}\n"
                    f"Previous: {prev} → Now: {new_state}\n"
                    f"Time: {now.isoformat()}Z\n"
                    f"Notes: {result.notes or 'n/a'}\n"
                    + (
                        "Monitoring continues automatically.\n"
                        if new_state == ConnectionState.UP.value
                        else "Manual or provider-alert coverage remains in effect.\n"
                    )
                ),
                kind="connection_recovered",
                payload={
                    "provider": cg.provider,
                    "campground": cg.campground_name,
                    "from": prev,
                    "to": new_state,
                },
            )
            event.alerted = True
            session.add(event)
        else:
            cg.connection_state = new_state
    elif new_state == ConnectionState.DEGRADED.value:
        cg.consecutive_failures = (cg.consecutive_failures or 0) + 1
        cg.consecutive_successes = 0
        cg.last_failure_at = now
        cg.last_error = result.error
        cg.next_retry_at = compute_next_retry(cg.consecutive_failures, now)
        was_up = prev in {ConnectionState.UP.value, ConnectionState.UNKNOWN.value, ConnectionState.MANUAL.value}
        cg.connection_state = new_state
        if was_up and cg.consecutive_failures >= FAILURE_THRESHOLD:
            event = ConnectionEvent(
                provider=cg.provider,
                campground_name=cg.campground_name,
                campground_external_id=cg.external_id,
                from_state=prev,
                to_state=new_state,
                reason=result.error or result.notes or "degraded",
                alerted=False,
                created_at=now,
            )
            session.add(event)
            session.commit()
            session.refresh(event)
            deliver_system_alert(
                session,
                recipient=prefs.owner_email,
                subject=f"[Campsite Watch] DEGRADED · {cg.campground_name} ({cg.provider})",
                body=(
                    f"Connection degraded for {cg.park_name} / {cg.campground_name}.\n"
                    f"Provider: {cg.provider}\n"
                    f"Error: {result.error or 'partial response'}\n"
                    f"Next retry: {cg.next_retry_at.isoformat()}Z\n"
                    f"System will auto-reconnect on the next successful scan.\n"
                ),
                kind="connection_degraded",
                payload={
                    "provider": cg.provider,
                    "campground": cg.campground_name,
                    "error": result.error,
                },
            )
            event.alerted = True
            session.add(event)
    else:  # DOWN
        cg.consecutive_failures = (cg.consecutive_failures or 0) + 1
        cg.consecutive_successes = 0
        cg.last_failure_at = now
        cg.last_error = result.error
        cg.next_retry_at = compute_next_retry(cg.consecutive_failures, now)
        prev_state = prev
        if cg.consecutive_failures >= FAILURE_THRESHOLD:
            cg.connection_state = ConnectionState.DOWN.value
            if prev_state != ConnectionState.DOWN.value:
                event = ConnectionEvent(
                    provider=cg.provider,
                    campground_name=cg.campground_name,
                    campground_external_id=cg.external_id,
                    from_state=prev_state,
                    to_state=ConnectionState.DOWN.value,
                    reason=result.error or "connection failed",
                    alerted=False,
                    created_at=now,
                )
                session.add(event)
                session.commit()
                session.refresh(event)
                # Only tell the owner about an outage that has actually
                # persisted. Providers blip constantly and the watcher
                # recovers itself; a page-load hiccup is not news. The park
                # still shows DOWN in the dashboard immediately.
                sustained_since = cg.last_success_at or cg.last_failure_at
                outage_seconds = (
                    (now - sustained_since).total_seconds()
                    if sustained_since
                    else 0.0
                )
                sustained = outage_seconds >= SUSTAINED_OUTAGE_ALERT_SECONDS
                if getattr(prefs, "alert_on_connection_break", True) and sustained:
                    deliver_system_alert(
                        session,
                        recipient=prefs.owner_email,
                        subject=(
                            f"[Campsite Watch] DOWN · {cg.campground_name} "
                            f"({cg.provider}) — auto-reconnect armed"
                        ),
                        body=(
                            f"Connection DOWN for {cg.park_name} / {cg.campground_name}.\n"
                            f"Provider: {cg.provider}\n"
                            f"Consecutive failures: {cg.consecutive_failures}\n"
                            f"Error: {result.error or 'n/a'}\n"
                            f"Next retry at: {cg.next_retry_at.isoformat() if cg.next_retry_at else 'soon'}Z\n"
                            f"The monitor keeps running 24/7 and will reconnect automatically "
                            f"when the provider responds again. You will get a RECOVERED alert.\n"
                        ),
                        kind="connection_down",
                        payload={
                            "provider": cg.provider,
                            "campground": cg.campground_name,
                            "failures": cg.consecutive_failures,
                            "error": result.error,
                        },
                    )
                event.alerted = True
                session.add(event)
        else:
            # First failure: stay degraded-ish, not yet alerted DOWN
            if prev != ConnectionState.DOWN.value:
                cg.connection_state = ConnectionState.DEGRADED.value

    session.add(cg)
    session.commit()
    return event


def should_scan_now(cg: Campground, now: Optional[datetime] = None) -> bool:
    """Backoff gate: still scan, but callers may prioritize. Always True for enabled."""
    now = now or datetime.utcnow()
    if not cg.next_retry_at:
        return True
    # Always allow scan after retry time; also allow sooner if UP
    if cg.connection_state == ConnectionState.UP.value:
        return True
    return now >= cg.next_retry_at
