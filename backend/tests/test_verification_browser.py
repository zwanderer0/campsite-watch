from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.services.browser_session import _write_private_json
from backend.app.services import verification_browser as verification_browser_module
from backend.app.services.verification_browser import (
    _preparation_flags_from_meta,
    _guard_provider_navigation,
    VerificationBrowserManager,
    VerificationBrowserError,
    validate_action_url,
)


@pytest.mark.parametrize(
    ("provider", "url"),
    [
        ("san_mateo", "https://secure.itinio.com/sanmateo/memorial-park"),
        ("reserve_california", "https://www.reservecalifornia.com/Web/"),
        ("recreation_gov", "https://www.recreation.gov/camping/campgrounds/1"),
        ("santa_clara", "https://gooutsideandplay.org/"),
        ("reserve_america", "https://www.reserveamerica.com/"),
    ],
)
def test_verification_browser_allows_only_provider_official_hosts(provider, url):
    assert validate_action_url(provider, url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://secure.itinio.com/sanmateo/memorial-park",
        "https://secure.itinio.com.evil.example/",
        "file:///etc/passwd",
        "https://user:pass@secure.itinio.com/",
    ],
)
def test_verification_browser_rejects_unsafe_urls(url):
    with pytest.raises(VerificationBrowserError):
        validate_action_url("san_mateo", url)


def test_browser_session_material_is_private(tmp_path):
    target = tmp_path / "sessions" / "saved.json"
    _write_private_json(target, {"cookies": [{"name": "private"}]})
    assert target.stat().st_mode & 0o777 == 0o600


def test_saved_two_step_login_flags_carry_into_human_handoff():
    assert _preparation_flags_from_meta(
        {
            "user_filled": True,
            "pass_filled": False,
            "next_attempted": True,
            "submitted": False,
        }
    ) == (True, True)
    assert _preparation_flags_from_meta(
        {
            "credentials_prefilled": True,
            "sign_in_submitted": True,
        }
    ) == (True, True)


@pytest.mark.asyncio
async def test_browser_cleanup_survives_an_already_closed_driver():
    calls: list[str] = []

    class _Closer:
        def __init__(self, name: str, fails: bool = False) -> None:
            self.name = name
            self.fails = fails

        async def close(self) -> None:
            calls.append(self.name)
            if self.fails:
                raise RuntimeError("connection already closed")

    class _Playwright:
        async def stop(self) -> None:
            calls.append("playwright")

    manager = VerificationBrowserManager()
    manager._sessions["action-1"] = SimpleNamespace(  # noqa: SLF001
        context=_Closer("context"),
        browser=_Closer("browser", fails=True),
        playwright=_Playwright(),
    )

    await manager.close("action-1")

    assert calls == ["context", "browser", "playwright"]
    assert "action-1" not in manager._sessions  # noqa: SLF001


class _FakePage:
    def __init__(self, url: str, *, close_on_click: bool = False) -> None:
        self.url = url
        self.closed = False
        self.close_on_click = close_on_click
        self.mouse = SimpleNamespace(click=self._click, wheel=self._wheel)
        self.keyboard = SimpleNamespace()
        self.clicks: list[tuple[float, float]] = []
        self.scrolls: list[tuple[float, float]] = []

    def is_closed(self) -> bool:
        return self.closed

    async def _click(self, x: float, y: float) -> None:
        self.clicks.append((x, y))
        if self.close_on_click:
            self.closed = True

    async def _wheel(self, x: float, y: float) -> None:
        self.scrolls.append((x, y))

    async def wait_for_timeout(self, milliseconds: int) -> None:
        assert milliseconds >= 0

    async def screenshot(self, **_kwargs) -> bytes:
        if self.closed:
            raise RuntimeError("target page has been closed")
        return b"png"

    async def content(self) -> str:
        if self.closed:
            raise RuntimeError("target page has been closed")
        return "<html><body>Account dashboard</body></html>"

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_allowed_provider_popup_becomes_active_without_discarding_fallback():
    original = _FakePage("https://www.reserveamerica.com/")
    popup = _FakePage("https://www.reserveamerica.com/my-account")
    manager = VerificationBrowserManager()
    session = SimpleNamespace(
        provider="reserve_america",
        page=original,
        context=SimpleNamespace(pages=[original, popup]),
    )

    await manager._promote_allowed_popup(session)  # noqa: SLF001

    assert session.page is popup
    assert original.closed is False
    assert popup.closed is False


@pytest.mark.asyncio
async def test_off_provider_popup_is_closed_without_replacing_active_page():
    original = _FakePage("https://www.reserveamerica.com/")
    popup = _FakePage("https://phishing.example/login")
    manager = VerificationBrowserManager()
    session = SimpleNamespace(
        provider="reserve_america",
        page=original,
        context=SimpleNamespace(pages=[original, popup]),
    )

    await manager._promote_allowed_popup(session)  # noqa: SLF001

    assert session.page is original
    assert original.closed is False
    assert popup.closed is True


@pytest.mark.asyncio
async def test_click_input_promotes_allowed_popup_instead_of_closing_it():
    original = _FakePage("https://www.reserveamerica.com/")
    popup = _FakePage("https://www.reserveamerica.com/member/my-alerts")
    manager = VerificationBrowserManager()
    session = SimpleNamespace(
        provider="reserve_america",
        page=original,
        context=SimpleNamespace(pages=[original, popup]),
        credentials_prefilled=False,
        sign_in_submitted=False,
    )
    manager._sessions["reserve-alert"] = session  # noqa: SLF001

    result = await manager.input(
        "reserve-alert",
        {"kind": "click", "x": 320, "y": 240},
    )

    assert original.clicks == [(320.0, 240.0)]
    assert original.closed is False
    assert popup.closed is False
    assert session.page is popup
    assert result["url"] == popup.url


