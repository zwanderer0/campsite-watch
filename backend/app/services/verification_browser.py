"""Human-operated remote browser sessions for private verification actions.

The service relays screenshots and pointer/keyboard input to a normal Chromium
page. It never recognizes, solves, or submits a CAPTCHA autonomously. The same
browser storage state is saved for the monitor's subsequent verification scan.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlparse

from backend.app.core.config import get_settings
from backend.app.services.browser_session import (
    _is_aws_waf_page,
    _is_recaptcha_page,
    _session_path,
    _write_private_json,
)

ALLOWED_PROVIDER_HOSTS: dict[str, tuple[str, ...]] = {
    "san_mateo": ("secure.itinio.com",),
    "reserve_california": ("reservecalifornia.com",),
    "recreation_gov": ("recreation.gov",),
    "santa_clara": ("gooutsideandplay.org",),
    "reserve_america": ("reserveamerica.com",),
}

PROVIDER_SESSION_NAMES: dict[str, tuple[str, ...]] = {
    "san_mateo": (
        "san_mateo_shared",
        "san_mateo_azalea_flat",
        "san_mateo_sequoia_flat",
    ),
    "reserve_california": ("auth_reserve_california",),
    "recreation_gov": ("auth_recreation_gov",),
    "santa_clara": ("auth_santa_clara",),
    "reserve_america": ("auth_reserve_america",),
}


class VerificationBrowserError(RuntimeError):
    pass


def _preparation_flags_from_meta(meta: dict[str, Any]) -> tuple[bool, bool]:
    """Carry a just-completed login step into the human CAPTCHA handoff."""
    prefilled = bool(
        meta.get("credentials_prefilled")
        or meta.get("user_filled")
        or meta.get("pass_filled")
    )
    submitted = bool(
        meta.get("sign_in_submitted")
        or meta.get("next_attempted")
        or meta.get("submitted")
    )
    return prefilled, submitted


def validate_action_url(provider: str, url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise VerificationBrowserError("verification URL must be an official HTTPS page")
    host = parsed.hostname.lower().rstrip(".")
    allowed = ALLOWED_PROVIDER_HOSTS.get(provider, ())
    if not any(host == root or host.endswith(f".{root}") for root in allowed):
        raise VerificationBrowserError(
            f"verification URL host is not allowed for provider {provider}"
        )
    if parsed.username or parsed.password:
        raise VerificationBrowserError("verification URL must not include credentials")
    return url


async def _guard_provider_navigation(
    provider: str,
    route: Any,
    request: Any,
) -> None:
    """Keep every top-level page on the selected provider's official hosts."""
    if (
        request.is_navigation_request()
        and request.frame.parent_frame is None
    ):
        try:
            validate_action_url(provider, request.url)
        except VerificationBrowserError:
            await route.abort("blockedbyclient")
            return
    await route.continue_()


async def _click_named(page: Any, names: tuple[str, ...]) -> bool:
    for name in names:
        for role in ("button", "link"):
            try:
                locator = page.get_by_role(role, name=name, exact=True).first
                if await locator.count() > 0 and await locator.is_visible():
                    await locator.click(timeout=5_000)
                    await page.wait_for_timeout(1_500)
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


async def _fill_visible(
    page: Any,
    selectors: tuple[str, ...],
    value: str,
) -> bool:
    for _ in range(12):
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if await locator.count() > 0 and await locator.is_visible():
                    await locator.fill(value, timeout=5_000)
                    return True
            except Exception:  # noqa: BLE001
                continue
        await page.wait_for_timeout(350)
    return False


