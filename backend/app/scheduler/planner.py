"""Deterministic, provider-scoped monitoring cadence plans.

This module deliberately does not execute provider requests.  It turns dates and
observations into immutable scheduled actions that an executor can persist,
lease, and run later.  Keeping planning pure makes the high-frequency release
window testable without sleeping, touching the network, or depending on the
process clock.
"""
from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum, IntEnum
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

PACIFIC_TIME = ZoneInfo("America/Los_Angeles")

WEEKEND_SEARCH_VARIANTS = (
    "friday_sunday",
    "friday_saturday",
    "saturday_sunday",
    "friday_only",
    "saturday_only",
    "adjacent_same_site",
)


class ActionKind(str, Enum):
    """What the executor or notification worker should do."""

    INVENTORY_CHECK = "inventory_check"
    AUTH_PREFLIGHT = "auth_preflight"
    OWNER_WARNING = "owner_warning"


class CadenceMode(str, Enum):
    """Why an action exists, suitable for health/UI explanations."""

    ROUTINE = "routine_30m"
    RELEASE_WARNING = "release_warning"
    RELEASE_PREFLIGHT = "release_preflight"
    RELEASE_BURST = "release_burst_5s"
    RELEASE_FOLLOWUP = "release_followup_20s"
    RELEASE_LATE_CHECK = "release_late_check"
    OFFICIAL_FEED = "official_feed_15m"
    COUNTY_MORNING = "county_morning"
    COUNTY_ACTIVE = "county_active_60s"
    NEXT_WEEKEND = "next_weekend"
    TRANSITION = "transition_60s"
    RATE_LIMIT = "rate_limit_retry"


class SchedulePriority(IntEnum):
    """Higher values run first when several actions become due together."""

    ROUTINE = 10
    COUNTY_ROUTINE = 25
    COUNTY_ACTIVE = 45
    TRANSITION = 60
    RELEASE_FOLLOWUP = 70
    RELEASE_BURST = 80
    RELEASE_PREFLIGHT = 90
    OWNER_WARNING = 100


class CountyHorizon(str, Enum):
    NEXT_WEEKEND = "next_weekend"
    TWO_TO_FOUR_WEEKS = "two_to_four_weeks"
    FIVE_TO_TWELVE_WEEKS = "five_to_twelve_weeks"
    OUTSIDE = "outside"


@dataclass(frozen=True, slots=True)
class ScanScope:
    """The narrow provider/park/date slice covered by one check.

    A tuple is used for parks and variants so the scope is hashable and can be
    used as a durable idempotency/lease key by a later executor.
    """

    provider: str
    park_ids: tuple[str, ...]
    arrival_date: date
    departure_date: date
    search_variants: tuple[str, ...] = WEEKEND_SEARCH_VARIANTS

    def __post_init__(self) -> None:
        provider = self.provider.strip().lower()
        park_ids = tuple(dict.fromkeys(p.strip() for p in self.park_ids if p.strip()))
        variants = tuple(
            dict.fromkeys(v.strip() for v in self.search_variants if v.strip())
        )
        if not provider:
            raise ValueError("scope provider is required")
        if not park_ids:
            raise ValueError("scope must include at least one park")
        if self.departure_date <= self.arrival_date:
            raise ValueError("scope departure_date must be after arrival_date")
        if not variants:
            raise ValueError("scope must include at least one search variant")
        object.__setattr__(self, "provider", provider)
        object.__setattr__(self, "park_ids", park_ids)
        object.__setattr__(self, "search_variants", variants)

    @property
    def key(self) -> str:
        parks = ",".join(self.park_ids)
        variants = ",".join(self.search_variants)
        return (
            f"{self.provider}|{parks}|{self.arrival_date.isoformat()}|"
            f"{self.departure_date.isoformat()}|{variants}"
        )


@dataclass(frozen=True, slots=True)
class ScheduledAction:
    """One immutable action in a provider cadence plan."""

    run_at: datetime
    kind: ActionKind
    scope: ScanScope
    priority: SchedulePriority
    cadence: CadenceMode
    reason: str
    idempotency_key: str = ""

    def __post_init__(self) -> None:
        if self.run_at.tzinfo is None or self.run_at.utcoffset() is None:
            raise ValueError("run_at must be timezone-aware")
        local = self.run_at.astimezone(PACIFIC_TIME)
        object.__setattr__(self, "run_at", local)
        if not self.idempotency_key:
            stamp = local.isoformat()
            key = (
                f"{self.scope.key}|{self.kind.value}|{self.cadence.value}|{stamp}"
            )
            object.__setattr__(self, "idempotency_key", key)

    @property
    def network_bound(self) -> bool:
        return self.kind in {
            ActionKind.INVENTORY_CHECK,
            ActionKind.AUTH_PREFLIGHT,
        }


