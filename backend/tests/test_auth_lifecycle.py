from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.api import routes
from backend.app.api.routes import provider_auth_refresh
from backend.app.models.schemas import Campground, HumanAction
from backend.app.services import human_actions, provider_auth, verification_browser
from backend.app.services.human_actions import apply_auth_verification
from backend.app.services.monitor import ensure_seeded
from backend.app.services.verification_browser import _prepare_provider_sign_in


def _engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/auth-lifecycle.db")
    SQLModel.metadata.create_all(engine)
    return engine


def _sign_in_action(
    provider: str,
    external_id: str,
    *,
    status: str = "pending",
) -> HumanAction:
    return HumanAction(
        provider=provider,
        campground_external_id=external_id,
        campground_name=f"{provider} account",
        action_type="sign_in",
        status=status,
        title=f"Complete {provider} sign-in",
        action_url=f"https://{provider}.example.test/login",
    )


class _AuthProbeLocator:
    def __init__(
        self,
        page: "_AuthProbePage",
        key: str,
        *,
        visible: bool = False,
    ) -> None:
        self.page = page
        self.key = key
        self.visible = visible

    @property
    def first(self) -> "_AuthProbeLocator":
        return self

    async def count(self) -> int:
        return int(self.visible)

    async def is_visible(self) -> bool:
        return self.visible

    async def fill(self, value: str, **_kwargs) -> None:
        self.page.events.append(("fill", self.key, value))

    async def click(self, **_kwargs) -> None:
        self.page.events.append(("click", self.key, ""))

    async def inner_text(self) -> str:
        return ""


class _AuthProbePage:
    def __init__(self, *, signed_in: bool) -> None:
        self.signed_in = signed_in
        self.url = "about:blank"
        self.frames: list = []
        self.events: list[tuple[str, str, str]] = []

    async def goto(self, url: str, **_kwargs) -> None:
        self.url = url

    async def wait_for_timeout(self, _milliseconds: int) -> None:
        return None

    def get_by_role(self, role: str, *, name: str) -> _AuthProbeLocator:
        return _AuthProbeLocator(self, f"{role}:{name}")

    def get_by_text(self, text: str, *, exact: bool) -> _AuthProbeLocator:
        assert exact is True
        return _AuthProbeLocator(self, f"text:{text}")

    def locator(self, selector: str) -> _AuthProbeLocator:
        return _AuthProbeLocator(
            self,
            selector,
            visible=(
                self.signed_in
                and selector == '[aria-label^="User: "]'
            ),
        )


class _AuthProbeContext:
    def __init__(self, page: _AuthProbePage, state: dict) -> None:
        self.page = page
        self.state = state

    async def new_page(self) -> _AuthProbePage:
        return self.page

    async def storage_state(self) -> dict:
        return self.state


class _AuthProbeBrowser:
    def __init__(self, context: _AuthProbeContext) -> None:
        self.context = context
        self.context_kwargs: dict | None = None

    async def new_context(self, **kwargs) -> _AuthProbeContext:
        self.context_kwargs = kwargs
        return self.context

    async def close(self) -> None:
        return None


class _AuthProbeChromium:
    def __init__(self, browser: _AuthProbeBrowser) -> None:
        self.browser = browser

    async def launch(self, **_kwargs) -> _AuthProbeBrowser:
        return self.browser


class _AuthProbePlaywright:
    def __init__(self, browser: _AuthProbeBrowser) -> None:
        self.chromium = _AuthProbeChromium(browser)


class _AuthProbeManager:
    def __init__(self, browser: _AuthProbeBrowser) -> None:
        self.playwright = _AuthProbePlaywright(browser)

    async def __aenter__(self) -> _AuthProbePlaywright:
        return self.playwright

    async def __aexit__(self, *_args) -> None:
        return None


