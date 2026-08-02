from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.api import routes
from backend.app.core.config import get_settings
from backend.app.models.schemas import (
    Campground,
    HumanAction,
    HumanActionStart,
    NotificationOutbox,
    Preferences,
)
from backend.app.services import action_tokens
from backend.app.services.action_tokens import verify_action_token
from backend.app.services.human_actions import (
    PRIVATE_INVENTORY_CHECK_ACTION_TYPE,
    SANTA_CLARA_PRIVATE_INVENTORY_URL,
    complete_human_action,
    ensure_human_action,
    start_human_action,
)


def _seed(session: Session) -> tuple[Campground, HumanAction]:
    campground = Campground(
        provider="san_mateo",
        external_id="memorial-park",
        park_name="Memorial Park",
        campground_name="Azalea Flat",
        booking_url="https://secure.itinio.com/sanmateo/memorial-park",
        connection_state="manual",
    )
    session.add(campground)
    session.commit()
    session.refresh(campground)
    action = ensure_human_action(
        session,
        provider=campground.provider,
        campground_external_id=campground.external_id,
        campground_name=campground.campground_name,
        action_type="human_verification",
        title="Complete the human check",
        detail="Use the private browser.",
        action_url=campground.booking_url,
    )
    return campground, action


def _test_engine(tmp_path, name: str):
    engine = create_engine(f"sqlite:///{tmp_path}/{name}.db")
    SQLModel.metadata.create_all(engine)
    return engine


def _fixed_secret(monkeypatch) -> bytes:
    secret = b"h" * 48
    monkeypatch.setattr(
        action_tokens,
        "get_or_create_action_secret",
        lambda path=None: secret,
    )
    return secret


