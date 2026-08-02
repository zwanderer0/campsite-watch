"""Keep logged-in provider sessions using owner credentials from .env.

Sessions persist under data/browser_sessions/ for 24/7 reuse.
Never books — login only for inventory / official-alert pages.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from backend.app.core.config import DATA_DIR, get_settings
from backend.app.services.browser_session import (
    SESSION_DIR,
    _session_path,
    _write_private_json,
)

logger = logging.getLogger("campsite_watch.auth")

SESSION_DIR.mkdir(parents=True, exist_ok=True)
AUTH_META = SESSION_DIR / "auth_status.json"
PROVIDER_LOGIN_URLS = {
    "reserve_california": "https://www.reservecalifornia.com/",
    "recreation_gov": "https://www.recreation.gov/",
    "santa_clara": "https://gooutsideandplay.org/reservations/myAccount.asp",
    "reserve_america": "https://www.reserveamerica.com/signin",
}


def provider_login_url(provider: str) -> str:
    return PROVIDER_LOGIN_URLS.get(provider, "")


def _save_auth_meta(provider: str, ok: bool, detail: str) -> None:
    data: dict[str, Any] = {}
    if AUTH_META.exists():
        try:
            data = json.loads(AUTH_META.read_text())
        except Exception:  # noqa: BLE001
            data = {}
    data[provider] = {
        "ok": ok,
        "detail": detail[:500],
        "at": datetime.utcnow().isoformat() + "Z",
    }
    _write_private_json(AUTH_META, data)


NATIVE_VERIFICATION_TTL_HOURS = 24 * 7


def native_verification_is_fresh(
    provider: str,
    *,
    ttl_hours: int = NATIVE_VERIFICATION_TTL_HOURS,
    now: Optional[datetime] = None,
) -> bool:
    """True when the owner verified this provider in the native browser recently.

    The owner-operated Chrome keeps its own persistent profile, and providers
    like ReserveCalifornia use an OAuth/Okta flow whose tokens never land in
    the exported storage_state. A headless re-check therefore reports
    "not signed in" while the real browser is signed in — which used to
    re-raise a bogus sign-in action every release-window preflight.
    """
    record = auth_status().get(provider) or {}
    if not record.get("ok"):
        return False
    if "human_native_chrome_cdp" not in str(record.get("detail") or ""):
        return False
    stamp = str(record.get("at") or "").rstrip("Z")
    try:
        verified_at = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    now = now or datetime.utcnow()
    return (now - verified_at) <= timedelta(hours=ttl_hours)


def auth_status() -> dict[str, Any]:
    if AUTH_META.exists():
        try:
            return json.loads(AUTH_META.read_text())
        except Exception:  # noqa: BLE001
            pass
    return {}


async def ensure_provider_logins() -> dict[str, Any]:
    """Best-effort login for providers with credentials. Safe to call each scan.

    Recreation.gov is deliberately absent: its inventory monitoring runs
    entirely on the public availability API and no feature consumes an
    account session, so automated logins there only generate CAPTCHA
    challenges and pointless owner sign-in actions. The direct
    ``ensure_provider_login("recreation_gov")`` path still exists for any
    explicitly owner-initiated account flow.
    """
    results: dict[str, Any] = {}
    for provider in (
        "reserve_california",
        "santa_clara",
        "reserve_america",
    ):
        results[provider] = await ensure_provider_login(provider)
    return results


async def ensure_provider_login(
    provider: str,
    *,
    validate_only: bool = False,
) -> dict[str, Any]:
    """Validate or refresh one provider without touching unrelated accounts.

    ``validate_only`` is used immediately after the owner finishes a private
    browser handoff. It must only inspect the session the owner just saved:
    submitting the login form again can create a new CAPTCHA and replace that
    freshly saved state before it has been verified.
    """
    settings = get_settings()
    if provider == "reserve_california":
        if not (
            settings.reservecalifornia_user
            and settings.reservecalifornia_password
        ):
            return {"ok": False, "detail": "no credentials in env"}
        return await _login_generic(
            session_name="auth_reserve_california",
            provider="reserve_california",
            start_url=provider_login_url("reserve_california"),
            username=settings.reservecalifornia_user,
            password=settings.reservecalifornia_password,
            user_selectors=[
                'input[type="email"]',
                'input[name="email"]',
                'input[name="username"]',
                'input[id*="email" i]',
                'input[id*="user" i]',
                'input[name="identifier"]',
                "#identifier",
            ],
            pass_selectors=[
                'input[type="password"]',
                'input[name="password"]',
            ],
            login_link_texts=[
                "Log in / Sign up",
                "logging into your account",
                "Sign In",
            ],
            next_step_texts=["Next"],
            validate_only=validate_only,
        )
    if provider == "recreation_gov":
        if not (
            settings.recreation_gov_user and settings.recreation_gov_password
        ):
            return {"ok": False, "detail": "no credentials in env"}
        return await _login_generic(
            session_name="auth_recreation_gov",
            provider="recreation_gov",
            start_url=provider_login_url("recreation_gov"),
            username=settings.recreation_gov_user,
            password=settings.recreation_gov_password,
            user_selectors=[
                'input[type="email"]',
                'input[name="email"]',
                "#email",
            ],
            pass_selectors=['input[type="password"]', "#password"],
            login_link_texts=["Sign Up or Log In", "Sign Up / Log In", "Log In"],
            validate_only=validate_only,
        )
    if provider == "santa_clara":
        if not (settings.gooutside_user and settings.gooutside_password):
            return {"ok": False, "detail": "no credentials in env"}
        return await _login_generic(
            session_name="auth_santa_clara",
            provider="santa_clara",
            start_url=provider_login_url("santa_clara"),
            username=settings.gooutside_user,
            password=settings.gooutside_password,
            user_selectors=[
                'input[type="email"]',
                'input[name="email"]',
                'input[name="username"]',
                'input[name="login"]',
                'input[name="UserName"]',
            ],
            pass_selectors=[
                'input[type="password"]',
                'input[name="UserPassword"]',
            ],
            login_link_texts=[],
            validate_only=validate_only,
        )
    if provider == "reserve_america":
        if not (
            settings.reserveamerica_user and settings.reserveamerica_password
        ):
            return {"ok": False, "detail": "no credentials in env"}
        return await _login_generic(
            session_name="auth_reserve_america",
            provider="reserve_america",
            # ReserveAmerica keeps an authenticated user on /signin instead
            # of redirecting to the account area. A read-only post-handoff
            # check must request a protected route or it will falsely report
            # a valid saved session as signed out.
            start_url=(
                "https://www.reserveamerica.com/explore/my-account/dashboard"
                if validate_only
                else provider_login_url("reserve_america")
            ),
            username=settings.reserveamerica_user,
            password=settings.reserveamerica_password,
            user_selectors=[
                'input[type="email"]',
                'input[name="email"]',
                'input[name="username"]',
            ],
            pass_selectors=['input[type="password"]'],
            login_link_texts=[],
            headless=settings.reserveamerica_browser_headless,
            validate_only=validate_only,
        )
    return {"ok": False, "detail": f"unsupported provider: {provider}"}


async def _login_generic(
    *,
    session_name: str,
    provider: str,
    start_url: str,
    username: str,
    password: str,
    user_selectors: list[str],
    pass_selectors: list[str],
    login_link_texts: list[str],
    next_step_texts: Optional[list[str]] = None,
    headless: Optional[bool] = None,
    validate_only: bool = False,
) -> dict[str, Any]:
    settings = get_settings()
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        detail = "playwright not installed"
        _save_auth_meta(provider, False, detail)
        return {"ok": False, "detail": detail}

    path = _session_path(session_name)

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=settings.browser_headless if headless is None else headless
            )
            storage = None
            if path.exists():
                try:
                    storage = json.loads(path.read_text())
                except Exception:  # noqa: BLE001
                    storage = None
            ctx_kwargs: dict[str, Any] = {
                "viewport": {"width": 1280, "height": 900},
                "locale": "en-US",
            }
            if storage:
                ctx_kwargs["storage_state"] = storage
            context = await browser.new_context(**ctx_kwargs)
            page = await context.new_page()
            await page.goto(start_url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(1500)

            async def _signed_in_indicator() -> Optional[str]:
                """Require a positive page indicator; cookie/file age is not authentication."""
                if provider == "santa_clara":
                    password_fields = page.locator('input[type="password"]')
                    visible_password = False
                    for index in range(await password_fields.count()):
                        try:
                            if await password_fields.nth(index).is_visible():
                                visible_password = True
                                break
                        except Exception:  # noqa: BLE001
                            continue
                    if (
                        "/myaccount.asp" in page.url.lower()
                        and not visible_password
                        and await page.get_by_text("Reservations", exact=True).count()
                        and await page.get_by_text("Account", exact=True).count()
                    ):
                        return "santa_clara:account-page"
                if provider == "reserve_america":
                    login_fields = page.locator(
                        'input[type="password"], input[type="email"], '
                        'input[name="email"], #signin_email'
                    )
                    visible_login = False
                    for index in range(await login_fields.count()):
                        try:
                            if await login_fields.nth(index).is_visible():
                                visible_login = True
                                break
                        except Exception:  # noqa: BLE001
                            continue
                    # A successful saved session redirects /signin to this
                    # protected account route. Its desktop header may expose
                    # only an account icon, so Log Out text is not reliable.
                    if (
                        "/explore/my-account/" in page.url.lower()
                        and not visible_login
                    ):
                        return "reserve_america:account-dashboard"
                indicators = [
                    ("role:link:Log Out", page.get_by_role("link", name="Log Out")),
                    ("role:link:Sign Out", page.get_by_role("link", name="Sign Out")),
                    ("role:button:Log Out", page.get_by_role("button", name="Log Out")),
                    ("role:button:Sign Out", page.get_by_role("button", name="Sign Out")),
                    ("text:My Reservations", page.get_by_text("My Reservations", exact=True)),
                ]
                if provider == "recreation_gov":
                    # Recreation.gov's current desktop header replaces the
                    # signed-out control with an account button whose accessible
                    # name is "User: <first name>". The account menu containing
                    # "Sign Out" is closed by default, so the generic indicators
                    # above cannot see it.
                    indicators.insert(
                        0,
                        (
                            "aria:User account",
                            page.locator('[aria-label^="User: "]'),
                        ),
                    )
                for label, locator in indicators:
                    try:
                        if await locator.count() > 0 and await locator.first.is_visible():
                            return label
                    except Exception:  # noqa: BLE001
                        continue
                return None

            indicator = await _signed_in_indicator()
            if not indicator and not validate_only:
                # Click login link only if a saved session did not prove authentication.
                for text in login_link_texts:
                    clicked = False
                    for locator in (
                        page.get_by_role("link", name=text),
                        page.get_by_role("button", name=text),
                    ):
                        try:
                            if await locator.count() > 0 and await locator.first.is_visible():
                                await locator.first.click(timeout=3000)
                                await page.wait_for_timeout(1200)
                                clicked = True
                                break
                        except Exception:  # noqa: BLE001
                            continue
                    if clicked:
                        break

            async def _fill_first(selectors: list[str], value: str) -> bool:
                # OAuth and SPA login forms can render after DOMContentLoaded.
                # Poll the bounded selector set rather than declaring a false
                # sign-in failure while the official form is still mounting.
                for _ in range(12):
                    for sel in selectors:
                        try:
                            loc = page.locator(sel).first
                            if await loc.count() > 0 and await loc.is_visible():
                                await loc.fill(value, timeout=4000)
                                return True
                        except Exception:  # noqa: BLE001
                            continue
                    await page.wait_for_timeout(400)
                return False

            user_filled = (
                False
                if indicator or validate_only
                else await _fill_first(user_selectors, username)
            )
            pass_filled = (
                False
                if indicator or validate_only
                else await _fill_first(pass_selectors, password)
            )
            next_attempted = False
            if (
                not indicator
                and user_filled
                and not pass_filled
                and next_step_texts
            ):
                advanced = False
                for text in next_step_texts:
                    for locator in (
                        page.get_by_role("button", name=text),
                        page.get_by_role("link", name=text),
                    ):
                        try:
                            if (
                                await locator.count() > 0
                                and await locator.first.is_visible()
                            ):
                                await locator.first.click(timeout=4000)
                                await page.wait_for_timeout(1500)
                                next_attempted = True
                                advanced = True
                                break
                        except Exception:  # noqa: BLE001
                            continue
                    if advanced:
                        break
                if advanced:
                    pass_filled = await _fill_first(pass_selectors, password)

            submitted = False
            if not indicator and user_filled and pass_filled:
                # submit
                for sel in ['button[type="submit"]', 'input[type="submit"]']:
                    try:
                        b = page.locator(sel).first
                        if await b.count() > 0:
                            await b.click(timeout=4000)
                            submitted = True
                            break
                    except Exception:  # noqa: BLE001
                        continue
                if not submitted:
                    try:
                        await page.keyboard.press("Enter")
                        submitted = True
                    except Exception:  # noqa: BLE001
                        pass
                await page.wait_for_timeout(6000)
                indicator = await _signed_in_indicator()

            ok = bool(indicator)
            challenge_visible = False
            if not ok:
                try:
                    challenge_visible = bool(
                        await page.locator(
                            'iframe[title*="captcha" i], '
                            'iframe[src*="recaptcha" i], '
                            '[class*="captcha" i], '
                            '[id*="captcha" i]'
                        ).count()
                    )
                except Exception:  # noqa: BLE001
                    challenge_visible = False
                if not challenge_visible:
                    try:
                        body_text = (await page.locator("body").inner_text()).lower()
                        challenge_visible = any(
                            marker in body_text
                            for marker in (
                                "additional verification required",
                                "complete the recaptcha",
                                "verify that you’re human",
                                "verify that you're human",
                                "human verification",
                            )
                        )
                    except Exception:  # noqa: BLE001
                        challenge_visible = False
                if not challenge_visible:
                    challenge_visible = any(
                        "recaptcha" in (frame.url or "").lower()
                        for frame in page.frames
                    )
            requires_human = bool(
                not ok
                and (
                    challenge_visible
                    or next_attempted
                    or (user_filled and pass_filled and submitted)
                )
            )
            state = await context.storage_state()
            meta = {
                "saved_at": datetime.utcnow().isoformat() + "Z",
                "url": page.url,
                "user_filled": user_filled,
                "pass_filled": pass_filled,
                "next_attempted": next_attempted,
                "submitted": submitted,
                "credentials_prefilled": bool(user_filled or pass_filled),
                "sign_in_submitted": bool(next_attempted or submitted),
                "challenge_visible": challenge_visible,
                "requires_human": requires_human,
                "provider": provider,
                "authenticated_indicator": indicator,
                "validation_only": validate_only,
            }
            # A failed post-handoff validation must not destroy the browser
            # state and metadata the owner just saved. Full login attempts still
            # persist their progress so the private browser can resume at a
            # provider challenge; successful validations refresh the session.
            session_state_saved = bool(ok or not validate_only)
            if session_state_saved:
                _write_private_json(path, state)
                _write_private_json(path.with_suffix(".meta.json"), meta)
            await browser.close()

            detail = (
                f"authenticated={ok} indicator={indicator or 'none'} "
                f"login_form_filled={user_filled and pass_filled} "
                f"challenge_visible={challenge_visible} url={meta['url']}"
            )
            _save_auth_meta(provider, ok, detail)
            return {
                "ok": ok,
                "requires_human": requires_human,
                "detail": detail,
                "path": str(path),
                "session_state_saved": session_state_saved,
            }
    except Exception as exc:  # noqa: BLE001
        logger.exception("login failed for %s", provider)
        _save_auth_meta(provider, False, str(exc))
        return {"ok": False, "detail": str(exc)}


def session_path_for_provider(provider: str) -> Optional[Path]:
    mapping = {
        "reserve_california": "auth_reserve_california",
        "recreation_gov": "auth_recreation_gov",
        "santa_clara": "auth_santa_clara",
        "reserve_america": "auth_reserve_america",
    }
    name = mapping.get(provider)
    if not name:
        return None
    p = _session_path(name)
    return p if p.exists() else None