def test_apply_auth_verification_resolves_active_sign_in_only_on_success(
    tmp_path,
):
    with Session(_engine(tmp_path)) as session:
        pending = _sign_in_action("recreation_gov", "232491")
        awaiting = _sign_in_action(
            "recreation_gov",
            "272229",
            status="awaiting_verification",
        )
        unrelated_kind = HumanAction(
            provider="recreation_gov",
            campground_external_id="10067346",
            campground_name="Human verification",
            action_type="human_verification",
            status="pending",
        )
        other_provider = _sign_in_action("reserve_america", "anthony_chabot")
        session.add_all([pending, awaiting, unrelated_kind, other_provider])
        session.commit()

        checked = apply_auth_verification(
            session,
            "recreation_gov",
            {"ok": False, "detail": "challenge still visible"},
        )

        assert {action.id for action in checked} == {pending.id, awaiting.id}
        for action in (pending, awaiting, unrelated_kind, other_provider):
            session.refresh(action)
        assert pending.status == "pending"
        assert pending.verified_at is None
        assert pending.verification_error is None
        assert awaiting.status == "awaiting_verification"
        assert awaiting.verified_at is None
        assert awaiting.verification_error == "challenge still visible"
        assert unrelated_kind.status == "pending"
        assert other_provider.status == "pending"

        apply_auth_verification(
            session,
            "recreation_gov",
            {"ok": True, "detail": "signed-in account indicator found"},
        )

        for action in (pending, awaiting, unrelated_kind, other_provider):
            session.refresh(action)
        assert pending.status == "verified"
        assert pending.verified_at is not None
        assert pending.verification_error is None
        assert awaiting.status == "verified"
        assert awaiting.verified_at is not None
        assert awaiting.verification_error is None
        assert unrelated_kind.status == "pending"
        assert other_provider.status == "pending"


@pytest.mark.asyncio
async def test_post_handoff_auth_validation_is_read_only(
    tmp_path,
    monkeypatch,
):
    seen: list[tuple[str, bool]] = []

    async def fake_login(provider: str, *, validate_only: bool = False):
        seen.append((provider, validate_only))
        return {
            "ok": False,
            "requires_human": True,
            "detail": "challenge still visible",
        }

    monkeypatch.setattr(provider_auth, "ensure_provider_login", fake_login)

    with Session(_engine(tmp_path)) as session:
        action = _sign_in_action(
            "recreation_gov",
            "232491",
            status="awaiting_verification",
        )
        session.add(action)
        session.commit()

        result = await routes._run_provider_auth_action_validation(
            session,
            action,
        )

        session.refresh(action)
        assert seen == [("recreation_gov", True)]
        assert result["status"] == "sign_in_required"
        assert action.status == "awaiting_verification"
        assert action.verification_error == "challenge still visible"


@pytest.mark.asyncio
@pytest.mark.parametrize("signed_in", [False, True])
async def test_validate_only_preserves_failed_state_and_recognizes_recgov_user(
    tmp_path,
    monkeypatch,
    signed_in,
):
    import playwright.async_api as playwright_api

    session_path = tmp_path / "auth_recreation_gov.json"
    original_state_text = '{\n  "cookies": [],\n  "origins": []\n}\n'
    original_meta_text = '{"method": "human_remote", "captcha_solved": true}\n'
    session_path.write_text(original_state_text)
    session_path.with_suffix(".meta.json").write_text(original_meta_text)
    generated_state = {
        "cookies": [{"name": "new-state", "value": "opaque"}],
        "origins": [],
    }
    page = _AuthProbePage(signed_in=signed_in)
    context = _AuthProbeContext(page, generated_state)
    browser = _AuthProbeBrowser(context)

    monkeypatch.setattr(
        playwright_api,
        "async_playwright",
        lambda: _AuthProbeManager(browser),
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
        session_name="auth_recreation_gov",
        provider="recreation_gov",
        start_url="https://www.recreation.gov/",
        username="owner@example.test",
        password="not-a-real-password",
        user_selectors=["#email"],
        pass_selectors=["#password"],
        login_link_texts=["Sign Up or Log In"],
        validate_only=True,
    )

    assert page.events == []
    assert browser.context_kwargs is not None
    assert browser.context_kwargs["storage_state"] == json.loads(
        original_state_text
    )
    if signed_in:
        assert result["ok"] is True
        assert result["session_state_saved"] is True
        assert "aria:User account" in result["detail"]
        assert json.loads(session_path.read_text()) == generated_state
        assert json.loads(
            session_path.with_suffix(".meta.json").read_text()
        )["validation_only"] is True
    else:
        assert result["ok"] is False
        assert result["session_state_saved"] is False
        assert session_path.read_text() == original_state_text
        assert (
            session_path.with_suffix(".meta.json").read_text()
            == original_meta_text
        )


