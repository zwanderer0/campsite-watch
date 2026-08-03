"""Regression tests for safe polling, self-healing, and human handoff behavior."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.core.config import get_settings
from backend.app.models.schemas import Campground, CoverageMode, Preferences, ScanRun
from backend.app.providers.base import ScanResult
from backend.app.services.connection_health import classify_result, update_connection_health
from backend.app.services.monitor import (
    ensure_seeded,
    reconcile_stale_scan_runs,
    run_scan,
)
from backend.app.services.polling_policy import may_poll, network_polling_enabled


def _settings_override(**values: object):
    settings = get_settings()
    original = {key: getattr(settings, key) for key in values}
    for key, value in values.items():
        setattr(settings, key, value)
    return settings, original


def _restore(settings, original: dict[str, object]) -> None:
    for key, value in original.items():
        setattr(settings, key, value)


def test_live_polling_requires_both_switch_and_provider_allowlist():
    settings, original = _settings_override(
        enable_network_polling=False,
        permitted_polling_providers="recreation_gov",
        permitted_polling_campgrounds="",
    )
    cg = Campground(provider="recreation_gov", external_id="x", park_name="P", campground_name="C")
    try:
        assert network_polling_enabled() is False
        assert may_poll(cg) is False
        settings.enable_network_polling = True
        assert network_polling_enabled() is True
        assert may_poll(cg) is True
        cg.provider = "reserve_america"
        assert may_poll(cg) is False
        # County providers poll only when explicitly allowlisted. Santa
        # Clara's camping search was verified public (2026-07-28); San Mateo
        # scans reuse an owner-solved CAPTCHA session and truthfully fail
        # (re-raising the human action) when the wall returns.
        cg.provider = "san_mateo"
        settings.permitted_polling_providers = "santa_clara"
        assert may_poll(cg) is False
        settings.permitted_polling_providers = "san_mateo"
        assert may_poll(cg) is True
        cg.provider = "santa_clara"
        settings.permitted_polling_providers = "santa_clara"
        assert may_poll(cg) is True
        settings.permitted_polling_providers = "reserve_california"
        assert may_poll(cg) is False
    finally:
        _restore(settings, original)


def test_live_polling_can_be_narrowed_to_specific_campgrounds():
    settings, original = _settings_override(
        enable_network_polling=True,
        permitted_polling_providers="reserve_california",
        permitted_polling_campgrounds="rca:695,rca:655",
    )
    portola = Campground(
        provider="reserve_california",
        external_id="rca:695",
        park_name="Portola Redwoods",
        campground_name="Portola Redwoods",
    )
    other = Campground(
        provider="reserve_california",
        external_id="rca:685",
        park_name="New Brighton",
        campground_name="New Brighton",
    )
    try:
        assert may_poll(portola) is True
        assert may_poll(other) is False
    finally:
        _restore(settings, original)


def test_official_alert_park_requires_explicit_recurring_poll_permission():
    settings, original = _settings_override(
        enable_network_polling=True,
        permitted_polling_providers="reserve_america",
        permitted_polling_campgrounds="ra:test",
    )
    campground = Campground(
        provider="reserve_america",
        external_id="ra:test",
        park_name="P",
        campground_name="C",
        coverage_mode=CoverageMode.OFFICIAL_ALERTS.value,
    )
    try:
        assert may_poll(campground) is False
        campground.attributes = {"permit_recurring_poll": True}
        assert may_poll(campground) is True
    finally:
        _restore(settings, original)


def test_human_only_page_probe_never_claims_live_inventory_health(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/manual-health.db")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        prefs = Preferences(id=1)
        campground = Campground(
            provider="san_mateo",
            external_id="azalea_flat",
            park_name="Memorial Park",
            campground_name="Azalea Flat",
            coverage_mode=CoverageMode.MANUAL_CAPTCHA.value,
        )
        session.add_all([prefs, campground])
        session.commit()
        session.refresh(campground)

        page_probe = ScanResult(
            campground_external_id=campground.external_id,
            provider=campground.provider,
            ok=True,
            coverage_mode=CoverageMode.MANUAL_CAPTCHA.value,
            notes="past AWS WAF with owner-saved session; no inventory rows",
        )
        update_connection_health(session, campground, page_probe, prefs)
        assert campground.connection_state == "manual"


def test_successful_probe_only_result_never_claims_live_inventory_health():
    campground = Campground(
        provider="santa_clara",
        external_id="sanborn",
        park_name="Santa Clara County Parks",
        campground_name="Sanborn",
        coverage_mode=CoverageMode.LOCAL_POLLING.value,
    )
    page_probe = ScanResult(
        campground_external_id=campground.external_id,
        provider=campground.provider,
        ok=True,
        coverage_mode=CoverageMode.LOCAL_POLLING.value,
        notes="portal page reachable; no structured inventory rows",
        snapshot_completeness="probe",
    )

    assert classify_result(campground, page_probe) == "manual"


def test_provider_status_separates_alert_setup_and_manual_inventory():
    from backend.app.api.routes import _cg_status

    settings, original = _settings_override(
        enable_network_polling=True,
        permitted_polling_providers="reserve_california",
        permitted_polling_campgrounds="rca:695",
    )
    reserve_america = Campground(
        id=12,
        provider="reserve_america",
        external_id="anthony_chabot",
        park_name="East Bay Regional Parks",
        campground_name="Anthony Chabot",
        coverage_mode=CoverageMode.OFFICIAL_ALERTS.value,
        official_alert_supported=True,
        official_alert_configured=False,
        connection_state="manual",
        attributes={"ra_query": "Anthony Chabot"},
    )
    memorial = Campground(
        id=19,
        provider="san_mateo",
        external_id="azalea_flat",
        park_name="San Mateo County Memorial Park",
        campground_name="Azalea Flat",
        coverage_mode=CoverageMode.MANUAL_CAPTCHA.value,
        connection_state="up",
    )
    try:
        alert_status = _cg_status(reserve_america)
        assert alert_status.id == 12
        assert alert_status.external_id == "anthony_chabot"
        assert alert_status.monitoring_state == "setup_required"
        assert alert_status.connection_state == "manual"
        assert (alert_status.alert_setup_url or "").endswith(
            "/anthony-chabot/EB/110004/overview"
        )
        assert alert_status.can_alert_telegram is False

        memorial_status = _cg_status(memorial)
        assert memorial_status.monitoring_state == "human_assisted"
        assert memorial_status.connection_state == "manual"
        assert (
            "not on the automatic inventory schedule"
            in memorial_status.monitoring_detail
        )
    finally:
        _restore(settings, original)


def test_non_live_allowlist_gap_hides_stale_probe_health():
    from backend.app.api.routes import _cg_status

    settings, original = _settings_override(
        enable_network_polling=True,
        permitted_polling_providers="reserve_california",
        permitted_polling_campgrounds="rca:695,rca:655",
    )
    campground = Campground(
        id=1,
        provider="recreation_gov",
        external_id="232491",
        park_name="Golden Gate National Recreation Area",
        campground_name="Kirby Cove",
        coverage_mode=CoverageMode.LOCAL_POLLING.value,
        connection_state="up",
        last_scan_status="ok",
        last_scan_at=datetime.utcnow() - timedelta(hours=2),
    )
    try:
        status = _cg_status(campground)
        assert status.monitoring_state == "not_scheduled"
        assert status.connection_state == "manual"
        assert status.last_scan_status == "not_scheduled"
        assert status.action_needed is None
        assert "not listed in PERMITTED_POLLING_PROVIDERS" in status.monitoring_detail
        assert "Signing in alone does not enable monitoring" in status.monitoring_detail
        assert status.can_alert_telegram is False
    finally:
        _restore(settings, original)


@pytest.mark.asyncio
async def test_bulk_auth_refresh_checks_all_configured_provider_accounts(monkeypatch):
    from backend.app.services import provider_auth

    checked: list[str] = []

    async def fake_login(provider: str):
        checked.append(provider)
        return {"ok": True, "detail": "checked"}

    monkeypatch.setattr(provider_auth, "ensure_provider_login", fake_login)

    result = await provider_auth.ensure_provider_logins()

    # Recreation.gov is deliberately excluded: monitoring runs on its public
    # availability API and nothing consumes an account session, so batch
    # logins would only create CAPTCHA challenges and sign-in actions.
    assert checked == [
        "reserve_california",
        "santa_clara",
        "reserve_america",
    ]
    assert "recreation_gov" not in checked
    assert all(result[provider]["ok"] for provider in checked)


@pytest.mark.asyncio
async def test_disabled_polling_is_truthful_noop_and_never_calls_provider(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/ops.db")
    SQLModel.metadata.create_all(engine)
    settings, original = _settings_override(
        enable_network_polling=False,
        permitted_polling_providers="",
        permitted_polling_campgrounds="",
    )
    try:
        with Session(engine) as session:
            run = await run_scan(session)
            assert run.status == "skipped"
            assert run.campgrounds_scanned == 0
            assert "network polling is disabled" in run.notes
    finally:
        _restore(settings, original)


@pytest.mark.asyncio
async def test_scan_coordinator_rejects_duplicate_request(monkeypatch):
    from backend.app.services import scan_coordinator

    started = asyncio.Event()
    release = asyncio.Event()
    fake_run = ScanRun(id=1, status="ok")

    async def fake_scan(*args, **kwargs):
        started.set()
        await release.wait()
        return fake_run

    monkeypatch.setattr(scan_coordinator, "run_scan", fake_scan)
    first = asyncio.create_task(scan_coordinator.run_coordinated_scan(Session(create_engine("sqlite://"))))
    await asyncio.wait_for(started.wait(), timeout=1)
    assert await scan_coordinator.run_coordinated_scan(Session(create_engine("sqlite://"))) is None
    release.set()
    assert await first is fake_run


def test_stale_scan_is_reconciled_after_interruption(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/stale.db")
    SQLModel.metadata.create_all(engine)
    settings, original = _settings_override(scan_stale_after_seconds=60)
    try:
        with Session(engine) as session:
            session.add(ScanRun(status="running", started_at=datetime.utcnow() - timedelta(minutes=5)))
            session.commit()
            assert reconcile_stale_scan_runs(session) == 1
            recovered = session.exec(select(ScanRun)).one()
            assert recovered.status == "interrupted"
            assert recovered.finished_at is not None
            assert "recovered_stale_run=true" in recovered.notes
    finally:
        _restore(settings, original)


def test_restart_reconciles_even_a_recent_running_scan(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/restart.db")
    SQLModel.metadata.create_all(engine)
    settings, original = _settings_override(scan_stale_after_seconds=900)
    try:
        with Session(engine) as session:
            session.add(ScanRun(status="running", started_at=datetime.utcnow()))
            session.commit()
            assert reconcile_stale_scan_runs(session, process_restarted=True) == 1
            recovered = session.exec(select(ScanRun)).one()
            assert recovered.status == "interrupted"
            assert recovered.finished_at is not None
            assert "recovered_stale_run=true" in recovered.notes
    finally:
        _restore(settings, original)


def test_connection_failure_backs_off_then_recovers_without_spamming(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/health.db")
    SQLModel.metadata.create_all(engine)
    delivered: list[str] = []
    monkeypatch.setattr(
        "backend.app.services.connection_health.deliver_system_alert",
        lambda *args, **kwargs: delivered.append(kwargs["kind"]),
    )
    with Session(engine) as session:
        prefs = Preferences(id=1, alert_on_connection_break=True)
        cg = Campground(provider="test", external_id="x", park_name="P", campground_name="C")
        session.add_all([prefs, cg])
        session.commit()
        session.refresh(cg)

        failure = ScanResult(campground_external_id="x", provider="test", ok=False, error="timeout")
        assert update_connection_health(session, cg, failure, prefs) is None
        assert cg.connection_state == "degraded"
        assert cg.next_retry_at is not None
        event = update_connection_health(session, cg, failure, prefs)
        assert event is not None and event.to_state == "down"
        # A fresh outage sets DOWN in the dashboard but must NOT buzz the
        # owner's phone: providers blip and the watcher self-heals.
        assert delivered == []

        recovered = ScanResult(campground_external_id="x", provider="test", ok=True)
        event = update_connection_health(session, cg, recovered, prefs)
        assert event is not None and event.to_state == "up"
        # No DOWN notice was sent, so no RECOVERED chatter either.
        assert delivered == []


def test_only_a_day_long_outage_notifies_the_owner(tmp_path, monkeypatch):
    """DOWN/RECOVERED pushes require a sustained outage, not a blip."""
    from datetime import timedelta

    engine = create_engine(f"sqlite:///{tmp_path}/sustained.db")
    SQLModel.metadata.create_all(engine)
    delivered: list[str] = []
    monkeypatch.setattr(
        "backend.app.services.connection_health.deliver_system_alert",
        lambda *args, **kwargs: delivered.append(kwargs["kind"]),
    )
    with Session(engine) as session:
        prefs = Preferences(id=1, alert_on_connection_break=True)
        cg = Campground(
            provider="test",
            external_id="y",
            park_name="P",
            campground_name="C",
            # Last healthy read was two days ago → a real outage.
            last_success_at=datetime.utcnow() - timedelta(days=2),
        )
        session.add_all([prefs, cg])
        session.commit()
        session.refresh(cg)

        failure = ScanResult(
            campground_external_id="y", provider="test", ok=False, error="timeout"
        )
        update_connection_health(session, cg, failure, prefs)
        event = update_connection_health(session, cg, failure, prefs)
        assert event is not None and event.to_state == "down"
        assert delivered == ["connection_down"]

        recovered = ScanResult(campground_external_id="y", provider="test", ok=True)
        update_connection_health(session, cg, recovered, prefs)
        assert delivered == ["connection_down", "connection_recovered"]


def test_human_acknowledgement_does_not_fake_monitor_recovery(tmp_path):
    from backend.app.api.routes import mark_captcha_solved

    engine = create_engine(f"sqlite:///{tmp_path}/handoff.db")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        ensure_seeded(session)
        cg = session.exec(
            select(Campground)
            .where(Campground.provider == "san_mateo")
            .where(Campground.external_id == "azalea_flat")
        ).one()
        cg.connection_state = "manual"
        cg.last_scan_status = "error"
        cg.last_error = "captcha_unsolved"
        session.add(cg)
        session.commit()

        result = mark_captcha_solved("san_mateo", "azalea_flat", session)
        session.refresh(cg)
        assert result["connection_state"] == "manual"
        assert cg.connection_state == "manual"
        assert cg.last_error == "captcha_unsolved"
        assert "owner_completed_human_check_at" in (cg.attributes or {})


def test_recreation_gov_gets_a_wider_request_gap():
    """Rec.gov 429'd repeatedly on 2026-08-02/03; it needs more spacing."""
    from types import SimpleNamespace

    from backend.app.providers.http_client import _provider_gap_seconds

    settings = SimpleNamespace(min_provider_gap_seconds=1.25)
    assert _provider_gap_seconds("recreation_gov", settings) == 5.0
    # Other providers keep the global default.
    assert _provider_gap_seconds("santa_clara", settings) == 1.25
    # A larger global default always wins over the override.
    assert _provider_gap_seconds(
        "recreation_gov", SimpleNamespace(min_provider_gap_seconds=9.0)
    ) == 9.0