@dataclass(frozen=True, slots=True)
class RateLimitOverride:
    """Provider or scope-specific pause learned from a rate-limit response."""

    provider: str
    observed_at: datetime
    not_before: datetime
    reason: str = "provider rate limit"
    scope: ScanScope | None = None

    def __post_init__(self) -> None:
        provider = self.provider.strip().lower()
        if not provider:
            raise ValueError("rate-limit provider is required")
        observed = _require_aware(self.observed_at, "observed_at")
        not_before = _require_aware(self.not_before, "not_before")
        if _instant(not_before) < _instant(observed):
            raise ValueError("not_before cannot precede observed_at")
        if self.scope is not None and self.scope.provider != provider:
            raise ValueError("rate-limit scope provider must match provider")
        object.__setattr__(self, "provider", provider)
        object.__setattr__(self, "observed_at", observed.astimezone(PACIFIC_TIME))
        object.__setattr__(self, "not_before", not_before.astimezone(PACIFIC_TIME))

    @classmethod
    def from_retry_after(
        cls,
        *,
        provider: str,
        observed_at: datetime,
        retry_after_seconds: float,
        reason: str = "provider rate limit",
        scope: ScanScope | None = None,
    ) -> "RateLimitOverride":
        if retry_after_seconds < 0:
            raise ValueError("retry_after_seconds cannot be negative")
        observed = _require_aware(observed_at, "observed_at")
        return cls(
            provider=provider,
            observed_at=observed,
            not_before=_elapsed_add(
                observed, timedelta(seconds=retry_after_seconds)
            ),
            reason=reason,
            scope=scope,
        )

    def matches(self, action: ScheduledAction) -> bool:
        if action.scope.provider != self.provider:
            return False
        return self.scope is None or action.scope == self.scope


def _require_aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


def _local(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute, second), tzinfo=PACIFIC_TIME)


def _elapsed_add(value: datetime, delta: timedelta) -> datetime:
    """Add real elapsed time, including across a daylight-saving transition."""

    aware = _require_aware(value, "value")
    return (aware.astimezone(timezone.utc) + delta).astimezone(aware.tzinfo)


def _instant(value: datetime) -> datetime:
    """Comparable UTC instant; avoids fold-aware wall-clock comparison traps."""

    return _require_aware(value, "value").astimezone(timezone.utc)


def _action_sort_key(action: ScheduledAction) -> tuple[datetime, int, str, str]:
    return (
        _instant(action.run_at),
        -int(action.priority),
        action.scope.key,
        action.kind.value,
    )


def sort_actions(actions: Iterable[ScheduledAction]) -> tuple[ScheduledAction, ...]:
    """Return a stable chronological plan with urgent simultaneous work first."""

    return tuple(sorted(actions, key=_action_sort_key))


def _inventory_series(
    *,
    start: datetime,
    end: datetime,
    interval: timedelta,
    scope: ScanScope,
    priority: SchedulePriority,
    cadence: CadenceMode,
    reason: str,
    include_end: bool = True,
) -> list[ScheduledAction]:
    start = _require_aware(start, "start").astimezone(PACIFIC_TIME)
    end = _require_aware(end, "end").astimezone(PACIFIC_TIME)
    if interval <= timedelta(0):
        raise ValueError("interval must be positive")
    if _instant(end) < _instant(start):
        return []
    actions: list[ScheduledAction] = []
    current = start
    end_instant = _instant(end)
    comparator = (
        (lambda value: _instant(value) <= end_instant)
        if include_end
        else (lambda value: _instant(value) < end_instant)
    )
    while comparator(current):
        actions.append(
            ScheduledAction(
                run_at=current,
                kind=ActionKind.INVENTORY_CHECK,
                scope=scope,
                priority=priority,
                cadence=cadence,
                reason=reason,
            )
        )
        current = _elapsed_add(current, interval)
    return actions


