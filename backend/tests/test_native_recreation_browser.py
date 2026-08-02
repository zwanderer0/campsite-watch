from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlmodel import Session, SQLModel, create_engine

from backend.app.api import routes
from backend.app.core.config import get_settings
from backend.app.models.schemas import HumanAction
from backend.app.services import action_tokens
from backend.app.services import native_recreation_browser as native_module
from backend.app.services.native_recreation_browser import (
    NativeRecreationBrowserError,
    NativeRecreationBrowserManager,
    _NativeSession,
)


class _Process:
    returncode = None
    pid = 4242


@pytest.mark.asyncio
async def test_native_start_launches_normal_chrome_with_private_profile(
    tmp_path,
    monkeypatch,
):
    settings = get_settings()
    executable = tmp_path / "Google Chrome"
    executable.write_text("")
    executable.chmod(0o700)
    monkeypatch.setattr(settings, "native_chrome_executable", str(executable))
    monkeypatch.setattr(settings, "native_chrome_profile_root", str(tmp_path / "profiles"))
    monkeypatch.setattr(settings, "native_chrome_cdp_port", 19333)

    manager = NativeRecreationBrowserManager()
    commands: list[list[str]] = []
    ready_calls = 0

    async def cdp_ready(_port: int) -> bool:
        nonlocal ready_calls
        ready_calls += 1
        return ready_calls >= 2

    async def launch(command: list[str]):
        commands.append(command)
        return _Process()

    monkeypatch.setattr(manager, "_cdp_ready", cdp_ready)
    monkeypatch.setattr(manager, "_launch_process", launch)

    result = await manager.start(
        "action-1",
        "recreation_gov",
        "https://www.recreation.gov/",
    )

    assert result == {
        "opened": True,
        "provider": "recreation_gov",
        "browser": "native_chrome",
        "verified": False,
        "reused": False,
    }
    command = commands[0]
    assert "--remote-debugging-address=127.0.0.1" in command
    assert "--remote-debugging-port=19333" in command
    assert any(arg.startswith("--user-data-dir=") for arg in command)
    forbidden = ("headless", "enable-automation", "user-agent", "proxy", "remote-debugging-port=0")
    assert not any(marker in arg.lower() for arg in command for marker in forbidden)
    profile = tmp_path / "profiles" / "recreation_gov"
    assert stat.S_IMODE(profile.stat().st_mode) == 0o700


@pytest.mark.asyncio
async def test_native_start_reuses_configured_loopback_cdp_endpoint(
    tmp_path,
    monkeypatch,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "native_chrome_profile_root", str(tmp_path / "profiles"))
    monkeypatch.setattr(settings, "native_chrome_cdp_port", 19222)
    manager = NativeRecreationBrowserManager()
    opened: list[tuple[int, str]] = []

    async def open_tab(port: int, url: str) -> None:
        opened.append((port, url))

    async def must_not_launch(_command: list[str]):
        raise AssertionError("existing configured endpoint was not reused")

    monkeypatch.setattr(manager, "_cdp_ready", lambda _port: _async_value(True))
    monkeypatch.setattr(
        manager,
        "_managed_endpoint",
        lambda _profile, _port: _async_value(True),
    )
    monkeypatch.setattr(manager, "_open_official_tab", open_tab)
    monkeypatch.setattr(manager, "_launch_process", must_not_launch)

    result = await manager.start(
        "action-recovered",
        "recreation_gov",
        "https://www.recreation.gov/",
    )

    assert result["reused"] is True
    assert opened == [(19222, "https://www.recreation.gov/")]


@pytest.mark.asyncio
async def test_native_start_refuses_unowned_local_cdp_endpoint(
    tmp_path,
    monkeypatch,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "native_chrome_profile_root", str(tmp_path / "profiles"))
    monkeypatch.setattr(settings, "native_chrome_cdp_port", 19225)
    manager = NativeRecreationBrowserManager()
    monkeypatch.setattr(manager, "_cdp_ready", lambda _port: _async_value(True))
    monkeypatch.setattr(
        manager,
        "_managed_endpoint",
        lambda _profile, _port: _async_value(False),
    )

    with pytest.raises(NativeRecreationBrowserError, match="another browser"):
        await manager.start(
            "action-unowned",
            "recreation_gov",
            "https://www.recreation.gov/",
        )