class _FakeResponse:
    def __init__(self, status_code: int, headers: dict | None = None):
        self.status_code = status_code
        self.headers = headers or {}


class _FakeClient:
    """Stands in for httpx.AsyncClient, replaying a queue of responses."""

    queue: list = []
    calls = 0

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def request(self, *a, **kw):
        type(self).calls += 1
        return type(self).queue.pop(0)


def _install_fake_http(monkeypatch, responses):
    """Wire in the fake client and make sleeps instant but recorded."""
    from backend.app.providers import http_client as hc

    _FakeClient.queue = list(responses)
    _FakeClient.calls = 0
    monkeypatch.setattr(hc.httpx, "AsyncClient", _FakeClient)
    hc._last_call.clear()
    hc._cooldown_until.clear()

    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(hc.asyncio, "sleep", fake_sleep)
    return hc, slept


def test_a_429_is_retried_rather_than_failing_the_park(monkeypatch):
    """A throttle should cost time, not show the owner a broken campground."""
    import asyncio as _asyncio

    hc, _ = _install_fake_http(
        monkeypatch, [_FakeResponse(429), _FakeResponse(200)]
    )

    resp = _asyncio.run(
        hc.polite_request("GET", "https://example.test", provider_key="recreation_gov")
    )

    assert resp.status_code == 200
    assert _FakeClient.calls == 2