def routine_cadence(
    start_at: datetime,
    end_at: datetime,
    scope: ScanScope,
    *,
    interval: timedelta = timedelta(minutes=30),
) -> tuple[ScheduledAction, ...]:
    """Build routine checks in ``[start_at, end_at)`` at an elapsed interval."""

    return sort_actions(
        _inventory_series(
            start=start_at,
            end=end_at,
            interval=interval,
            scope=scope,
            priority=SchedulePriority.ROUTINE,
            cadence=CadenceMode.ROUTINE,
            reason="routine provider check",
            include_end=False,
        )
    )


def reserve_california_release_plan(
    release_day: date,
    scope: ScanScope,
    *,
    include_routine: bool = True,
    routine_until: datetime | None = None,
) -> tuple[ScheduledAction, ...]:
    """Build the approved ReserveCalifornia release-day action plan.

    The high-frequency ranges are inclusive: 07:59:55 through 08:02:00 every
    five seconds, then 08:02:20 through 08:10:00 every twenty seconds.  Routine
    checks resume at 09:00 (thirty minutes after the explicit 08:30 check).
    This function should only be called for an explicit release candidate.
    """

    actions: list[ScheduledAction] = [
        ScheduledAction(
            run_at=_local(release_day, 7, 30),
            kind=ActionKind.OWNER_WARNING,
            scope=scope,
            priority=SchedulePriority.OWNER_WARNING,
            cadence=CadenceMode.RELEASE_WARNING,
            reason="ReserveCalifornia release expected in 30 minutes",
        ),
        ScheduledAction(
            run_at=_local(release_day, 7, 55),
            kind=ActionKind.OWNER_WARNING,
            scope=scope,
            priority=SchedulePriority.OWNER_WARNING,
            cadence=CadenceMode.RELEASE_WARNING,
            reason="ReserveCalifornia release expected in 5 minutes",
        ),
        ScheduledAction(
            run_at=_local(release_day, 7, 55),
            kind=ActionKind.AUTH_PREFLIGHT,
            scope=scope,
            priority=SchedulePriority.RELEASE_PREFLIGHT,
            cadence=CadenceMode.RELEASE_PREFLIGHT,
            reason="confirm signed-in state and prepare exact park/date page",
        ),
    ]

    actions.extend(
        _inventory_series(
            start=_local(release_day, 7, 59, 55),
            end=_local(release_day, 8, 2),
            interval=timedelta(seconds=5),
            scope=scope,
            priority=SchedulePriority.RELEASE_BURST,
            cadence=CadenceMode.RELEASE_BURST,
            reason="ReserveCalifornia release burst",
        )
    )
    actions.extend(
        _inventory_series(
            start=_local(release_day, 8, 2, 20),
            end=_local(release_day, 8, 10),
            interval=timedelta(seconds=20),
            scope=scope,
            priority=SchedulePriority.RELEASE_FOLLOWUP,
            cadence=CadenceMode.RELEASE_FOLLOWUP,
            reason="ReserveCalifornia release follow-up",
        )
    )
    for hour, minute in ((8, 15), (8, 30)):
        actions.append(
            ScheduledAction(
                run_at=_local(release_day, hour, minute),
                kind=ActionKind.INVENTORY_CHECK,
                scope=scope,
                priority=SchedulePriority.RELEASE_FOLLOWUP,
                cadence=CadenceMode.RELEASE_LATE_CHECK,
                reason="ReserveCalifornia late release check",
            )
        )

    if include_routine:
        routine_end = routine_until or _local(release_day + timedelta(days=1), 0)
        routine_end = _require_aware(routine_end, "routine_until").astimezone(
            PACIFIC_TIME
        )
        actions.extend(routine_cadence(_local(release_day, 9), routine_end, scope))

    return sort_actions(actions)


def reserve_california_inventory_window_plan(
    release_day: date,
    scope: ScanScope,
) -> tuple[ScheduledAction, ...]:
    """Build a bounded plan for the official State Parks availability feed.

    California State Parks labels this public source as updating every fifteen
    minutes. The watcher therefore checks at 08:00, 08:15, and 08:30 instead of
    pretending that five-second requests can reveal fresher inventory. The
    07:55 preflight still opens the exact booking page for the owner's manual
    release-window refresh.
    """

    actions = [
        ScheduledAction(
            run_at=_local(release_day, 7, 55),
            kind=ActionKind.AUTH_PREFLIGHT,
            scope=scope,
            priority=SchedulePriority.RELEASE_PREFLIGHT,
            cadence=CadenceMode.RELEASE_PREFLIGHT,
            reason="prepare exact park/date page before the 08:00 release",
        )
    ]
    for hour, minute in ((8, 0), (8, 15), (8, 30)):
        actions.append(
            ScheduledAction(
                run_at=_local(release_day, hour, minute),
                kind=ActionKind.INVENTORY_CHECK,
                scope=scope,
                priority=SchedulePriority.RELEASE_FOLLOWUP,
                cadence=CadenceMode.OFFICIAL_FEED,
                reason="California State Parks official 15-minute feed check",
            )
        )
    return sort_actions(actions)


