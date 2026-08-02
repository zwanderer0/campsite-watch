from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.app.services import provider_auth


class _Locator:
    def __init__(self, *, visible: bool = False, text: str = "") -> None:
        self.visible = visible
        self.text = text

    @property
    def first(self) -> "_Locator":
        return self

    def nth(self, _index: int) -> "_Locator":
        return self

    async def count(self) -> int:
        return int(self.visible)

    async def is_visible(self) -> bool:
        return self.visible

    async def inner_text(self) -> str:
        return self.text


class _ReserveAmericaAccountPage:
    def __init__(self) -> None:
        self.url = "about:blank"
        self.requested_url = ""
        self.frames: list = []

    async def goto(self, url: str, **_kwargs) -> None:
        self.requested_url = url
        self.url = url

    async def wait_for_timeout(self, _milliseconds: int) -> None:
        return None

    def locator(self, selector: str) -> _Locator:
        if selector == "body":
            return _Locator(text="My account dashboard")
        return _Locator()

    def get_by_role(self, _role: str, *, name: str) -> _Locator:
        assert name in {"Log Out", "Sign Out"}
        return _Locator()

    def get_by_text(self, text: str, *, exact: bool) -> _Locator:
        assert exact is True
        assert text == "My Reservations"
        return _Locator()


class _Context:
    def __init__(self, page: _ReserveAmericaAccountPage) -> None:
        self.page = page

    async def new_page(self) -> _ReserveAmericaAccountPage:
        return self.page

    async def storage_state(self) -> dict:
        return {
            "cookies": [{"name": "ra-session", "value": "owner-session"}],
            "origins": [],
        }


class _Browser:
    def __init__(self, context: _Context) -> None:
        self.context = context
        self.closed = False

    async def new_context(self, **_kwargs) -> _Context:
        return self.context

    async def close(self) -> None:
        self.closed = True


class _Playwright:
    def __init__(self, browser: _Browser) -> None:
        self.chromium = SimpleNamespace(launch=self._launch)
        self.browser = browser

    async def _launch(self, **_kwargs) -> _Browser:
        return self.browser


class _PlaywrightManager:
    def __init__(self, browser: _Browser) -> None:
        self.playwright = _Playwright(browser)

    async def __aenter__(self) -> _Playwright:
        return self.playwright

    async def __aexit__(self, *_args) -> None:
        return None


@pytest.mark.asyncio
async def test_reserveamerica_validation_targets_protected_account_page(monkeypatch):
    seen: list[str] = []

    async def fake_login_generic(**kwargs):
        seen.append(kwargs["start_url"])
        return {"ok": True}

    monkeypatch.setattr(
        provider_auth,
        "get_settings",
        lambda: SimpleNamespace(
            reserveamerica_user="owner@example.test",
            reserveamerica_password="not-a-real-password",
            reserveamerica_browser_headless=True,
        ),
    )
    monkeypatch.setattr(provider_auth, "_login_generic", fake_login_generic)

    await provider_auth.ensure_provider_login(
        "reserve_america",
        validate_only=True,
    )
    await provider_auth.ensure_provider_login(
        "reserve_america",
        validate_only=False,
    )

    assert seen == [
        "https://www.reserveamerica.com/explore/my-account/dashboard",
        "https://www.reserveamerica.com/signin",
    ]


@pytest.mark.asyncio
async def test_validate_only_accepts_reserveamerica_protected_account_page(
    tmp_path,
    monkeypatch,
):
    import playwright.async_api as playwright_api

    session_path = tmp_path / "auth_reserve_america.json"
    session_path.write_text(json.dumps({"cookies": [], "origins": []}))
    page = _ReserveAmericaAccountPage()
    browser = _Browser(_Context(page))

    monkeypatch.setattr(
        playwright_api,
        "async_playwright",
        lambda: _PlaywrightManager(browser),
    )
    monkeypatch.setattr(
        provider_auth,
        "get_settings",
        lambda: SimpleNamespace(browser_headless=True),
    )
    monkeypatch.setattr(
        provider_auth,
        "_session_path",
        lambda _name: session_path,
    )
    monkeypatch.setattr(
        provider_auth,
        "_save_auth_meta",
        lambda *_args, **_kwargs: None,
    )

    result = await provider_auth._login_generic(
        session_name="auth_reserve_america",
        provider="reserve_america",
        start_url="https://www.reserveamerica.com/explore/my-account/dashboard",
        username="owner@example.test",
        password="not-a-real-password",
        user_selectors=['input[name="email"]'],
        pass_selectors=['input[name="password"]'],
        login_link_texts=[],
        validate_only=True,
    )

    assert result["ok"] is True
    assert page.requested_url.endswith("/explore/my-account/dashboard")
    assert result["session_state_saved"] is True
    assert "reserve_america:account-dashboard" in result["detail"]
    assert browser.closed is True
    assert "owner-session" in session_path.read_text()