@pytest.mark.asyncio
async def test_scroll_input_uses_browser_wheel():
    page = _FakePage("https://www.reserveamerica.com/signin")
    manager = VerificationBrowserManager()
    manager._sessions["reserve-scroll"] = SimpleNamespace(  # noqa: SLF001
        provider="reserve_america",
        page=page,
        context=SimpleNamespace(pages=[page]),
        credentials_prefilled=True,
        sign_in_submitted=True,
    )

    result = await manager.input(
        "reserve-scroll",
        {"kind": "scroll", "delta_y": -720},
    )

    assert page.scrolls == [(0, -720.0)]
    assert result["url"] == page.url


@pytest.mark.asyncio
async def test_self_closing_sign_in_popup_returns_to_authenticated_account_page():
    account_page = _FakePage(
        "https://www.reserveamerica.com/explore/my-account/dashboard"
    )
    sign_in_popup = _FakePage(
        "https://www.reserveamerica.com/signin",
        close_on_click=True,
    )
    manager = VerificationBrowserManager()
    session = SimpleNamespace(
        provider="reserve_america",
        page=sign_in_popup,
        context=SimpleNamespace(pages=[account_page, sign_in_popup]),
        credentials_prefilled=True,
        sign_in_submitted=True,
    )
    manager._sessions["reserve-sign-in"] = session  # noqa: SLF001

    result = await manager.input(
        "reserve-sign-in",
        {"kind": "click", "x": 320, "y": 240},
    )

    assert sign_in_popup.closed is True
    assert account_page.closed is False
    assert session.page is account_page
    assert result["url"].endswith("/explore/my-account/dashboard")


@pytest.mark.asyncio
async def test_closed_page_becomes_recoverable_browser_error_not_raw_target_closed():
    manager = VerificationBrowserManager()
    page = _FakePage("https://www.reserveamerica.com/signin")
    page.closed = True
    manager._sessions["closed"] = SimpleNamespace(  # noqa: SLF001
        provider="reserve_america",
        page=page,
        context=SimpleNamespace(pages=[]),
        credentials_prefilled=True,
        sign_in_submitted=True,
    )

    with pytest.raises(VerificationBrowserError, match="page ended"):
        await manager.screenshot("closed")


class _FinishContext:
    def __init__(self, pages: list[_FakePage]) -> None:
        self.pages = pages
        self.closed = False

    async def storage_state(self) -> dict:
        return {
            "cookies": [{"name": "ra-session", "value": "owner-session"}],
            "origins": [],
        }

    async def cookies(self) -> list[dict]:
        return [{"name": "ra-session", "value": "owner-session"}]

    async def close(self) -> None:
        self.closed = True


class _FinishBrowser:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _FinishPlaywright:
    def __init__(self) -> None:
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


@pytest.mark.asyncio
async def test_finish_saves_authenticated_fallback_when_sign_in_popup_closed(
    tmp_path,
    monkeypatch,
):
    account_page = _FakePage(
        "https://www.reserveamerica.com/explore/my-account/dashboard"
    )
    closed_popup = _FakePage("https://www.reserveamerica.com/signin")
    closed_popup.closed = True
    context = _FinishContext([account_page])
    browser = _FinishBrowser()
    playwright = _FinishPlaywright()
    manager = VerificationBrowserManager()
    manager._sessions["finish-ra"] = SimpleNamespace(  # noqa: SLF001
        provider="reserve_america",
        page=closed_popup,
        url="https://www.reserveamerica.com/signin",
        context=context,
        browser=browser,
        playwright=playwright,
        credentials_prefilled=True,
        sign_in_submitted=True,
        last_used_monotonic=0.0,
    )
    session_path = tmp_path / "auth_reserve_america.json"
    monkeypatch.setattr(
        verification_browser_module,
        "_session_path",
        lambda _name: session_path,
    )

    result = await manager.finish("finish-ra")

    assert result["saved"] is True
    assert result["page_recovered"] is True
    assert result["final_url"].endswith("/explore/my-account/dashboard")
    assert result["challenge_still_visible"] is False
    assert "owner-session" in session_path.read_text()
    assert context.closed is True
    assert browser.closed is True
    assert playwright.stopped is True
    assert "finish-ra" not in manager._sessions  # noqa: SLF001


class _FakeRoute:
    def __init__(self) -> None:
        self.result = ""

    async def abort(self, reason: str) -> None:
        self.result = f"abort:{reason}"

    async def continue_(self) -> None:
        self.result = "continue"


@pytest.mark.asyncio
async def test_top_level_popup_navigation_keeps_the_provider_host_guard():
    allowed = _FakeRoute()
    await _guard_provider_navigation(
        "reserve_america",
        allowed,
        SimpleNamespace(
            is_navigation_request=lambda: True,
            frame=SimpleNamespace(parent_frame=None),
            url="https://www.reserveamerica.com/my-account",
        ),
    )
    assert allowed.result == "continue"

    blocked = _FakeRoute()
    await _guard_provider_navigation(
        "reserve_america",
        blocked,
        SimpleNamespace(
            is_navigation_request=lambda: True,
            frame=SimpleNamespace(parent_frame=None),
            url="https://phishing.example/login",
        ),
    )
    assert blocked.result == "abort:blockedbyclient"


@pytest.mark.asyncio
async def test_cross_host_subresources_remain_allowed():
    route = _FakeRoute()
    await _guard_provider_navigation(
        "reserve_america",
        route,
        SimpleNamespace(
            is_navigation_request=lambda: True,
            frame=SimpleNamespace(parent_frame=object()),
            url="https://static.example/provider-script.js",
        ),
    )
    assert route.result == "continue"