@pytest.mark.asyncio
async def test_auth_refresh_creates_only_required_human_actions_and_resolves_them(
    tmp_path,
    monkeypatch,
):
    with Session(_engine(tmp_path)) as session:
        ensure_seeded(session)
        reserve_america = session.exec(
            select(Campground)
            .where(Campground.provider == "reserve_america")
            .order_by(Campground.id)
        ).first()
        assert reserve_america is not None
        prior = _sign_in_action(
            "reserve_america",
            reserve_america.external_id,
            status="awaiting_verification",
        )
        session.add(prior)
        session.commit()

        first_results = {
            "reserve_california": {
                "ok": False,
                "requires_human": True,
                "detail": "credentials submitted; human challenge visible",
            },
            "recreation_gov": {
                "ok": False,
                "requires_human": False,
                "detail": "temporary provider failure",
            },
            "santa_clara": {
                "ok": False,
                "detail": "no complete account indicator",
            },
            "reserve_america": {
                "ok": True,
                "detail": "signed-in account indicator found",
            },
        }

        async def first_refresh():
            return first_results

        monkeypatch.setattr(
            provider_auth,
            "ensure_provider_logins",
            first_refresh,
        )
        monkeypatch.setattr(
            human_actions,
            "enqueue_human_action_notification",
            lambda *_args, **_kwargs: None,
        )

        first = await provider_auth_refresh(session)

        assert first["ok"] is False
        assert set(first["human_action_ids"]) == {"reserve_california"}
        session.refresh(prior)
        assert prior.status == "verified"
        actions = list(session.exec(select(HumanAction)).all())
        reserve_california_actions = [
            action
            for action in actions
            if action.provider == "reserve_california"
            and action.action_type == "sign_in"
        ]
        assert len(reserve_california_actions) == 1
        created = reserve_california_actions[0]
        assert created.status == "pending"
        assert not any(
            action.provider in {"recreation_gov", "santa_clara"}
            and action.action_type == "sign_in"
            for action in actions
        )

        async def successful_refresh():
            return {
                provider: {
                    "ok": True,
                    "detail": "signed-in account indicator found",
                }
                for provider in first_results
            }

        monkeypatch.setattr(
            provider_auth,
            "ensure_provider_logins",
            successful_refresh,
        )

        second = await provider_auth_refresh(session)

        assert second["ok"] is True
        assert second["human_action_ids"] == {}
        session.refresh(created)
        assert created.status == "verified"
        assert created.verified_at is not None
        assert created.verification_error is None


class _FakeLocator:
    def __init__(self, page: "_CredentialPage", key: str, exists: bool) -> None:
        self.page = page
        self.key = key
        self.exists = exists

    @property
    def first(self) -> "_FakeLocator":
        return self

    async def count(self) -> int:
        return int(self.exists)

    async def is_visible(self) -> bool:
        return self.exists

    async def fill(self, value: str, **_kwargs) -> None:
        assert self.exists
        self.page.events.append(("fill", self.key, value))

    async def click(self, **_kwargs) -> None:
        assert self.exists
        self.page.events.append(("click", self.key, ""))