def test_human_action_enqueues_one_private_telegram_link(tmp_path, monkeypatch):
    secret = _fixed_secret(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", True)
    monkeypatch.setattr(settings, "telegram_bot_token", "configured-for-test")
    monkeypatch.setattr(settings, "telegram_chat_id", "123")
    monkeypatch.setattr(
        settings,
        "dashboard_base_url",
        "https://campsite.private.example",
    )

    with Session(_test_engine(tmp_path, "outbox")) as session:
        campground, action = _seed(session)
        same = ensure_human_action(
            session,
            provider=campground.provider,
            campground_external_id=campground.external_id,
            campground_name=campground.campground_name,
            action_url=campground.booking_url,
        )
        assert same.id == action.id

        rows = list(session.exec(select(NotificationOutbox)).all())
        assert len(rows) == 1
        row = rows[0]
        assert row.idempotency_key == f"human-action:{action.id}:telegram:v1"
        private_url = str(row.payload["action_url"])
        parsed = urlparse(private_url)
        query = parse_qs(parsed.query)
        assert parsed.netloc == "campsite.private.example"
        assert query["verify_action"] == [action.id]
        verify_action_token(
            query["token"][0],
            expected_action_id=action.id,
            secret=secret,
        )
        assert "secure.itinio.com" not in private_url
        assert row.payload["action_label"] == "Open private verification"


def test_county_private_check_is_silent_reuses_legacy_and_uses_inventory_url(
    tmp_path,
    monkeypatch,
):
    _fixed_secret(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", True)
    monkeypatch.setattr(settings, "telegram_bot_token", "configured-for-test")
    monkeypatch.setattr(settings, "telegram_chat_id", "123")
    monkeypatch.setattr(
        settings,
        "dashboard_base_url",
        "https://campsite.private.example",
    )
    # Legacy private browsing only exists while the county park is NOT
    # live-polled; pin polling off so the developer's .env cannot leak in.
    monkeypatch.setattr(settings, "enable_network_polling", False)
    monkeypatch.setattr(settings, "permitted_polling_providers", "")
    detail = (
        "Open the private official page, complete any human verification, "
        "and inspect availability yourself. This does not enable automatic "
        "inventory or Telegram alerts."
    )

    with Session(_test_engine(tmp_path, "private-check")) as session:
        uvas = Campground(
            provider="santa_clara",
            external_id="uvas_canyon",
            park_name="Uvas Canyon County Park",
            campground_name="Uvas Canyon",
            coverage_mode="manual_check_required",
            booking_url="https://gooutsideandplay.org/",
        )
        sanborn = Campground(
            provider="santa_clara",
            external_id="sanborn",
            park_name="Sanborn County Park",
            campground_name="Sanborn",
            coverage_mode="manual_check_required",
            booking_url="https://gooutsideandplay.org/",
        )
        session.add_all([uvas, sanborn])
        session.commit()

        legacy = HumanAction(
            provider=uvas.provider,
            campground_external_id=uvas.external_id,
            campground_name=uvas.campground_name,
            action_type="human_verification",
            status="pending",
            title="Check Uvas Canyon",
            detail=detail,
            action_url=uvas.booking_url,
        )
        session.add(legacy)
        session.commit()
        session.refresh(legacy)

        reused = start_human_action(
            session,
            HumanActionStart(
                provider=uvas.provider,
                campground_external_id=uvas.external_id,
                campground_name=uvas.campground_name,
                action_type=PRIVATE_INVENTORY_CHECK_ACTION_TYPE,
                title="Check Uvas Canyon",
                detail=detail,
                action_url=uvas.booking_url,
            ),
        )
        assert reused.id == legacy.id
        assert reused.action_type == "human_verification"
        assert reused.action_url == SANTA_CLARA_PRIVATE_INVENTORY_URL

        # The existing-action start path also repairs stale homepage URLs.
        reused.action_url = uvas.booking_url
        session.add(reused)
        session.commit()
        started = routes.begin_existing_human_action(
            reused.id,
            session=session,
        )
        assert started["action_url"] == SANTA_CLARA_PRIVATE_INVENTORY_URL

        created = start_human_action(
            session,
            HumanActionStart(
                provider=sanborn.provider,
                campground_external_id=sanborn.external_id,
                campground_name=sanborn.campground_name,
                action_type="human_verification",
                title="Check Sanborn",
                detail=detail,
                action_url=sanborn.booking_url,
            ),
        )
        assert created.action_type == PRIVATE_INVENTORY_CHECK_ACTION_TYPE
        assert created.action_url == SANTA_CLARA_PRIVATE_INVENTORY_URL
        assert list(session.exec(select(NotificationOutbox)).all()) == []

        completed = routes.finish_human_action(created.id, session=session)
        assert completed["status"] == "verified"
        assert completed["verified_at"] is not None
        assert completed["note"] == (
            "Private inventory check finished. "
            "It was never a system-health failure."
        )


class _FakeVerificationBrowser:
    def __init__(self, *, challenge_still_visible: bool) -> None:
        self.challenge_still_visible = challenge_still_visible
        self.events: list[dict] = []

    async def start(self, action_id: str, provider: str, url: str) -> dict:
        assert url.startswith("https://secure.itinio.com/")
        return {
            "running": True,
            "action_id": action_id,
            "provider": provider,
            "url": url,
            "viewport": {"width": 1280, "height": 900},
        }

    async def screenshot(self, action_id: str) -> bytes:
        return b"\x89PNG\r\n\x1a\nfake"

    async def input(self, action_id: str, event: dict) -> dict:
        self.events.append(event)
        return {"running": True, "action_id": action_id}

    async def finish(self, action_id: str) -> dict:
        return {
            "saved": True,
            "provider": "san_mateo",
            "final_url": "https://secure.itinio.com/sanmateo/memorial-park",
            "challenge_still_visible": self.challenge_still_visible,
            "verification_required": True,
        }


@pytest.mark.asyncio
async def test_private_browser_api_is_token_scoped_and_freshly_rechecks_visible_challenge(
    tmp_path,
    monkeypatch,
):
    secret = _fixed_secret(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", False)
    monkeypatch.setattr(settings, "dashboard_base_url", "http://127.0.0.1:8765")
    fake_browser = _FakeVerificationBrowser(challenge_still_visible=True)
    monkeypatch.setattr(routes, "verification_browser", fake_browser)

    validations: list[str] = []

    async def blocked_validation(session, campground):
        validations.append(campground.external_id)
        return {
            "attempted": True,
            "status": "challenge_still_visible",
            "detail": "The fresh monitor browser is still blocked.",
        }

    monkeypatch.setattr(
        routes,
        "_run_independent_human_action_validation",
        blocked_validation,
    )

    with Session(_test_engine(tmp_path, "challenge")) as session:
        _, action = _seed(session)
        started = routes.begin_existing_human_action(action.id, session=session)
        token = started["action_token"]
        verify_action_token(
            token,
            expected_action_id=action.id,
            secret=secret,
        )
        deep_link = parse_qs(urlparse(started["dashboard_action_url"]).query)
        assert deep_link["verify_action"] == [action.id]
        assert deep_link["token"] == [token]

        with pytest.raises(HTTPException) as unauthorized:
            await routes.start_human_verification_browser(
                action.id,
                "not-a-token",
                session,
            )
        assert unauthorized.value.status_code == 401

        browser_status = await routes.start_human_verification_browser(
            action.id,
            None,
            session,
            token,
        )
        assert browser_status["viewport"] == {"width": 1280, "height": 900}
        frame = await routes.human_verification_browser_frame(
            action.id,
            token,
            session,
        )
        assert frame.media_type == "image/png"
        assert frame.body.startswith(b"\x89PNG")
        await routes.human_verification_browser_input(
            action.id,
            {"kind": "click", "x": 100, "y": 120},
            token,
            session,
        )
        assert fake_browser.events == [{"kind": "click", "x": 100, "y": 120}]

        finished = await routes.finish_human_verification_browser(
            action.id,
            token,
            session,
        )
        session.refresh(action)
        assert finished["action_needed"] is True
        assert finished["verified"] is False
        assert finished["healthy"] is False
        assert finished["status"] == "awaiting_verification"
        assert finished["validation"]["status"] == "challenge_still_visible"
        assert validations == ["memorial-park"]
        assert action.status == "awaiting_verification"
        assert action.verified_at is None
        assert "still blocked" in (action.verification_error or "")


@pytest.mark.asyncio
async def test_finish_only_clears_action_after_independent_validation(
    tmp_path,
    monkeypatch,
):
    _fixed_secret(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", False)
    fake_browser = _FakeVerificationBrowser(challenge_still_visible=False)
    monkeypatch.setattr(routes, "verification_browser", fake_browser)
    statuses_seen: list[str] = []

    async def successful_validation(session: Session, campground: Campground):
        action = session.exec(select(HumanAction)).one()
        statuses_seen.append(action.status)
        action.status = "verified"
        action.verified_at = datetime.utcnow()
        action.verification_error = None
        campground.connection_state = "up"
        session.add(action)
        session.add(campground)
        session.commit()
        return {
            "attempted": True,
            "status": "ok",
            "scan_run_id": 7,
            "scoped_nights": ["2026-08-01"],
            "detail": "Independent monitor validation completed.",
        }

    monkeypatch.setattr(
        routes,
        "_run_independent_human_action_validation",
        successful_validation,
    )

    with Session(_test_engine(tmp_path, "verified")) as session:
        _, action = _seed(session)
        token = routes.begin_existing_human_action(
            action.id,
            session=session,
        )["action_token"]
        await routes.start_human_verification_browser(
            action.id,
            token,
            session,
        )
        finished = await routes.finish_human_verification_browser(
            action.id,
            token,
            session,
        )
        assert statuses_seen == ["awaiting_verification"]
        assert finished["action_needed"] is False
        assert finished["verified"] is True
        assert finished["healthy"] is True
        assert finished["status"] == "verified"
        assert finished["action"]["status"] == "verified"
        assert finished["provider_state"] == "up"


@pytest.mark.asyncio
async def test_finish_preserves_saved_session_when_validation_raises(
    tmp_path,
    monkeypatch,
):
    _fixed_secret(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", False)
    fake_browser = _FakeVerificationBrowser(challenge_still_visible=False)
    monkeypatch.setattr(routes, "verification_browser", fake_browser)

    async def failed_validation(session: Session, campground: Campground):
        raise RuntimeError("provider check failed unexpectedly")

    monkeypatch.setattr(
        routes,
        "_run_independent_human_action_validation",
        failed_validation,
    )

    with Session(_test_engine(tmp_path, "validation-error")) as session:
        _, action = _seed(session)
        token = routes.begin_existing_human_action(
            action.id,
            session=session,
        )["action_token"]
        finished = await routes.finish_human_verification_browser(
            action.id,
            token,
            session,
        )
        session.refresh(action)

        assert finished["saved"] is True
        assert finished["verified"] is False
        assert finished["action_needed"] is True
        assert finished["status"] == "awaiting_verification"
        assert finished["validation"]["status"] == "validation_error"
        assert "saved session was preserved" in finished["validation"]["detail"]
        assert action.status == "awaiting_verification"
        assert action.completed_at is not None
        assert action.verified_at is None
        assert action.verification_error == finished["validation"]["detail"]


@pytest.mark.asyncio
async def test_independent_validation_respects_polling_permission_gate(
    tmp_path,
    monkeypatch,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", False)
    monkeypatch.setattr(routes, "may_poll", lambda campground: False)
    monkeypatch.setattr(
        routes,
        "disabled_reason",
        lambda provider: f"{provider} is permission-gated",
    )

    async def network_must_not_run(*args, **kwargs):
        raise AssertionError("permission-gated validation made a network call")

    monkeypatch.setattr(routes, "run_coordinated_scan", network_must_not_run)

    with Session(_test_engine(tmp_path, "permission")) as session:
        campground, _ = _seed(session)
        campground.provider = "reserve_california"
        campground.external_id = "rca:695"
        campground.booking_url = "https://www.reservecalifornia.com/"
        session.add(campground)
        session.commit()
        result = await routes._run_independent_human_action_validation(
            session,
            campground,
        )
        assert result == {
            "attempted": False,
            "status": "not_permitted",
            "detail": "reserve_california is permission-gated",
        }


@pytest.mark.asyncio
async def test_san_mateo_finish_gets_one_fresh_saved_session_probe(
    tmp_path,
    monkeypatch,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", False)
    monkeypatch.setattr(routes, "may_poll", lambda campground: False)
    calls: list[tuple[str, str]] = []

    async def saved_session_probe(url: str, *, session_name: str, wait_ms: int):
        calls.append((url, session_name))
        assert wait_ms == 750
        return SimpleNamespace(
            ok=True,
            status=200,
            error=None,
            notes=["loaded session san_mateo_shared.json", "no captcha wall"],
        )

    monkeypatch.setattr(routes, "fetch_with_captcha", saved_session_probe)

    with Session(_test_engine(tmp_path, "human-probe")) as session:
        campground, action = _seed(session)
        session.add(Preferences(id=1))
        session.commit()
        result = await routes._run_independent_human_action_validation(
            session,
            campground,
        )
        session.refresh(action)
        session.refresh(campground)

        assert result["attempted"] is True
        assert result["status"] == "ok"
        assert calls == [
            (
                "https://secure.itinio.com/sanmateo/memorial-park",
                "san_mateo_shared",
            )
        ]
        assert action.status == "verified"
        assert action.verified_at is not None
        # Clearing the page-level WAF verifies the human action, but a page
        # shell is not evidence that Memorial inventory is monitored.
        assert campground.connection_state == "manual"
        assert campground.last_scan_status == "ok"


@pytest.mark.asyncio
async def test_santa_clara_private_check_uses_saved_session_and_stays_manual(
    tmp_path,
    monkeypatch,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", False)
    monkeypatch.setattr(routes, "may_poll", lambda campground: False)
    calls: list[tuple[str, str]] = []

    async def saved_session_probe(url: str, *, session_name: str, wait_ms: int):
        calls.append((url, session_name))
        assert wait_ms == 750
        return SimpleNamespace(
            ok=True,
            status=200,
            error=None,
            notes=["loaded session auth_santa_clara.json", "no captcha wall"],
        )

    monkeypatch.setattr(routes, "fetch_with_captcha", saved_session_probe)

    with Session(_test_engine(tmp_path, "santa-clara-private-check")) as session:
        campground = Campground(
            provider="santa_clara",
            external_id="coyote_lake",
            park_name="Santa Clara County Parks",
            campground_name="Coyote Lake",
            booking_url="https://gooutsideandplay.org/",
            coverage_mode="manual_check_required",
            connection_state="manual",
        )
        session.add(campground)
        session.add(Preferences(id=1))
        session.commit()
        session.refresh(campground)
        action = ensure_human_action(
            session,
            provider=campground.provider,
            campground_external_id=campground.external_id,
            campground_name=campground.campground_name,
            action_type="human_verification",
            title="Check Coyote Lake",
            action_url=campground.booking_url,
        )

        result = await routes._run_independent_human_action_validation(
            session,
            campground,
        )
        session.refresh(action)
        session.refresh(campground)

        assert result["attempted"] is True
        assert result["status"] == "ok"
        assert "automatic inventory monitoring remains off" in result["detail"]
        assert calls == [
            ("https://gooutsideandplay.org/", "auth_santa_clara")
        ]
        assert action.status == "verified"
        assert action.verified_at is not None
        assert campground.connection_state == "manual"
        assert campground.last_scan_status == "ok"


@pytest.mark.asyncio
async def test_finish_reuses_saved_session_when_live_browser_already_closed(
    tmp_path,
    monkeypatch,
):
    _fixed_secret(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_enabled", False)
    monkeypatch.setattr(routes, "may_poll", lambda campground: False)

    class _AlreadyClosedBrowser:
        async def finish(self, action_id: str) -> dict:
            raise routes.VerificationBrowserError(
                "verification browser session is not running"
            )

    async def saved_session_probe(url: str, *, session_name: str, wait_ms: int):
        return SimpleNamespace(
            ok=True,
            status=200,
            error=None,
            notes=[f"loaded session {session_name}.json"],
        )

    monkeypatch.setattr(routes, "verification_browser", _AlreadyClosedBrowser())
    monkeypatch.setattr(routes, "fetch_with_captcha", saved_session_probe)

    with Session(_test_engine(tmp_path, "already-closed")) as session:
        campground = Campground(
            provider="santa_clara",
            external_id="coyote_lake",
            park_name="Santa Clara County Parks",
            campground_name="Coyote Lake",
            booking_url="https://gooutsideandplay.org/",
            coverage_mode="manual_check_required",
            connection_state="manual",
        )
        session.add(campground)
        session.add(Preferences(id=1))
        session.commit()
        session.refresh(campground)
        action = ensure_human_action(
            session,
            provider=campground.provider,
            campground_external_id=campground.external_id,
            campground_name=campground.campground_name,
            action_type="human_verification",
            title="Check Coyote Lake",
            action_url=campground.booking_url,
        )
        action = complete_human_action(session, action.id)
        token = action_tokens.issue_action_token(action.id)

        finished = await routes.finish_human_verification_browser(
            action.id,
            token,
            session,
        )
        session.refresh(action)

        assert finished["reused_saved_session"] is True
        assert finished["verified"] is True
        assert finished["action_needed"] is False
        assert finished["status"] == "verified"
        assert action.status == "verified"