def county_horizon(as_of: date, target_friday: date) -> CountyHorizon:
    """Classify a Friday arrival using whole calendar-week bands."""

    if target_friday.weekday() != 4:
        raise ValueError("target_friday must be a Friday")
    if target_friday == next_friday_on_or_after(as_of):
        return CountyHorizon.NEXT_WEEKEND
    days_out = (target_friday - as_of).days
    if 14 <= days_out < 35:
        return CountyHorizon.TWO_TO_FOUR_WEEKS
    if 35 <= days_out < 91:
        return CountyHorizon.FIVE_TO_TWELVE_WEEKS
    return CountyHorizon.OUTSIDE


def next_friday_on_or_after(day: date) -> date:
    return day + timedelta(days=(4 - day.weekday()) % 7)


def county_daily_plan(
    day: date,
    target_friday: date,
    scope: ScanScope,
    *,
    saturday_night_enabled: bool = False,
) -> tuple[ScheduledAction, ...]:
    """Plan one local day of county checks for a target weekend.

    Two-to-four-week active windows contain ten checks each, at second zero from
    08:00 through 08:09 and 19:00 through 19:09.  A transition observed during
    any check can independently add the fifteen-minute cadence below.
    """

    if target_friday.weekday() != 4:
        raise ValueError("target_friday must be a Friday")

    actions: list[ScheduledAction] = []
    if day == target_friday - timedelta(days=1):
        for hour in (8, 12, 17, 20):
            actions.append(
                ScheduledAction(
                    run_at=_local(day, hour),
                    kind=ActionKind.INVENTORY_CHECK,
                    scope=scope,
                    priority=SchedulePriority.COUNTY_ACTIVE,
                    cadence=CadenceMode.NEXT_WEEKEND,
                    reason="next-weekend Thursday county check",
                )
            )
    elif day == target_friday:
        for hour in (7, 9, 11, 14):
            actions.append(
                ScheduledAction(
                    run_at=_local(day, hour),
                    kind=ActionKind.INVENTORY_CHECK,
                    scope=scope,
                    priority=SchedulePriority.COUNTY_ACTIVE,
                    cadence=CadenceMode.NEXT_WEEKEND,
                    reason="next-weekend Friday county check",
                )
            )
    elif day == target_friday + timedelta(days=1) and saturday_night_enabled:
        actions.append(
            ScheduledAction(
                run_at=_local(day, 7, 30),
                kind=ActionKind.INVENTORY_CHECK,
                scope=scope,
                priority=SchedulePriority.COUNTY_ACTIVE,
                cadence=CadenceMode.NEXT_WEEKEND,
                reason="Saturday-only county check",
            )
        )
    else:
        horizon = county_horizon(day, target_friday)
        if horizon == CountyHorizon.TWO_TO_FOUR_WEEKS:
            for hour in (8, 19):
                actions.extend(
                    _inventory_series(
                        start=_local(day, hour),
                        end=_local(day, hour) + timedelta(minutes=10),
                        interval=timedelta(minutes=1),
                        scope=scope,
                        priority=SchedulePriority.COUNTY_ACTIVE,
                        cadence=CadenceMode.COUNTY_ACTIVE,
                        reason="two-to-four-week county active window",
                        include_end=False,
                    )
                )
        elif horizon == CountyHorizon.FIVE_TO_TWELVE_WEEKS:
            actions.append(
                ScheduledAction(
                    run_at=_local(day, 8, 35),
                    kind=ActionKind.INVENTORY_CHECK,
                    scope=scope,
                    priority=SchedulePriority.COUNTY_ROUTINE,
                    cadence=CadenceMode.COUNTY_MORNING,
                    reason="five-to-twelve-week county morning check",
                )
            )
    return sort_actions(actions)