async def _async_value(value):
    return value


class _Locator:
    def __init__(self, visible: bool = False):
        self.visible = visible

    async def count(self):
        return 1 if self.visible else 0

    def nth(self, _index: int):
        return self

    async def is_visible(self):
        return self.visible


class _Page:
    url = "https://www.recreation.gov/"

    def __init__(self):
        self.front = False
        self.closed = False

    async def goto(self, url: str, **_kwargs):
        self.url = url

    async def bring_to_front(self):
        self.front = True

    def is_closed(self):
        return self.closed

    async def close(self):
        self.closed = True

    async def wait_for_timeout(self, _ms: int):
        return None

    def locator(self, _selector: str):
        return _Locator(False)

    def get_by_text(self, _pattern, exact=False):
        return _Locator(False)

    async def evaluate(self, _script: str):
        return [
            {"name": "recaccount", "value": '{"signedIn":true}'},
            {"name": "preference", "value": "tent"},
        ]


class _Context:
    def __init__(self):
        self.pages = []
        self.page = _Page()
        self.cookie_urls = None

    async def new_page(self):
        self.pages.append(self.page)
        return self.page

    async def cookies(self, urls):
        self.cookie_urls = urls
        return [
            {"name": "official", "value": "ok", "domain": ".recreation.gov"},
            {"name": "subdomain", "value": "ok", "domain": "auth.recreation.gov"},
            {"name": "unrelated", "value": "no", "domain": ".example.com"},
        ]


class _Browser:
    def __init__(self, context):
        self.contexts = [context]


class _Driver:
    def __init__(self):
        self.stopped = False

    async def stop(self):
        self.stopped = True


@pytest.mark.asyncio
async def test_finish_saves_only_official_domain_and_exact_origin(
    tmp_path,
    monkeypatch,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "native_chrome_profile_root", str(tmp_path / "profiles"))
    monkeypatch.setattr(settings, "native_chrome_cdp_port", 19223)
    manager = NativeRecreationBrowserManager()
    manager._sessions["action-save"] = _NativeSession(
        action_id="action-save",
        port=19223,
        profile_dir=tmp_path / "profiles" / "recreation_gov",
    )
    context = _Context()
    driver = _Driver()

    async def connect(_port: int):
        return driver, _Browser(context)

    async def positive(_page):
        return {
            "ok": True,
            "status": "ok",
            "detail": "same context marker",
            "indicator": "aria:User account",
        }

    monkeypatch.setattr(manager, "_cdp_ready", lambda _port: _async_value(True))
    monkeypatch.setattr(manager, "_connect", connect)
    monkeypatch.setattr(manager, "_inspect_signed_in", positive)
    auth_updates = []
    monkeypatch.setattr(
        native_module,
        "_save_auth_meta",
        lambda provider, ok, detail: auth_updates.append((provider, ok, detail)),
    )
    monkeypatch.setattr(
        native_module,
        "_session_path",
        lambda _name: tmp_path / "auth_recreation_gov.json",
    )

    result = await manager.finish("action-save")

    assert result["verified"] is True
    assert result["saved"] is True
    assert driver.stopped is True
    assert context.page.front is True
    assert context.page.closed is True
    assert context.cookie_urls == ["https://www.recreation.gov/"]
    saved_path = tmp_path / "auth_recreation_gov.json"
    state = json.loads(saved_path.read_text())
    assert [cookie["name"] for cookie in state["cookies"]] == [
        "official",
        "subdomain",
    ]
    assert state["origins"] == [
        {
            "origin": "https://www.recreation.gov",
            "localStorage": [
                {"name": "recaccount", "value": '{"signedIn":true}'},
                {"name": "preference", "value": "tent"},
            ],
        }
    ]
    assert stat.S_IMODE(saved_path.stat().st_mode) == 0o600
    assert auth_updates == [
        (
            "recreation_gov",
            True,
            "authenticated=True indicator=aria:User account "
            "method=human_native_chrome_cdp",
        )
    ]


