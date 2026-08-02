"""Fake-clock tests for provider-specific monitoring cadence planning."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from backend.app.scheduler.planner import (
    ActionKind,
    CadenceMode,
    CountyHorizon,
    PACIFIC_TIME,
    RateLimitOverride,
    ScanScope,
    SchedulePriority,
    ScheduledAction,
    add_calendar_months,
    apply_rate_limit,
    county_daily_plan,
    county_horizon,
    next_action,
    reserve_california_inventory_window_plan,
    reserve_california_release_plan,
    routine_cadence,
    six_month_inventory_horizon,
    six_month_release_day,
    transition_cadence,
)


@pytest.fixture
def reserve_scope() -> ScanScope:
    return ScanScope(
        provider="reserve_california",
        park_ids=("portola_redwoods", "henry_cowell"),
        arrival_date=date(2026, 9, 18),
        departure_date=date(2026, 9, 20),
    )


@pytest.fixture
def county_scope() -> ScanScope:
    return ScanScope(
        provider="san_mateo",
        park_ids=("azalea_flat", "sequoia_flat"),
        arrival_date=date(2026, 8, 7),
        departure_date=date(2026, 8, 9),
    )


def test_reserve_california_release_phases_are_exact(reserve_scope: ScanScope):
    plan = reserve_california_release_plan(date(2026, 7, 28), reserve_scope)

    warnings = [a for a in plan if a.kind == ActionKind.OWNER_WARNING]
    assert [(a.run_at.hour, a.run_at.minute) for a in warnings] == [(7, 30), (7, 55)]
    assert all(a.priority == SchedulePriority.OWNER_WARNING for a in warnings)

    at_755 = [a for a in plan if a.run_at == datetime(2026, 7, 28, 7, 55, tzinfo=PACIFIC_TIME)]
    assert [a.kind for a in at_755] == [
        ActionKind.OWNER_WARNING,
        ActionKind.AUTH_PREFLIGHT,
    ]

    burst = [a for a in plan if a.cadence == CadenceMode.RELEASE_BURST]
    assert len(burst) == 26
    assert burst[0].run_at == datetime(2026, 7, 28, 7, 59, 55, tzinfo=PACIFIC_TIME)
    assert burst[-1].run_at == datetime(2026, 7, 28, 8, 2, tzinfo=PACIFIC_TIME)
    assert all(
        right.run_at - left.run_at == timedelta(seconds=5)
        for left, right in zip(burst, burst[1:])
    )

    followup = [a for a in plan if a.cadence == CadenceMode.RELEASE_FOLLOWUP]
    assert len(followup) == 24
    assert followup[0].run_at == datetime(2026, 7, 28, 8, 2, 20, tzinfo=PACIFIC_TIME)
    assert followup[-1].run_at == datetime(2026, 7, 28, 8, 10, tzinfo=PACIFIC_TIME)
    assert all(
        right.run_at - left.run_at == timedelta(seconds=20)
        for left, right in zip(followup, followup[1:])
    )

    late = [a for a in plan if a.cadence == CadenceMode.RELEASE_LATE_CHECK]
    assert [(a.run_at.hour, a.run_at.minute) for a in late] == [(8, 15), (8, 30)]

    routine = [a for a in plan if a.cadence == CadenceMode.ROUTINE]
    assert len(routine) == 30
    assert routine[0].run_at == datetime(2026, 7, 28, 9, 0, tzinfo=PACIFIC_TIME)
    assert routine[-1].run_at == datetime(2026, 7, 28, 23, 30, tzinfo=PACIFIC_TIME)
    assert len({a.idempotency_key for a in plan}) == len(plan)


def test_release_plan_uses_pacific_daylight_and_standard_offsets(
    reserve_scope: ScanScope,
):
    summer = reserve_california_release_plan(
        date(2026, 7, 28), reserve_scope, include_routine=False
    )
    winter = reserve_california_release_plan(
        date(2026, 1, 28), reserve_scope, include_routine=False
    )
    assert summer[0].run_at.utcoffset() == timedelta(hours=-7)
    assert winter[0].run_at.utcoffset() == timedelta(hours=-8)


def test_inventory_window_plan_is_bounded_and_never_claims_cancellation(
    reserve_scope: ScanScope,
):
    plan = reserve_california_inventory_window_plan(
        date(2026, 7, 31),
        reserve_scope,
    )

    assert len(plan) == 4
    assert all(action.kind != ActionKind.OWNER_WARNING for action in plan)
    assert [action.kind for action in plan[:2]] == [
        ActionKind.AUTH_PREFLIGHT,
        ActionKind.INVENTORY_CHECK,
    ]
    assert plan[0].run_at == datetime(
        2026, 7, 31, 7, 55, tzinfo=PACIFIC_TIME
    )
    assert plan[1].run_at == datetime(
        2026, 7, 31, 8, 0, tzinfo=PACIFIC_TIME
    )
    assert plan[-1].run_at == datetime(
        2026, 7, 31, 8, 30, tzinfo=PACIFIC_TIME
    )
    assert all(action.cadence != CadenceMode.ROUTINE for action in plan)
    assert [action.cadence for action in plan[1:]] == [
        CadenceMode.OFFICIAL_FEED,
        CadenceMode.OFFICIAL_FEED,
        CadenceMode.OFFICIAL_FEED,
    ]


def test_county_horizon_bands_and_validation():
    target = date(2026, 8, 7)  # Friday
    assert county_horizon(date(2026, 8, 3), target) == CountyHorizon.NEXT_WEEKEND
    assert county_horizon(date(2026, 7, 10), target) == CountyHorizon.TWO_TO_FOUR_WEEKS
    assert county_horizon(date(2026, 6, 26), target) == CountyHorizon.FIVE_TO_TWELVE_WEEKS
    assert county_horizon(date(2026, 7, 27), target) == CountyHorizon.OUTSIDE
    with pytest.raises(ValueError, match="Friday"):
        county_horizon(date(2026, 7, 1), date(2026, 8, 8))


def test_county_two_to_four_week_windows_are_ten_checks_each(
    county_scope: ScanScope,
):
    plan = county_daily_plan(date(2026, 7, 10), date(2026, 8, 7), county_scope)
    assert len(plan) == 20
    assert all(a.cadence == CadenceMode.COUNTY_ACTIVE for a in plan)
    assert plan[0].run_at == datetime(2026, 7, 10, 8, 0, tzinfo=PACIFIC_TIME)
    assert plan[9].run_at == datetime(2026, 7, 10, 8, 9, tzinfo=PACIFIC_TIME)
    assert plan[10].run_at == datetime(2026, 7, 10, 19, 0, tzinfo=PACIFIC_TIME)
    assert plan[-1].run_at == datetime(2026, 7, 10, 19, 9, tzinfo=PACIFIC_TIME)


def test_county_five_to_twelve_week_and_next_weekend_times(
    county_scope: ScanScope,
):
    target = date(2026, 8, 7)
    far = county_daily_plan(date(2026, 6, 26), target, county_scope)
    assert len(far) == 1
    assert far[0].run_at == datetime(2026, 6, 26, 8, 35, tzinfo=PACIFIC_TIME)
    assert far[0].cadence == CadenceMode.COUNTY_MORNING

    thursday = county_daily_plan(date(2026, 8, 6), target, county_scope)
    assert [(a.run_at.hour, a.run_at.minute) for a in thursday] == [
        (8, 0),
        (12, 0),
        (17, 0),
        (20, 0),
    ]
    friday = county_daily_plan(date(2026, 8, 7), target, county_scope)
    assert [(a.run_at.hour, a.run_at.minute) for a in friday] == [
        (7, 0),
        (9, 0),
        (11, 0),
        (14, 0),
    ]
    assert county_daily_plan(date(2026, 8, 8), target, county_scope) == ()
    saturday = county_daily_plan(
        date(2026, 8, 8),
        target,
        county_scope,
        saturday_night_enabled=True,
    )
    assert len(saturday) == 1
    assert saturday[0].run_at == datetime(2026, 8, 8, 7, 30, tzinfo=PACIFIC_TIME)


def test_transition_adds_fifteen_followups_without_repeating_detection(
    county_scope: ScanScope,
):
    observed = datetime(2026, 7, 27, 13, 4, 22, tzinfo=PACIFIC_TIME)
    plan = transition_cadence(observed, county_scope)
    assert len(plan) == 15
    assert plan[0].run_at == observed + timedelta(minutes=1)
    assert plan[-1].run_at == observed + timedelta(minutes=15)
    assert all(a.priority == SchedulePriority.TRANSITION for a in plan)


def test_elapsed_cadence_stays_sixty_seconds_across_dst_fallback(
    county_scope: ScanScope,
):
    observed = datetime(
        2026, 11, 1, 1, 58, tzinfo=PACIFIC_TIME, fold=0
    )  # first 01:58, PDT
    plan = transition_cadence(
        observed,
        county_scope,
        duration=timedelta(minutes=3),
        interval=timedelta(minutes=1),
    )
    assert len(plan) == 3
    utc_times = [action.run_at.astimezone(timezone.utc) for action in plan]
    assert utc_times[0] - observed.astimezone(timezone.utc) == timedelta(minutes=1)
    assert all(
        right - left == timedelta(minutes=1)
        for left, right in zip(utc_times, utc_times[1:])
    )
    assert plan[-1].run_at.fold == 1


def test_rate_limit_overrides_network_cadence_but_not_owner_warning(
    reserve_scope: ScanScope,
):
    def action(
        second: int,
        *,
        kind: ActionKind = ActionKind.INVENTORY_CHECK,
        priority: SchedulePriority = SchedulePriority.RELEASE_BURST,
    ) -> ScheduledAction:
        return ScheduledAction(
            run_at=datetime(2026, 7, 28, 8, 0, second, tzinfo=PACIFIC_TIME),
            kind=kind,
            scope=reserve_scope,
            priority=priority,
            cadence=(
                CadenceMode.RELEASE_WARNING
                if kind == ActionKind.OWNER_WARNING
                else CadenceMode.RELEASE_BURST
            ),
            reason="test",
        )

    actions = (
        action(5),
        action(10),
        action(15),
        action(20),
        action(25),
        action(20, kind=ActionKind.OWNER_WARNING, priority=SchedulePriority.OWNER_WARNING),
    )
    override = RateLimitOverride.from_retry_after(
        provider="reserve_california",
        observed_at=datetime(2026, 7, 28, 8, 0, 12, tzinfo=PACIFIC_TIME),
        retry_after_seconds=10,
        scope=reserve_scope,
        reason="HTTP 429",
    )
    updated = apply_rate_limit(actions, override)

    assert any(
        a.kind == ActionKind.OWNER_WARNING and a.run_at.second == 20 for a in updated
    )
    assert not any(
        a.network_bound and a.run_at.second in {15, 20} for a in updated
    )
    retry = [a for a in updated if a.cadence == CadenceMode.RATE_LIMIT]
    assert len(retry) == 1
    assert retry[0].run_at.second == 22
    assert retry[0].priority == SchedulePriority.RELEASE_BURST
    assert any(a.network_bound and a.run_at.second == 25 for a in updated)


def test_provider_rate_limit_keeps_scopes_separate(reserve_scope: ScanScope):
    other_scope = ScanScope(
        provider="reserve_california",
        park_ids=("samuel_p_taylor",),
        arrival_date=reserve_scope.arrival_date,
        departure_date=reserve_scope.departure_date,
    )
    run_at = datetime(2026, 7, 28, 8, 0, 15, tzinfo=PACIFIC_TIME)
    actions = tuple(
        ScheduledAction(
            run_at=run_at,
            kind=ActionKind.INVENTORY_CHECK,
            scope=scope,
            priority=SchedulePriority.RELEASE_BURST,
            cadence=CadenceMode.RELEASE_BURST,
            reason="test",
        )
        for scope in (reserve_scope, other_scope)
    )
    override = RateLimitOverride.from_retry_after(
        provider="reserve_california",
        observed_at=datetime(2026, 7, 28, 8, 0, 12, tzinfo=PACIFIC_TIME),
        retry_after_seconds=10,
    )
    retries = [
        action
        for action in apply_rate_limit(actions, override)
        if action.cadence == CadenceMode.RATE_LIMIT
    ]
    assert len(retries) == 2
    assert {action.scope for action in retries} == {reserve_scope, other_scope}


def test_routine_cadence_can_continue_after_release_day(reserve_scope: ScanScope):
    start = datetime(2026, 7, 29, 0, 0, tzinfo=PACIFIC_TIME)
    end = datetime(2026, 7, 29, 2, 0, tzinfo=PACIFIC_TIME)
    plan = routine_cadence(start, end, reserve_scope)
    assert [action.run_at.minute for action in plan] == [0, 30, 0, 30]
    assert [action.run_at.hour for action in plan] == [0, 0, 1, 1]


def test_next_action_converts_clock_and_honors_priority(reserve_scope: ScanScope):
    when = datetime(2026, 7, 28, 8, 0, tzinfo=PACIFIC_TIME)
    routine = ScheduledAction(
        run_at=when,
        kind=ActionKind.INVENTORY_CHECK,
        scope=reserve_scope,
        priority=SchedulePriority.ROUTINE,
        cadence=CadenceMode.ROUTINE,
        reason="routine",
    )
    urgent = ScheduledAction(
        run_at=when,
        kind=ActionKind.AUTH_PREFLIGHT,
        scope=reserve_scope,
        priority=SchedulePriority.RELEASE_PREFLIGHT,
        cadence=CadenceMode.RELEASE_PREFLIGHT,
        reason="urgent",
    )
    now_utc = datetime(2026, 7, 28, 14, 59, 59, tzinfo=timezone.utc)
    assert next_action((routine, urgent), now_utc) is urgent


def test_calendar_month_math_clamps_end_of_month_and_preserves_datetime():
    assert six_month_inventory_horizon(date(2026, 1, 31)) == date(2026, 7, 31)
    assert six_month_inventory_horizon(date(2025, 8, 31)) == date(2026, 2, 28)
    assert six_month_release_day(date(2026, 8, 31)) == date(2026, 2, 28)
    assert add_calendar_months(date(2024, 8, 31), 6) == date(2025, 2, 28)

    source = datetime(2026, 8, 31, 8, 0, 5, tzinfo=PACIFIC_TIME)
    shifted = add_calendar_months(source, -6)
    assert shifted == datetime(2026, 2, 28, 8, 0, 5, tzinfo=PACIFIC_TIME)
    assert shifted.tzinfo is PACIFIC_TIME


def test_scope_is_hashable_normalized_and_rejects_invalid_dates():
    scope = ScanScope(
        provider=" Reserve_California ",
        park_ids=("portola", "portola", "henry"),
        arrival_date=date(2026, 9, 18),
        departure_date=date(2026, 9, 20),
    )
    assert scope.provider == "reserve_california"
    assert scope.park_ids == ("portola", "henry")
    assert hash(scope)
    with pytest.raises(ValueError, match="after arrival"):
        ScanScope(
            provider="x",
            park_ids=("p",),
            arrival_date=date(2026, 9, 18),
            departure_date=date(2026, 9, 18),
        )