class _CredentialPage:
    visible_selectors = {
        "#identifier",
        'input[type="password"]',
        "#email",
        "#password",
        'input[name="UserName"]',
        'input[name="UserPassword"]',
        'input[name="email"]',
        'input[name="password"]',
    }
    visible_names = {
        "Log in / Sign up",
        "logging into your account",
        "Next",
        "Sign Up or Log In",
        "Sign Up / Log In",
        "Sign In",
        "Log In",
    }

    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []
        self.captcha_accesses: list[str] = []

    def locator(self, selector: str) -> _FakeLocator:
        if any(
            marker in selector.casefold()
            for marker in ("captcha", "challenge", "hcaptcha")
        ):
            self.captcha_accesses.append(selector)
            raise AssertionError("credential preparation must not inspect CAPTCHA")
        return _FakeLocator(self, selector, selector in self.visible_selectors)

    def get_by_role(
        self,
        role: str,
        *,
        name: str,
        exact: bool,
    ) -> _FakeLocator:
        assert exact is True
        if "captcha" in name.casefold():
            self.captcha_accesses.append(name)
            raise AssertionError("credential preparation must not operate CAPTCHA")
        return _FakeLocator(
            self,
            f"{role}:{name}",
            name in self.visible_names,
        )

    async def wait_for_timeout(self, milliseconds: int) -> None:
        assert milliseconds >= 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider",
    [
        "reserve_california",
        "recreation_gov",
        "santa_clara",
        "reserve_america",
    ],
)
async def test_private_browser_prepares_credentials_without_solving_captcha(
    provider,
    monkeypatch,
):
    username = f"{provider}@example.test"
    password = "not-a-real-password"
    settings = SimpleNamespace(
        reservecalifornia_user=username,
        reservecalifornia_password=password,
        recreation_gov_user=username,
        recreation_gov_password=password,
        gooutside_user=username,
        gooutside_password=password,
        reserveamerica_user=username,
        reserveamerica_password=password,
    )
    monkeypatch.setattr(
        verification_browser,
        "get_settings",
        lambda: settings,
    )
    page = _CredentialPage()

    prefilled, submitted = await _prepare_provider_sign_in(page, provider)

    assert prefilled is True
    assert submitted is True
    filled_values = [
        value for event, _target, value in page.events if event == "fill"
    ]
    assert username in filled_values
    assert password in filled_values
    assert page.captcha_accesses == []
    assert not any(
        "captcha" in target.casefold()
        for _event, target, _value in page.events
    )


def test_native_verification_is_trusted_over_headless_recheck(tmp_path, monkeypatch):
    """A provider verified in the owner's real browser must not be re-nagged.

    ReserveCalifornia's OAuth/Okta session lives only in the native Chrome
    profile, so a headless re-check reports "not signed in" and used to
    re-raise a bogus sign-in action every preflight.
    """
    from datetime import datetime, timedelta

    from backend.app.services import provider_auth

    meta = tmp_path / "auth_status.json"
    monkeypatch.setattr(provider_auth, "AUTH_META", meta)

    provider_auth._save_auth_meta(
        "reserve_california",
        True,
        "authenticated=True indicator=native:signed-in-marker "
        "method=human_native_chrome_cdp",
    )
    assert provider_auth.native_verification_is_fresh("reserve_california") is True

    # Expires after the TTL.
    assert (
        provider_auth.native_verification_is_fresh(
            "reserve_california",
            now=datetime.utcnow() + timedelta(days=8),
        )
        is False
    )

    # A headless-only success is not a native verification.
    provider_auth._save_auth_meta(
        "recreation_gov", True, "authenticated=True indicator=aria:User account"
    )
    assert provider_auth.native_verification_is_fresh("recreation_gov") is False

    # A failed record never counts.
    provider_auth._save_auth_meta(
        "santa_clara", False, "method=human_native_chrome_cdp"
    )
    assert provider_auth.native_verification_is_fresh("santa_clara") is False