@pytest.mark.asyncio
async def test_finish_keeps_native_chrome_open_when_evidence_is_negative(
    tmp_path,
    monkeypatch,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "native_chrome_profile_root", str(tmp_path / "profiles"))
    monkeypatch.setattr(settings, "native_chrome_cdp_port", 19224)
    manager = NativeRecreationBrowserManager()
    manager._sessions["action-fail"] = _NativeSession(
        action_id="action-fail",
        port=19224,
        profile_dir=tmp_path / "profile",
    )
    context = _Context()
    driver = _Driver()

    async def connect(_port: int):
        return driver, _Browser(context)

    async def negative(_page):
        return {
            "ok": False,
            "status": "challenge_visible",
            "detail": "Challenge is still visible.",
        }

    monkeypatch.setattr(manager, "_cdp_ready", lambda _port: _async_value(True))
    monkeypatch.setattr(manager, "_connect", connect)
    monkeypatch.setattr(manager, "_inspect_signed_in", negative)
    monkeypatch.setattr(
        native_module,
        "_session_path",
        lambda _name: tmp_path / "must-not-exist.json",
    )

    result = await manager.finish("action-fail")

    assert result["verified"] is False
    assert result["saved"] is False
    assert result["validation"]["status"] == "challenge_visible"
    assert "action-fail" in manager._sessions
    assert not (tmp_path / "must-not-exist.json").exists()
    assert driver.stopped is True


def _engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/native-routes.db")
    SQLModel.metadata.create_all(engine)
    return engine


def _action(session: Session) -> HumanAction:
    action = HumanAction(
        id="recgov-action",
        provider="recreation_gov",
        campground_external_id="232447",
        campground_name="Kirby Cove",
        action_type="sign_in",
        action_url="https://www.recreation.gov/",
    )
    session.add(action)
    session.commit()
    session.refresh(action)
    return action


@pytest.mark.asyncio
async def test_native_routes_are_token_scoped_and_positive_finish_verifies_directly(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(
        action_tokens,
        "get_or_create_action_secret",
        lambda path=None: b"n" * 48,
    )

    class _Native:
        async def start(self, action_id, provider, url):
            assert (action_id, provider, url) == (
                "recgov-action",
                "recreation_gov",
                "https://www.recreation.gov/",
            )
            return {
                "opened": True,
                "provider": provider,
                "browser": "native_chrome",
                "verified": False,
                "reused": True,
            }

        async def finish(self, action_id):
            assert action_id == "recgov-action"
            return {
                "verified": True,
                "validation": {
                    "status": "ok",
                    "detail": "same visible context",
                },
            }

    monkeypatch.setattr(routes, "native_recreation_browser", _Native())
    with Session(_engine(tmp_path)) as session:
        action = _action(session)
        token = action_tokens.issue_action_token(action.id)

        with pytest.raises(HTTPException) as unauthorized:
            await routes.start_native_recreation_browser(
                action.id,
                None,
                session,
                "bad-token",
            )
        assert unauthorized.value.status_code == 401

        started = await routes.start_native_recreation_browser(
            action.id,
            None,
            session,
            token,
        )
        assert started["opened"] is True
        finished = await routes.finish_native_recreation_browser(
            action.id,
            None,
            session,
            token,
        )
        session.refresh(action)
        assert finished["verified"] is True
        assert finished["action_needed"] is False
        assert finished["status"] == "verified"
        assert action.status == "verified"
        assert action.verified_at is not None
        with pytest.raises(HTTPException) as already_verified:
            await routes.finish_native_recreation_browser(
                action.id,
                None,
                session,
                token,
            )
        assert already_verified.value.status_code == 409


@pytest.mark.asyncio
async def test_native_route_normalizes_browser_failure_and_keeps_action_needed(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(
        action_tokens,
        "get_or_create_action_secret",
        lambda path=None: b"z" * 48,
    )

    class _BrokenNative:
        async def finish(self, _action_id):
            raise NativeRecreationBrowserError(
                "The dedicated Recreation.gov Chrome window is not running."
            )

    monkeypatch.setattr(routes, "native_recreation_browser", _BrokenNative())
    with Session(_engine(tmp_path)) as session:
        action = _action(session)
        token = action_tokens.issue_action_token(action.id)
        result = await routes.finish_native_recreation_browser(
            action.id,
            None,
            session,
            token,
        )
        session.refresh(action)

        assert result["verified"] is False
        assert result["status"] == "awaiting_verification"
        assert result["action_needed"] is True
        assert result["validation"]["status"] == "browser_unavailable"
        assert action.verification_error