def test_retry_after_header_is_honoured(monkeypatch):
    """When the server states how long to wait, use its number, not ours."""
    import asyncio as _asyncio

    hc, slept = _install_fake_http(
        monkeypatch,
        [_FakeResponse(429, {"Retry-After": "17"}), _FakeResponse(200)],
    )

    _asyncio.run(
        hc.polite_request("GET", "https://example.test", provider_key="recreation_gov")
    )

    assert any(abs(s - 17.0) < 1.0 for s in slept), slept


def test_a_429_slows_the_whole_provider_not_just_one_request(monkeypatch):
    """Rate limits are keyed on our IP, so every later call must back off."""
    import asyncio as _asyncio

    hc, _ = _install_fake_http(
        monkeypatch, [_FakeResponse(429), _FakeResponse(200)]
    )

    _asyncio.run(
        hc.polite_request("GET", "https://example.test", provider_key="recreation_gov")
    )

    assert hc._cooldown_until.get("recreation_gov", 0.0) > 0.0


def test_retries_are_bounded(monkeypatch):
    """A persistently throttled provider must give up, not spin forever."""
    import asyncio as _asyncio

    hc, _ = _install_fake_http(monkeypatch, [_FakeResponse(429)] * 10)

    resp = _asyncio.run(
        hc.polite_request("GET", "https://example.test", provider_key="recreation_gov")
    )

    assert resp.status_code == 429
    assert _FakeClient.calls == hc.MAX_RETRIES + 1


def test_ordinary_errors_are_not_retried(monkeypatch):
    """A 404 is an answer, not a throttle; retrying it just wastes budget."""
    import asyncio as _asyncio

    hc, _ = _install_fake_http(monkeypatch, [_FakeResponse(404), _FakeResponse(200)])

    resp = _asyncio.run(
        hc.polite_request("GET", "https://example.test", provider_key="recreation_gov")
    )

    assert resp.status_code == 404
    assert _FakeClient.calls == 1
