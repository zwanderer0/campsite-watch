"""Persist explicit locked-cancellation signals without guessing from fullness."""
from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from backend.app.models.schemas import Campground, Opening, ReleaseCandidate
from backend.app.providers.base import SiteNight


def _as_utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def expected_next_release(
    observed_at: datetime,
    *,
    timezone: str = "America/Los_Angeles",
) -> datetime:
    """Return next calendar day's 08:00 local time as naive UTC storage."""
    zone = ZoneInfo(timezone)
    observed_utc = (
        observed_at.replace(tzinfo=UTC)
        if observed_at.tzinfo is None
        else observed_at.astimezone(UTC)
    )
    local_day = observed_utc.astimezone(zone).date() + timedelta(days=1)
    local_release = datetime.combine(local_day, time(hour=8), tzinfo=zone)
    return _as_utc_naive(local_release.astimezone(UTC))


def record_explicit_release_candidates(
    session: Session,
    campground: Campground,
    site_nights: list[SiteNight],
    observed_at: datetime,
    *,
    timezone: str = "America/Los_Angeles",
) -> list[ReleaseCandidate]:
    """Upsert candidates only when the adapter supplied authoritative evidence."""
    grouped: dict[tuple[str, str], list[SiteNight]] = {}
    for row in site_nights:
        attrs = row.site_attributes or {}
        if not attrs.get("release_signal_authoritative"):
            continue
        if attrs.get("release_signal") != "locked_cancellation":
            continue
        grouped.setdefault((row.campsite_id, row.campsite_name), []).append(row)

    saved: list[ReleaseCandidate] = []
    for (site_id, site_name), rows in grouped.items():
        nights = sorted({row.night_date for row in rows})
        if not nights:
            continue
        spans: list[list] = []
        for night in nights:
            if not spans or night != spans[-1][-1] + timedelta(days=1):
                spans.append([night])
            else:
                spans[-1].append(night)
        for span in spans:
            # Preserve only the exact consecutive nights evidenced by the feed.
            start = span[0]
            end = span[-1] + timedelta(days=1)
            candidate = session.exec(
                select(ReleaseCandidate)
                .where(ReleaseCandidate.provider == campground.provider)
                .where(
                    ReleaseCandidate.campground_external_id
                    == campground.external_id
                )
                .where(ReleaseCandidate.campsite_id == site_id)
                .where(ReleaseCandidate.start_date == start)
                .where(ReleaseCandidate.end_date == end)
            ).first()
            evidence = {
                "signal": "locked_cancellation",
                "authoritative": True,
                "night_dates": [night.isoformat() for night in span],
            }
            if candidate:
                candidate.updated_at = observed_at
                candidate.evidence = evidence
                if candidate.status not in {"released", "expired"}:
                    candidate.status = "pending"
            else:
                candidate = ReleaseCandidate(
                    provider=campground.provider,
                    campground_external_id=campground.external_id,
                    park_name=campground.park_name,
                    campground_name=campground.campground_name,
                    campsite_id=site_id,
                    campsite_name=site_name,
                    start_date=start,
                    end_date=end,
                    status="pending",
                    expected_release_at=expected_next_release(
                        observed_at, timezone=timezone
                    ),
                    detected_at=observed_at,
                    updated_at=observed_at,
                    booking_url=rows[0].booking_url,
                    evidence=evidence,
                )
            session.add(candidate)
            saved.append(candidate)
    if saved:
        session.commit()
        for row in saved:
            session.refresh(row)
    return saved


def mark_matching_candidates_released(
    session: Session,
    openings: list[Opening],
    now: datetime,
) -> list[ReleaseCandidate]:
    released: list[ReleaseCandidate] = []
    for opening in openings:
        candidates = list(
            session.exec(
                select(ReleaseCandidate)
                .where(ReleaseCandidate.provider == opening.provider)
                .where(
                    ReleaseCandidate.campground_external_id
                    == opening.campground_external_id
                )
                .where(ReleaseCandidate.campsite_id == opening.campsite_id)
                .where(ReleaseCandidate.status == "pending")
            ).all()
        )
        for candidate in candidates:
            overlaps = (
                opening.start_date < candidate.end_date
                and opening.end_date > candidate.start_date
            )
            if not overlaps:
                continue
            candidate.status = "released"
            candidate.released_at = now
            candidate.updated_at = now
            session.add(candidate)
            released.append(candidate)
    if released:
        session.commit()
    return released