async def _prepare_provider_sign_in(
    page: Any,
    provider: str,
) -> tuple[bool, bool]:
    """Prefill owner credentials and stop at any provider human challenge."""
    settings = get_settings()
    credentials = {
        "reserve_california": (
            settings.reservecalifornia_user,
            settings.reservecalifornia_password,
        ),
        "recreation_gov": (
            settings.recreation_gov_user,
            settings.recreation_gov_password,
        ),
        "santa_clara": (
            settings.gooutside_user,
            settings.gooutside_password,
        ),
        "reserve_america": (
            settings.reserveamerica_user,
            settings.reserveamerica_password,
        ),
    }.get(provider)
    if not credentials or not all(credentials):
        return False, False
    username, password = credentials

    if provider == "reserve_california":
        await _click_named(
            page,
            ("Log in / Sign up", "logging into your account"),
        )
        user_filled = await _fill_visible(
            page,
            (
                "#identifier",
                'input[name="identifier"]',
                'input[type="email"]',
            ),
            username,
        )
        next_clicked = (
            await _click_named(page, ("Next",)) if user_filled else False
        )
        password_filled = await _fill_visible(
            page,
            ('input[type="password"]', 'input[name="password"]'),
            password,
        )
        submitted = (
            await _click_named(page, ("Sign In", "Log In"))
            if password_filled
            else next_clicked
        )
        return bool(user_filled or password_filled), submitted

    if provider == "recreation_gov":
        await _click_named(
            page,
            ("Sign Up or Log In", "Sign Up / Log In", "Log In"),
        )
        user_filled = await _fill_visible(
            page,
            ("#email", 'input[name="username"]', 'input[type="email"]'),
            username,
        )
        password_filled = await _fill_visible(
            page,
            ("#password", 'input[name="password"]', 'input[type="password"]'),
            password,
        )
        submitted = (
            await _click_named(page, ("Log In",))
            if user_filled and password_filled
            else False
        )
        return user_filled and password_filled, submitted

    if provider == "santa_clara":
        user_filled = await _fill_visible(
            page,
            ('input[name="UserName"]',),
            username,
        )
        password_filled = await _fill_visible(
            page,
            ('input[name="UserPassword"]', 'input[type="password"]'),
            password,
        )
        submitted = (
            await _click_named(page, ("Sign In",))
            if user_filled and password_filled
            else False
        )
        return user_filled and password_filled, submitted

    if provider == "reserve_america":
        user_filled = await _fill_visible(
            page,
            ('input[name="email"]', "#signin_email"),
            username,
        )
        password_filled = await _fill_visible(
            page,
            ('input[name="password"]', "#signin_password"),
            password,
        )
        submitted = (
            await _click_named(page, ("Sign In",))
            if user_filled and password_filled
            else False
        )
        return user_filled and password_filled, submitted

    return False, False


@dataclass
class _LiveSession:
    action_id: str
    provider: str
    url: str
    playwright: Any
    browser: Any
    context: Any
    page: Any
    last_used_monotonic: float
    credentials_prefilled: bool = False
    sign_in_submitted: bool = False
    # True when attached over CDP to the owner's native provider Chrome:
    # the panel's screenshots/taps drive that real window, and cleanup must
    # only disconnect — never close the owner's browser.
    native: bool = False