def county_plan(
    start_day: date,
    end_day: date,
    target_friday: date,
    scope: ScanScope,
    *,
    saturday_night_enabled: bool = False,
) -> tuple[ScheduledAction, ...]:
    """Combine inclusive daily county plans across a planning range."""

    if end_day < start_day:
        raise ValueError("end_day cannot precede start_day")
    actions: list[ScheduledAction] = []
    day = start_day
    while day <= end_day:
        actions.extend(
            county_daily_plan(
                day,
                target_friday,
                scope,
                saturday_night_enabled=saturday_night_enabled,
            )
        )
        day += timedelta(days=1)
    return sort_actions(actions)


def transition_cadence(
    observed_at: datetime,
    scope: ScanScope,
    *,
    duration: timedelta = timedelta(minutes=15),
    interval: timedelta = timedelta(minutes=1),
) -> tuple[ScheduledAction, ...]:
    """Schedule follow-ups after an opening appears, disappears, or returns."""

    observed = _require_aware(observed_at, "observed_at").astimezone(PACIFIC_TIME)
    if duration <= timedelta(0):
        raise ValueError("duration must be positive")
    if interval <= timedelta(0):
        raise ValueError("interval must be positive")
    return sort_actions(
        _inventory_series(
            start=_elapsed_add(observed, interval),
            end=_elapsed_add(observed, duration),
            interval=interval,
            scope=scope,
            priority=SchedulePriority.TRANSITION,
            cadence=CadenceMode.TRANSITION,
            reason="availability transition follow-up",
        )
    )


def apply_rate_limit(
    actions: Sequence[ScheduledAction],
    override: RateLimitOverride,
) -> tuple[ScheduledAction, ...]:
    """Pause matching network work and coalesce it into one retry.

    Owner warnings are local notifications and remain on time.  Only matching
    network-bound actions in ``[observed_at, not_before)`` are replaced.  If the
    original plan already has matching work exactly at ``not_before``, that work
    acts as the retry and no duplicate is added.
    """

    kept: list[ScheduledAction] = []
    deferred_by_scope: dict[ScanScope, list[ScheduledAction]] = {}
    for action in actions:
        action_instant = _instant(action.run_at)
        blocked = (
            action.network_bound
            and override.matches(action)
            and _instant(override.observed_at)
            <= action_instant
            < _instant(override.not_before)
        )
        if blocked:
            deferred_by_scope.setdefault(action.scope, []).append(action)
        else:
            kept.append(action)

    if not deferred_by_scope:
        return sort_actions(kept)

    for scope, deferred in deferred_by_scope.items():
        has_retry_at_boundary = any(
            action.network_bound
            and action.scope == scope
            and _instant(action.run_at) == _instant(override.not_before)
            for action in kept
        )
        if has_retry_at_boundary:
            continue
        highest = max(deferred, key=lambda action: int(action.priority))
        kept.append(
            ScheduledAction(
                run_at=override.not_before,
                kind=highest.kind,
                scope=scope,
                priority=highest.priority,
                cadence=CadenceMode.RATE_LIMIT,
                reason=f"retry after {override.reason}",
            )
        )
    return sort_actions(kept)


def next_action(
    actions: Sequence[ScheduledAction],
    now: datetime,
) -> ScheduledAction | None:
    """Return the next upcoming action, using priority for equal timestamps."""

    local_now = _require_aware(now, "now").astimezone(PACIFIC_TIME)
    return next(
        (
            action
            for action in sort_actions(actions)
            if _instant(action.run_at) >= _instant(local_now)
        ),
        None,
    )


def add_calendar_months(value: date | datetime, months: int) -> date | datetime:
    """Add signed calendar months, clamping only when the target month is shorter."""

    month_index = value.year * 12 + (value.month - 1) + months
    year, zero_based_month = divmod(month_index, 12)
    month = zero_based_month + 1
    day = min(value.day, monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def six_month_inventory_horizon(as_of: date | datetime) -> date | datetime:
    """Date entering a six-calendar-month booking window."""

    return add_calendar_months(as_of, 6)


def six_month_release_day(arrival: date | datetime) -> date | datetime:
    """Calendar day on which an arrival enters a six-month booking window."""

    return add_calendar_months(arrival, -6)


def filter_upcoming(
    actions: Sequence[ScheduledAction],
    now: datetime,
) -> tuple[ScheduledAction, ...]:
    """Drop elapsed actions while preserving deterministic ordering."""

    local_now = _require_aware(now, "now").astimezone(PACIFIC_TIME)
    return tuple(
        action
        for action in sort_actions(actions)
        if _instant(action.run_at) >= _instant(local_now)
    )
