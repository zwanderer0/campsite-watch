"""Persist observations and detect cancellation / opening transitions."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import func
from sqlmodel import Session, col, select

from backend.app.models.schemas import (
    AvailabilityEpisode,
    AvailabilityStatus,
    Campground,
    EventType,
    Observation,
    Opening,
    Preferences,
)
from backend.app.core.expert_criteria import looks_rv_only
from backend.app.providers.base import SiteNight, SnapshotCompleteness
from backend.app.services.ranking import fingerprint, rank_opening
from backend.app.services.search_window import stay_length_allowed, useful_stay_windows


def prefs_to_dict(p: Preferences) -> dict[str, Any]:
    return {
        "adults": p.adults,
        "vehicles": p.vehicles,
        "equipment": p.equipment,
        "site_type": p.site_type,
        "max_drive_minutes": p.max_drive_minutes,
        "prefer_saturday_night": p.prefer_saturday_night,
        "prefer_fri_sun": p.prefer_fri_sun,
        "prefer_drive_in": p.prefer_drive_in,
        "walk_in_allowed": p.walk_in_allowed,
        "prefer_fire_ring": p.prefer_fire_ring,
        "exclude_group": p.exclude_group,
        "exclude_horse": p.exclude_horse,
        "exclude_bike_only": p.exclude_bike_only,
        "exclude_rv_only": p.exclude_rv_only,
        "exclude_accessible_only": p.exclude_accessible_only,
        "exclude_cabin": p.exclude_cabin,
        "exclude_yurt": p.exclude_yurt,
        "monitor_1_night": getattr(p, "monitor_1_night", True),
        "monitor_2_night": getattr(p, "monitor_2_night", True),
        "monitor_3_night": getattr(p, "monitor_3_night", True),
        "monitor_anytime_booking": getattr(p, "monitor_anytime_booking", True),
        "alert_on_new_opening": getattr(p, "alert_on_new_opening", True),
        "alert_on_connection_break": getattr(p, "alert_on_connection_break", True),
        "prefer_redwoods": getattr(p, "prefer_redwoods", True),
        "prefer_shaded": getattr(p, "prefer_shaded", True),
    }


def _bucket(now: datetime) -> str:
    # Keep exact timestamps for distinct state transitions during a burst.
    return now.strftime("%Y-%m-%dT%H:%M:%S.%f")


def _current_episode(
    session: Session, opening_fingerprint: str
) -> Optional[AvailabilityEpisode]:
    return session.exec(
        select(AvailabilityEpisode)
        .where(AvailabilityEpisode.opening_fingerprint == opening_fingerprint)
        .where(AvailabilityEpisode.state == "open")
        .order_by(col(AvailabilityEpisode.episode_number).desc())
    ).first()


def _open_episode(
    session: Session,
    opening: Opening,
    *,
    event_type: str,
    now: datetime,
) -> AvailabilityEpisode:
    existing = list(
        session.exec(
            select(AvailabilityEpisode).where(
                AvailabilityEpisode.opening_fingerprint == opening.fingerprint
            )
        ).all()
    )
    episode = AvailabilityEpisode(
        opening_fingerprint=opening.fingerprint,
        episode_number=max((row.episode_number for row in existing), default=0) + 1,
        provider=opening.provider,
        campground_external_id=opening.campground_external_id,
        campsite_id=opening.campsite_id,
        start_date=opening.start_date,
        end_date=opening.end_date,
        state="open",
        event_type=event_type,
        opened_at=now,
        last_seen_at=now,
    )
    session.add(episode)
    return episode


def _close_episode(session: Session, opening: Opening, now: datetime) -> None:
    episode = _current_episode(session, opening.fingerprint)
    if not episode:
        return
    episode.state = "closed"
    episode.closed_at = now
    episode.last_seen_at = opening.last_seen_at
    session.add(episode)


def current_episode(
    session: Session, opening_fingerprint: str
) -> Optional[AvailabilityEpisode]:
    """Public read helper for command-center/API presentation."""
    return _current_episode(session, opening_fingerprint)


def persist_observations(
    session: Session,
    site_nights: list[SiteNight],
    now: Optional[datetime] = None,
) -> list[Observation]:
    now = now or datetime.utcnow()
    bucket = _bucket(now)
    saved: list[Observation] = []
    latest_by_key: dict[tuple[str, str, str, date], Observation] = {}
    provider_campgrounds = {
        (sn.provider, sn.campground_external_id) for sn in site_nights
    }
    # Preload the latest transition for each site/night in one query per
    # campground. This keeps large ReserveAmerica scans fast; a query per cell
    # would turn thousands of observations into thousands of SQLite lookups.
    for provider, campground_external_id in provider_campgrounds:
        latest_ids = (
            select(func.max(Observation.id))
            .where(Observation.provider == provider)
            .where(
                Observation.campground_external_id == campground_external_id
            )
            .group_by(Observation.campsite_id, Observation.night_date)
        )
        existing_rows = session.exec(
            select(Observation).where(Observation.id.in_(latest_ids))
        ).all()
        for row in existing_rows:
            latest_by_key[
                (
                    row.provider,
                    row.campground_external_id,
                    row.campsite_id,
                    row.night_date,
                )
            ] = row

    seen_keys: set[tuple] = set()
    for sn in site_nights:
        state_key = (
            sn.provider,
            sn.campground_external_id,
            sn.campsite_id,
            sn.night_date,
        )
        if state_key in seen_keys:
            continue
        seen_keys.add(state_key)
        # Keep one rolling row while the status is unchanged. A new row is
        # inserted only for an actual transition, preserving cancellation
        # evidence without growing SQLite on every 15-minute heartbeat.
        existing = latest_by_key.get(state_key)
        if existing and existing.status == sn.status:
            existing.park_name = sn.park_name
            existing.campground_name = sn.campground_name
            existing.campsite_name = sn.campsite_name
            existing.status = sn.status
            existing.price = sn.price
            existing.site_attributes = sn.site_attributes or {}
            existing.booking_url = sn.booking_url
            existing.raw = sn.raw or {}
            existing.observed_at = now
            existing.observed_at_bucket = bucket
            session.add(existing)
            saved.append(existing)
            continue
        obs = Observation(
            provider=sn.provider,
            campground_external_id=sn.campground_external_id,
            park_name=sn.park_name,
            campground_name=sn.campground_name,
            campsite_id=sn.campsite_id,
            campsite_name=sn.campsite_name,
            night_date=sn.night_date,
            status=sn.status,
            price=sn.price,
            site_attributes=sn.site_attributes or {},
            booking_url=sn.booking_url,
            observed_at=now,
            observed_at_bucket=bucket,
            raw=sn.raw or {},
        )
        session.add(obs)
        latest_by_key[state_key] = obs
        saved.append(obs)
    try:
        session.commit()
    except Exception:
        session.rollback()
        raise
    return saved


def _previous_status(
    session: Session,
    provider: str,
    campground_id: str,
    campsite_id: str,
    night: date,
    before: datetime,
) -> Optional[str]:
    stmt = (
        select(Observation)
        .where(Observation.provider == provider)
        .where(Observation.campground_external_id == campground_id)
        .where(Observation.campsite_id == campsite_id)
        .where(Observation.night_date == night)
        .where(Observation.observed_at < before)
        .order_by(col(Observation.observed_at).desc())
        .limit(1)
    )
    row = session.exec(stmt).first()
    return row.status if row else None


def build_openings_from_nights(
    session: Session,
    campground: Campground,
    site_nights: list[SiteNight],
    prefs: Preferences,
    now: Optional[datetime] = None,
    *,
    snapshot_completeness: str = SnapshotCompleteness.PARTIAL.value,
    scoped_nights: Optional[list[date]] = None,
) -> list[Opening]:
    """Build useful stays and reconcile truth for a scoped provider snapshot.

    Only a COMPLETE result may interpret absence as unavailable. Partial,
    probe, timeout, and error results preserve the prior opening but its
    freshness naturally ages in the command center.
    """
    now = now or datetime.utcnow()
    pref_dict = prefs_to_dict(prefs)

    # AUTHENTICITY GUARD: only live AVAILABLE inventory can become openings.
    # UNKNOWN probes, portal heartbeats, official-alert path markers, and
    # CAPTCHA-only responses must never invent availability.
    available: list[SiteNight] = []
    for sn in site_nights:
        if sn.status != AvailabilityStatus.AVAILABLE.value:
            continue
        attrs = sn.site_attributes or {}
        if attrs.get("probe") or attrs.get("not_inventory") or attrs.get("official_alerts_only"):
            continue
        if sn.campsite_id.endswith(":portal") or sn.campsite_id.endswith(":official_alert_path"):
            continue
        if "(portal probe)" in (sn.campsite_name or "") or "(official alerts path)" in (
            sn.campsite_name or ""
        ):
            continue
        # exclusion filters
        text_attrs = dict(attrs)
        text_attrs["name"] = sn.campsite_name
        blob = " ".join(str(v).lower() for v in text_attrs.values())
        excluded = False
        if pref_dict.get("exclude_group") and "group" in blob:
            excluded = True
        if pref_dict.get("exclude_horse") and ("horse" in blob or "equestrian" in blob):
            excluded = True
        if pref_dict.get("exclude_cabin") and "cabin" in blob:
            excluded = True
        if pref_dict.get("exclude_yurt") and "yurt" in blob:
            excluded = True
        if pref_dict.get("exclude_rv_only") and looks_rv_only(blob):
            excluded = True
        if pref_dict.get("exclude_bike_only") and any(
            x in blob for x in ("bike only", "bike-only", "bicycle", "bike in", "bike-in")
        ):
            excluded = True
        # Providers mark accessible sites with a bare uppercase "ADA" in the
        # site name ("1E ADA", "2RV-ADA"). Word-boundary + uppercase so
        # names like "Canada de Pala" can never match.
        if pref_dict.get("exclude_accessible_only") and re.search(
            r"\bADA\b", f"{sn.campsite_name or ''} {sn.campsite_id or ''}"
        ):
            excluded = True
        if excluded:
            continue
        # drive filter hard reject
        drive = campground.drive_minutes_from_94041
        if drive is not None and drive > pref_dict.get("max_drive_minutes", 90):
            continue
        available.append(sn)

    # site -> nights + meta
    nights_by_site: dict[str, set[date]] = defaultdict(set)
    meta_by_site: dict[str, SiteNight] = {}
    price_by_site_night: dict[tuple[str, date], Optional[float]] = {}
    for sn in available:
        nights_by_site[sn.campsite_id].add(sn.night_date)
        meta_by_site[sn.campsite_id] = sn
        price_by_site_night[(sn.campsite_id, sn.night_date)] = sn.price

    merged = useful_stay_windows(
        nights_by_site,
        allow_1_night=bool(pref_dict.get("monitor_1_night", True)),
        allow_2_night=bool(pref_dict.get("monitor_2_night", True)),
        allow_3_night=bool(pref_dict.get("monitor_3_night", True)),
    )
    created: list[Opening] = []
    current_fingerprints: set[str] = set()

    from datetime import timedelta

    for site_id, start, end in merged:
        meta = meta_by_site[site_id]
        nights_count = (end - start).days
        if not stay_length_allowed(nights_count, pref_dict):
            continue
        prices = []
        for i in range(nights_count):
            prices.append(price_by_site_night.get((site_id, start + timedelta(days=i))))
        price_total = None
        if any(p is not None for p in prices):
            price_total = sum(p or 0 for p in prices)

        fp = fingerprint(meta.provider, meta.campground_external_id, site_id, start, end)
        current_fingerprints.add(fp)
        score, reason = rank_opening(
            start=start,
            end=end,
            nights=nights_count,
            site_attributes=meta.site_attributes or {},
            drive_minutes=campground.drive_minutes_from_94041,
            prefs=pref_dict,
            campground_name=campground.campground_name,
            provider=meta.provider,
            campground_external_id=meta.campground_external_id,
            campsite_name=meta.campsite_name,
            campsite_id=site_id,
        )

        # Event type detection
        event = EventType.NEW_OPENING.value
        prev_states = []
        for i in range(nights_count):
            d = start + timedelta(days=i)
            prev = _previous_status(
                session, meta.provider, meta.campground_external_id, site_id, d, now
            )
            prev_states.append(prev)
        if any(p == AvailabilityStatus.UNAVAILABLE.value for p in prev_states):
            event = EventType.UNAVAILABLE_TO_AVAILABLE.value
        elif nights_count >= 2 and any(p is not None for p in prev_states):
            # check if previously only singles
            event = EventType.MULTI_NIGHT_FORMED.value

        existing = session.exec(select(Opening).where(Opening.fingerprint == fp)).first()
        if existing:
            returned = not existing.is_available
            if returned:
                event = (
                    EventType.DISMISSED_RETURNED.value
                    if existing.dismissed
                    else EventType.UNAVAILABLE_TO_AVAILABLE.value
                )
                existing.dismissed = False
                # Delivery state belongs to the old episode. The returned
                # opening must be eligible for a fresh alert.
                existing.alerted = False
                existing.alerted_at = None
            existing.last_seen_at = now
            existing.is_available = True
            existing.rank_score = score
            existing.rank_reason = reason
            existing.event_type = event if returned or not existing.alerted else existing.event_type
            existing.price_total = price_total
            existing.site_attributes = meta.site_attributes or {}
            existing.booking_url = meta.booking_url
            session.add(existing)
            episode = _current_episode(session, fp)
            if returned or not episode:
                _open_episode(session, existing, event_type=event, now=now)
            else:
                episode.last_seen_at = now
                session.add(episode)
            created.append(existing)
        else:
            # better-ranked vs current best for same weekend?
            best = session.exec(
                select(Opening)
                .where(Opening.is_available == True)  # noqa: E712
                .where(Opening.start_date == start)
                .order_by(col(Opening.rank_score).desc())
                .limit(1)
            ).first()
            if best and score > best.rank_score + 5:
                event = EventType.BETTER_RANKED.value

            opening = Opening(
                fingerprint=fp,
                provider=meta.provider,
                campground_external_id=meta.campground_external_id,
                park_name=meta.park_name,
                campground_name=meta.campground_name,
                campsite_id=site_id,
                campsite_name=meta.campsite_name,
                start_date=start,
                end_date=end,
                nights=nights_count,
                price_total=price_total,
                site_attributes=meta.site_attributes or {},
                booking_url=meta.booking_url,
                rank_score=score,
                rank_reason=reason,
                event_type=event,
                first_seen_at=now,
                last_seen_at=now,
                is_available=True,
                live_verified=True,
                data_source=f"live:{meta.provider}",
            )
            session.add(opening)
            _open_episode(session, opening, event_type=event, now=now)
            created.append(opening)

    if snapshot_completeness == SnapshotCompleteness.COMPLETE.value:
        scope = set(scoped_nights or [])
        if scope:
            existing_open = list(
                session.exec(
                    select(Opening)
                    .where(Opening.provider == campground.provider)
                    .where(
                        Opening.campground_external_id
                        == campground.external_id
                    )
                    .where(Opening.is_available == True)  # noqa: E712
                ).all()
            )
            from datetime import timedelta

            for opening in existing_open:
                opening_scope = {
                    opening.start_date + timedelta(days=i)
                    for i in range(max(0, opening.nights))
                }
                if not opening_scope or not opening_scope.issubset(scope):
                    continue
                if opening.fingerprint in current_fingerprints:
                    continue
                opening.is_available = False
                _close_episode(session, opening, now)
                session.add(opening)

    session.commit()
    for o in created:
        session.refresh(o)
    return created