class VerificationBrowserManager:
    def __init__(self) -> None:
        self._sessions: dict[str, _LiveSession] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    async def _cleanup_session(session: _LiveSession) -> None:
        """Close a browser session without letting one stale handle abort cleanup."""
        if getattr(session, "native", False):
            closers = (session.playwright.stop,)
        else:
            closers = (
                session.context.close,
                session.browser.close,
                session.playwright.stop,
            )
        for closer in closers:
            try:
                await closer()
            except Exception:  # noqa: BLE001
                continue

    async def start(self, action_id: str, provider: str, url: str) -> dict[str, Any]:
        if not action_id:
            raise VerificationBrowserError("action id is required")
        validate_action_url(provider, url)
        async with self._lock:
            current = self._sessions.get(action_id)
            if current:
                current.last_used_monotonic = time.monotonic()
                try:
                    return await self.status(action_id)
                except VerificationBrowserError:
                    # Provider auth popups can close themselves. If the whole
                    # context ended, discard only the stale in-memory handles
                    # and reopen from the last successfully saved state.
                    self._sessions.pop(action_id, None)
                    await self._cleanup_session(current)
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise VerificationBrowserError(
                    "Playwright is not installed; the verification browser is unavailable"
                ) from exc

            storage = None
            previously_prefilled = False
            previously_submitted = False
            for name in PROVIDER_SESSION_NAMES.get(provider, ()):
                path = _session_path(name)
                if not path.exists():
                    continue
                try:
                    storage = json.loads(path.read_text())
                    meta_path = path.with_suffix(".meta.json")
                    if meta_path.exists():
                        meta = json.loads(meta_path.read_text())
                        (
                            previously_prefilled,
                            previously_submitted,
                        ) = _preparation_flags_from_meta(
                            meta
                        )
                    break
                except Exception:  # noqa: BLE001
                    continue

            playwright = await async_playwright().start()

            # Preferred path for providers with a native (real, non-automated)
            # Chrome: attach over loopback CDP and drive THAT window. The
            # owner's taps from the dashboard panel then land in a browser
            # CAPTCHAs trust, with exact coordinate mapping — no VNC touch
            # emulation involved. Any failure falls back to the classic
            # relay-owned Playwright browser below.
            try:
                from backend.app.services.native_recreation_browser import (
                    NATIVE_BROWSER_MANAGERS,
                )

                native_manager = NATIVE_BROWSER_MANAGERS.get(provider)
            except Exception:  # noqa: BLE001
                native_manager = None
            if native_manager is not None:
                try:
                    cdp_port = native_manager._cdp_port()
                    # Attach only when the owner's native window already
                    # exists (opened via "Open normal Chrome"); never spawn
                    # browsers from the relay itself.
                    if not await native_manager._cdp_ready(cdp_port):
                        raise VerificationBrowserError("native window not running")
                    browser = await playwright.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{cdp_port}",
                        timeout=10_000,
                    )
                    contexts = list(browser.contexts)
                    context = contexts[0] if contexts else await browser.new_context()
                    page = None
                    from urllib.parse import urlparse as _urlparse

                    for candidate in reversed(list(context.pages)):
                        try:
                            if not candidate.is_closed() and native_manager.spec.matches_domain(
                                _urlparse(candidate.url).hostname or ""
                            ):
                                page = candidate
                                break
                        except Exception:  # noqa: BLE001
                            continue
                    if page is None:
                        page = await context.new_page()
                        await page.goto(
                            url, wait_until="domcontentloaded", timeout=60_000
                        )
                    self._sessions[action_id] = _LiveSession(
                        action_id=action_id,
                        provider=provider,
                        url=url,
                        playwright=playwright,
                        browser=browser,
                        context=context,
                        page=page,
                        last_used_monotonic=time.monotonic(),
                        native=True,
                    )
                    return await self.status(action_id)
                except Exception:  # noqa: BLE001
                    # Fall back to the relay-owned browser; never fail the
                    # owner's panel because the native window was unavailable.
                    pass

            try:
                settings = get_settings()
                browser = await playwright.chromium.launch(
                    headless=(
                        settings.reserveamerica_browser_headless
                        if provider == "reserve_america"
                        else settings.browser_headless
                    )
                )
                kwargs: dict[str, Any] = {
                    "viewport": {"width": 1280, "height": 900},
                    "locale": "en-US",
                }
                if storage:
                    kwargs["storage_state"] = storage
                context = await browser.new_context(**kwargs)
                page = await context.new_page()

                async def guard_top_level_navigation(route: Any, request: Any) -> None:
                    """Allow subresources, but keep every page on the provider host."""
                    await _guard_provider_navigation(provider, route, request)

                await context.route("**/*", guard_top_level_navigation)
                await page.goto(url, wait_until="domcontentloaded", timeout=90_000)
                await page.wait_for_timeout(750)
                credentials_prefilled, sign_in_submitted = (
                    await _prepare_provider_sign_in(page, provider)
                )
                credentials_prefilled = bool(
                    credentials_prefilled or previously_prefilled
                )
                sign_in_submitted = bool(
                    sign_in_submitted or previously_submitted
                )
            except Exception:
                await playwright.stop()
                raise

            self._sessions[action_id] = _LiveSession(
                action_id=action_id,
                provider=provider,
                url=url,
                playwright=playwright,
                browser=browser,
                context=context,
                page=page,
                last_used_monotonic=time.monotonic(),
                credentials_prefilled=credentials_prefilled,
                sign_in_submitted=sign_in_submitted,
            )
            return await self.status(action_id)

    def _get(self, action_id: str) -> _LiveSession:
        session = self._sessions.get(action_id)
        if not session:
            raise VerificationBrowserError("verification browser session is not running")
        session.last_used_monotonic = time.monotonic()
        return session

    async def _active_page(
        self,
        session: _LiveSession,
        *,
        recover: bool = False,
    ) -> Any:
        """Return an open allowed page, recovering inside the same context if asked."""
        current = session.page
        try:
            if not current.is_closed():
                validate_action_url(session.provider, current.url)
                return current
        except VerificationBrowserError:
            raise
        except Exception:
            pass

        try:
            pages = list(session.context.pages)
        except Exception as exc:  # noqa: BLE001
            raise VerificationBrowserError(
                "the private browser ended; reopen it to continue"
            ) from exc

        for page in reversed(pages):
            try:
                if page.is_closed():
                    continue
                validate_action_url(session.provider, page.url)
            except VerificationBrowserError:
                await self._close_page(page)
                continue
            except Exception:
                continue
            session.page = page
            return page

        if not recover:
            raise VerificationBrowserError(
                "the private browser page ended; reopen it to continue"
            )

        target_url = str(getattr(current, "url", "") or session.url)
        validate_action_url(session.provider, target_url)
        try:
            page = await session.context.new_page()
            await page.goto(
                target_url,
                wait_until="domcontentloaded",
                timeout=90_000,
            )
            await page.wait_for_timeout(500)
            validate_action_url(session.provider, page.url)
        except Exception as exc:  # noqa: BLE001
            raise VerificationBrowserError(
                "the private browser ended before its signed-in session could be checked"
            ) from exc
        session.page = page
        return page

    async def status(self, action_id: str) -> dict[str, Any]:
        session = self._get(action_id)
        page = await self._active_page(session)
        return {
            "running": True,
            "action_id": action_id,
            "provider": session.provider,
            "url": page.url,
            "viewport": {"width": 1280, "height": 900},
            "credentials_prefilled": session.credentials_prefilled,
            "sign_in_submitted": session.sign_in_submitted,
        }

    async def screenshot(self, action_id: str) -> bytes:
        session = self._get(action_id)
        try:
            page = await self._active_page(session)
            return await page.screenshot(type="png", full_page=False)
        except VerificationBrowserError:
            raise
        except Exception:  # noqa: BLE001
            # A self-closing auth popup may disappear between the live-page
            # check and the screenshot. Reconcile once before asking the owner
            # to reopen the private browser.
            try:
                await self._promote_allowed_popup(session)
                page = await self._active_page(session)
                return await page.screenshot(type="png", full_page=False)
            except Exception as retry_exc:  # noqa: BLE001
                raise VerificationBrowserError(
                    "the private browser page ended; reopen it to continue"
                ) from retry_exc

    @staticmethod
    async def _close_page(page: Any) -> None:
        try:
            if not page.is_closed():
                await page.close()
        except Exception:  # noqa: BLE001
            # A provider popup may close itself while we are reconciling pages.
            pass

    async def _promote_allowed_popup(self, session: _LiveSession) -> None:
        """Adopt a newer allowed popup while retaining an allowed fallback page."""
        current = session.page
        try:
            pages = list(session.context.pages)
        except Exception as exc:  # noqa: BLE001
            raise VerificationBrowserError(
                "the private browser ended; reopen it to continue"
            ) from exc
        try:
            current_index = pages.index(current)
            current_open = not current.is_closed()
        except Exception:
            current_index = -1
            current_open = False

        allowed: list[Any] = []
        for index, popup in enumerate(pages):
            if popup is current:
                continue
            try:
                if popup.is_closed():
                    continue
                validate_action_url(session.provider, popup.url)
            except Exception:  # noqa: BLE001
                await self._close_page(popup)
                continue
            # When the current page is still open, only a page created after
            # it is a newly opened popup. Older allowed pages remain available
            # as a fallback if an OAuth/sign-in popup later closes itself.
            if not current_open or index > current_index:
                allowed.append(popup)

        if not allowed:
            if not current_open:
                await self._active_page(session)
            return

        session.page = allowed[-1]

    async def input(self, action_id: str, event: dict[str, Any]) -> dict[str, Any]:
        session = self._get(action_id)
        page = await self._active_page(session)
        kind = str(event.get("kind") or "")
        try:
            if kind == "click":
                x = float(event.get("x"))
                y = float(event.get("y"))
                if not (0 <= x <= 1280 and 0 <= y <= 900):
                    raise VerificationBrowserError(
                        "click is outside the browser viewport"
                    )
                await page.mouse.click(x, y)
            elif kind == "move":
                x = float(event.get("x"))
                y = float(event.get("y"))
                if not (0 <= x <= 1280 and 0 <= y <= 900):
                    raise VerificationBrowserError(
                        "pointer is outside the browser viewport"
                    )
                await page.mouse.move(x, y)
            elif kind == "scroll":
                delta_y = float(event.get("delta_y"))
                if not (-1_800 <= delta_y <= 1_800):
                    raise VerificationBrowserError(
                        "scroll distance is outside the allowed range"
                    )
                await page.mouse.wheel(0, delta_y)
            elif kind == "text":
                value = str(event.get("text") or "")
                if len(value) > 2_000:
                    raise VerificationBrowserError("text input is too long")
                await page.keyboard.insert_text(value)
            elif kind == "key":
                value = str(event.get("key") or "")
                allowed = {
                    "Enter",
                    "Tab",
                    "Escape",
                    "Backspace",
                    "Delete",
                    "ArrowUp",
                    "ArrowDown",
                    "ArrowLeft",
                    "ArrowRight",
                    "Space",
                }
                if value not in allowed:
                    raise VerificationBrowserError("key is not allowed")
                await page.keyboard.press(value)
            elif kind == "reload":
                await page.reload(wait_until="domcontentloaded", timeout=90_000)
            else:
                raise VerificationBrowserError("unsupported browser input event")
        except VerificationBrowserError:
            raise
        except (TypeError, ValueError):
            raise
        except Exception as exc:  # noqa: BLE001
            # A successful provider click can close its auth popup immediately.
            # Reconcile the surviving official page before treating it as an
            # input failure.
            try:
                await self._promote_allowed_popup(session)
                return await self.status(action_id)
            except Exception as retry_exc:  # noqa: BLE001
                raise VerificationBrowserError(
                    "the private browser page ended; reopen it to continue"
                ) from retry_exc

        # Do not wait through the page object: a successful sign-in can close
        # that exact popup during this short settling period.
        await asyncio.sleep(0.35)
        await self._promote_allowed_popup(session)
        return await self.status(action_id)

    async def finish(self, action_id: str) -> dict[str, Any]:
        async with self._lock:
            session = self._get(action_id)
            # Storage is the irreplaceable output of the owner's work. Capture
            # it before reading page HTML because provider auth popups commonly
            # close themselves after a successful redirect.
            try:
                state = await session.context.storage_state()
                cookies = await session.context.cookies()
            except Exception as exc:  # noqa: BLE001
                self._sessions.pop(action_id, None)
                await self._cleanup_session(session)
                raise VerificationBrowserError(
                    "the private browser closed before its session could be saved; "
                    "reopen it and sign in again"
                ) from exc

            final_url = str(getattr(session.page, "url", "") or session.url)
            html: Optional[str] = None
            page_recovered = False
            try:
                prior_page = session.page
                page = await self._active_page(session, recover=True)
                page_recovered = page is not prior_page
                final_url = page.url
                html = await page.content()
                # A recovered page can refresh auth/local storage. Prefer the
                # post-recovery snapshot while retaining the first snapshot if
                # the refresh itself fails.
                state = await session.context.storage_state()
                cookies = await session.context.cookies()
            except Exception:  # noqa: BLE001
                # The captured storage remains useful and will be judged by the
                # independent fresh account check below.
                pass

            still_blocked = (
                _is_aws_waf_page(html) or _is_recaptcha_page(html)
                if html is not None
                else None
            )
            cookie_names = {str(cookie.get("name") or "") for cookie in cookies}
            try:
                for name in PROVIDER_SESSION_NAMES.get(session.provider, ()):
                    path = _session_path(name)
                    _write_private_json(path, state)
                    _write_private_json(
                        path.with_suffix(".meta.json"),
                        {
                            "saved_at": datetime.now(timezone.utc).isoformat(),
                            "url": final_url,
                            "method": "human_remote",
                            "captcha_solved": (
                                not still_blocked
                                if still_blocked is not None
                                else False
                            ),
                            "challenge_state_known": still_blocked is not None,
                            "has_aws_waf_token": "aws-waf-token" in cookie_names,
                            "provider": session.provider,
                            "credentials_prefilled": session.credentials_prefilled,
                            "sign_in_submitted": session.sign_in_submitted,
                        },
                    )
            except Exception as exc:  # noqa: BLE001
                # Leave the live context intact so a transient local write
                # failure never discards the owner's completed sign-in.
                raise VerificationBrowserError(
                    "the signed-in browser is still open, but its session could not "
                    "be saved; fix local storage and try Finish again"
                ) from exc

            self._sessions.pop(action_id, None)
            await self._cleanup_session(session)
            return {
                "saved": True,
                "provider": session.provider,
                "final_url": final_url,
                "challenge_still_visible": still_blocked,
                "page_recovered": page_recovered,
                "verification_required": True,
            }

    async def close(self, action_id: str) -> None:
        async with self._lock:
            session = self._sessions.pop(action_id, None)
            if not session:
                return
            await self._cleanup_session(session)

    async def close_idle(self, max_idle_seconds: float = 900) -> int:
        now = time.monotonic()
        stale = [
            action_id
            for action_id, session in self._sessions.items()
            if now - session.last_used_monotonic > max_idle_seconds
        ]
        for action_id in stale:
            await self.close(action_id)
        return len(stale)

    async def close_all(self) -> None:
        for action_id in list(self._sessions):
            await self.close(action_id)


verification_browser = VerificationBrowserManager()
