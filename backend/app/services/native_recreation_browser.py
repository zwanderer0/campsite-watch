"""Owner-visible system Chrome handoff for provider sign-in challenges.

This path exists because some human challenges do not complete reliably inside
the screenshot/input relay (it is too slow for expiring CAPTCHAs and can look
like an automated browser-in-browser). It launches a normal system Chrome with
a dedicated per-provider profile. The owner completes the challenge in that
visible window at full speed. Playwright attaches over loopback CDP only to
open a tab and verify/save the result from the same browser context.

It never solves a challenge, changes browser identity, or submits credentials.

Originally Recreation.gov-only; now parameterized per provider. The public
constants and the no-argument ``NativeRecreationBrowserManager()`` constructor
keep their original Recreation.gov behavior.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from backend.app.core.config import get_settings
from backend.app.services.browser_session import _session_path, _write_private_json
from backend.app.services.provider_auth import _save_auth_meta

PROVIDER = "recreation_gov"
OFFICIAL_ORIGIN = "https://www.recreation.gov"
OFFICIAL_URL = f"{OFFICIAL_ORIGIN}/"


class NativeRecreationBrowserError(RuntimeError):
    """A normalized owner-action error safe to return through the API."""


@dataclass(frozen=True)
class NativeProviderSpec:
    """Everything provider-specific about the native Chrome handoff."""

    provider: str
    display_name: str
    official_origin: str
    domains: tuple[str, ...]
    session_name: str
    indicator_label: str
    # CSS selectors whose visibility positively proves a signed-in header.
    signed_in_css: tuple[str, ...] = ()
    # Visible text fragments that positively prove a signed-in header.
    signed_in_texts: tuple[str, ...] = ()
    # Offset added to native_chrome_cdp_port so two provider Chromes can
    # coexist without sharing a control port or profile.
    port_offset: int = 0
    # "signed_in": success requires a positive account marker (default).
    # "challenge_cleared": success requires the human challenge to be gone
    # and the content markers (signed_in_css/texts) to be visible — used for
    # CAPTCHA-only providers with no account login.
    success_mode: str = "signed_in"
    # Additional session files that must receive the same saved state (some
    # providers read per-park session names).
    extra_session_names: tuple[str, ...] = ()
    # Landing page to open; defaults to the origin root.
    start_path: str = "/"

    @property
    def official_url(self) -> str:
        return f"{self.official_origin}{self.start_path}"

    def matches_domain(self, domain: str) -> bool:
        value = str(domain or "").lower().strip().lstrip(".").rstrip(".")
        return any(
            value == root or value.endswith(f".{root}") for root in self.domains
        )


RECREATION_GOV_SPEC = NativeProviderSpec(
    provider="recreation_gov",
    display_name="Recreation.gov",
    official_origin=OFFICIAL_ORIGIN,
    domains=("recreation.gov",),
    session_name="auth_recreation_gov",
    indicator_label="aria:User account",
    signed_in_css=('[aria-label^="User: "]',),
    port_offset=0,
)

RESERVE_CALIFORNIA_SPEC = NativeProviderSpec(
    provider="reserve_california",
    display_name="ReserveCalifornia",
    official_origin="https://www.reservecalifornia.com",
    domains=("reservecalifornia.com",),
    session_name="auth_reserve_california",
    indicator_label="native:signed-in-marker",
    # The signed-in header renders the account-name dropdown with these
    # stable ids (verified live 2026-07-28); logout links stay collapsed
    # inside the closed menu so text markers alone cannot see them.
    signed_in_css=(
        "#account-select-listbox-button",
        "#account-select-listbox",
        'a[href*="logout" i]',
        '[onclick*="logout" i]',
    ),
    signed_in_texts=("Log Out", "Log out", "Sign Out", "My Reservations", "Welcome, "),
    port_offset=1,
)

SAN_MATEO_SPEC = NativeProviderSpec(
    provider="san_mateo",
    display_name="San Mateo County Parks (Itinio)",
    official_origin="https://secure.itinio.com",
    domains=("itinio.com",),
    session_name="san_mateo_shared",
    indicator_label="native:challenge-cleared",
    # Content markers proving the reservation page rendered past the WAF.
    signed_in_texts=("Memorial Park",),
    port_offset=2,
    success_mode="challenge_cleared",
    extra_session_names=("san_mateo_azalea_flat", "san_mateo_sequoia_flat"),
    start_path="/sanmateo/memorial-park",
)


@dataclass
class _NativeSession:
    action_id: str
    port: int
    profile_dir: Path
    process: Optional[Any] = None


def _is_recreation_domain(domain: str) -> bool:
    return RECREATION_GOV_SPEC.matches_domain(domain)


class NativeRecreationBrowserManager:
    """Launch/reuse one owner-visible Chrome and verify its live context."""

    def __init__(self, spec: NativeProviderSpec = RECREATION_GOV_SPEC) -> None:
        self.spec = spec
        self._sessions: dict[str, _NativeSession] = {}
        self._lock = asyncio.Lock()

    def _official_url(self, url: str) -> str:
        parsed = urlparse(url)
        host = str(parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme != "https"
            or not self.spec.matches_domain(host)
            or parsed.username
            or parsed.password
        ):
            raise NativeRecreationBrowserError(
                f"{self.spec.display_name} native Chrome requires an official HTTPS URL."
            )
        return url

    def _cdp_port(self) -> int:
        port = int(get_settings().native_chrome_cdp_port) + self.spec.port_offset
        if not 1 <= port <= 65535:
            raise NativeRecreationBrowserError(
                "The native Chrome CDP port must be a nonzero local port."
            )
        return port

    def _profile_dir(self) -> Path:
        settings = get_settings()
        root = Path(settings.native_chrome_profile_root).expanduser()
        profile = root / self.spec.provider
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(profile, 0o700)
        except OSError as exc:
            raise NativeRecreationBrowserError(
                f"The private {self.spec.display_name} Chrome profile could not be secured."
            ) from exc
        return profile

    @staticmethod
    def _find_executable() -> str:
        configured = str(get_settings().native_chrome_executable or "").strip()
        candidates = [configured] if configured else []
        if sys.platform == "darwin":
            candidates.extend(
                [
                    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                    str(
                        Path.home()
                        / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
                    ),
                ]
            )
        elif sys.platform.startswith("linux"):
            candidates.extend(
                [
                    "/usr/bin/google-chrome",
                    "/usr/bin/google-chrome-stable",
                    "/usr/bin/chromium",
                    "/usr/bin/chromium-browser",
                ]
            )
        elif sys.platform == "win32":
            for root_name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
                root = os.environ.get(root_name)
                if root:
                    candidates.append(
                        str(Path(root) / "Google/Chrome/Application/chrome.exe")
                    )
        for candidate in candidates:
            path = Path(candidate)
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
        raise NativeRecreationBrowserError(
            "Google Chrome was not found. Configure NATIVE_CHROME_EXECUTABLE."
        )

    def _chrome_command(
        self,
        executable: str,
        profile_dir: Path,
        port: int,
        url: str,
    ) -> list[str]:
        if not 1 <= port <= 65535:
            raise NativeRecreationBrowserError(
                "The native Chrome CDP port must be a nonzero local port."
            )
        # Fill the whole virtual display: when the window is smaller than the
        # desktop, the live view shows desktop margins around it and every
        # tap on a phone has to be aimed inside that inset rectangle.
        screen = os.environ.get("XVFB_SCREEN", "1280x800x24")
        try:
            width, height = (int(part) for part in screen.split("x")[:2])
        except ValueError:
            width, height = 1280, 800
        command = [
            executable,
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-position=0,0",
            f"--window-size={width},{height}",
            "--start-maximized",
        ]
        # Inside the container the app runs as root and Chrome refuses to
        # start without disabling its sandbox; the browser only visits the
        # provider's official HTTPS origin under the owner's control.
        # /dev/shm in Docker defaults to 64 MB and heavy provider pages
        # crash the renderer with SIGTRAP without --disable-dev-shm-usage;
        # there is also no GPU behind Xvfb.
        if os.name == "posix" and os.geteuid() == 0:
            command.extend(
                ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
            )
        command.extend(["--new-window", self._official_url(url)])
        return command

    @staticmethod
    def _owner_marker(profile_dir: Path) -> Path:
        return profile_dir / ".campsite-watch-native-chrome.json"

    def _write_owner_marker(
        self,
        profile_dir: Path,
        *,
        port: int,
        process: Any,
    ) -> None:
        pid = int(getattr(process, "pid", 0) or 0)
        if pid <= 0:
            raise NativeRecreationBrowserError(
                "Chrome started without a process identity; it will not be reused."
            )
        _write_private_json(
            self._owner_marker(profile_dir),
            {
                "provider": self.spec.provider,
                "port": port,
                "pid": pid,
                "profile_dir": str(profile_dir.resolve()),
                "launched_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def _managed_endpoint(self, profile_dir: Path, port: int) -> bool:
        """Prove a surviving CDP listener belongs to this managed profile."""
        marker_path = self._owner_marker(profile_dir)
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
            pid = int(marker.get("pid") or 0)
            if (
                marker.get("provider") != self.spec.provider
                or int(marker.get("port") or 0) != port
                or Path(str(marker.get("profile_dir") or "")).resolve()
                != profile_dir.resolve()
                or pid <= 0
            ):
                return False
            os.kill(pid, 0)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return False

        # On POSIX, bind the marker to the surviving command line as well as
        # the PID so a stale marker cannot authorize an unrelated local Chrome.
        if os.name == "posix":
            def read_command() -> str:
                result = subprocess.run(
                    ["ps", "-p", str(pid), "-o", "command="],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                return result.stdout

            try:
                command = await asyncio.to_thread(read_command)
            except (OSError, subprocess.SubprocessError):
                return False
            expected_profile = f"--user-data-dir={profile_dir}"
            expected_port = f"--remote-debugging-port={port}"
            if expected_profile not in command or expected_port not in command:
                return False
        else:
            # Safe fallback: do not reattach after an API restart on platforms
            # where the process command line cannot be tied to the marker.
            return False
        return True

    @staticmethod
    async def _cdp_ready(port: int) -> bool:
        try:
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port),
                timeout=0.35,
            )
            writer.close()
            await writer.wait_closed()
            return True
        except (OSError, asyncio.TimeoutError):
            return False

    @staticmethod
    def _port_available(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                return False
        return True

    @staticmethod
    async def _terminate(process: Optional[Any]) -> None:
        """Stop a Chrome we launched but could not use (releases profile locks)."""
        if process is None or getattr(process, "returncode", None) is not None:
            return
        try:
            process.terminate()
            await asyncio.wait_for(process.wait(), timeout=5)
        except (asyncio.TimeoutError, ProcessLookupError, OSError):
            try:
                process.kill()
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    async def _launch_process(command: list[str]) -> Any:
        return await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )

    async def _wait_for_cdp(self, port: int, process: Optional[Any]) -> None:
        deadline = (
            asyncio.get_running_loop().time()
            + float(get_settings().native_chrome_start_timeout_seconds)
        )
        while asyncio.get_running_loop().time() < deadline:
            if await self._cdp_ready(port):
                return
            if process is not None and process.returncode is not None:
                break
            await asyncio.sleep(0.2)
        raise NativeRecreationBrowserError(
            "Chrome opened without a usable local control connection. "
            "Close that provider window and try again."
        )

    @staticmethod
    async def _connect(port: int) -> tuple[Any, Any]:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise NativeRecreationBrowserError(
                "Playwright is unavailable, so the visible Chrome session cannot be checked."
            ) from exc
        driver = await async_playwright().start()
        try:
            browser = await driver.chromium.connect_over_cdp(
                f"http://127.0.0.1:{port}",
                timeout=10_000,
            )
            return driver, browser
        except Exception as exc:  # noqa: BLE001
            try:
                await driver.stop()
            except Exception:  # noqa: BLE001
                pass
            raise NativeRecreationBrowserError(
                "The dedicated Chrome window is open but could not be checked. "
                "Keep it open and try Finish again."
            ) from exc

    @staticmethod
    async def _disconnect(driver: Any) -> None:
        # Stopping Playwright disconnects its CDP client. Deliberately do not
        # call browser.close(), which would close the owner's visible Chrome.
        try:
            await driver.stop()
        except Exception:  # noqa: BLE001
            pass

    def _select_context(self, browser: Any) -> Any:
        contexts = list(browser.contexts)
        if not contexts:
            raise NativeRecreationBrowserError(
                "Chrome has no visible browsing context. Keep it open and try again."
            )
        for context in contexts:
            try:
                if any(
                    self.spec.matches_domain(urlparse(page.url).hostname or "")
                    for page in context.pages
                ):
                    return context
            except Exception:  # noqa: BLE001
                continue
        return contexts[0]

    @staticmethod
    async def _needs_credentials(page: Any) -> bool:
        """True when a sign-in form is reachable and not already filled.

        Covers the collapsed case too: providers hide the form behind a
        "Log in / Sign up" control, so an available login trigger with no
        filled field yet also counts.
        """
        try:
            return bool(
                await page.evaluate(
                    """() => {
                      const visible = (el) => !!(el.offsetParent || el.getClientRects().length);
                      const inputs = [...document.querySelectorAll('input')].filter(
                        (el) => visible(el) &&
                          ['email', 'password', 'text'].includes((el.type || '').toLowerCase())
                      );
                      const creds = inputs.filter((el) => {
                        const hint = ((el.name || '') + (el.id || '') + (el.autocomplete || '')).toLowerCase();
                        return (el.type || '').toLowerCase() === 'password' ||
                          /email|user|identifier|login/.test(hint);
                      });
                      if (creds.some((el) => (el.value || '').length > 0)) return false;
                      if (creds.length > 0) return true;
                      const triggers = [...document.querySelectorAll('a, button')].filter(
                        (el) => visible(el) &&
                          /log ?in|sign ?in|sign ?up/i.test((el.textContent || '').trim())
                      );
                      return triggers.length > 0;
                    }"""
                )
            )
        except Exception:  # noqa: BLE001
            return False

    async def _restore_saved_cookies(self, context: Any) -> bool:
        """Re-add cookies saved at the last verification. True when any applied."""
        path = _session_path(self.spec.session_name)
        if not path.exists():
            return False
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return False
        now = datetime.now(timezone.utc).timestamp()
        cookies = []
        for cookie in state.get("cookies") or []:
            if not self.spec.matches_domain(str(cookie.get("domain") or "")):
                continue
            expires = cookie.get("expires")
            if isinstance(expires, (int, float)) and 0 < expires <= now:
                continue  # already expired; re-adding would be pointless
            same_site = str(cookie.get("sameSite") or "").capitalize()
            entry = {
                key: cookie[key]
                for key in ("name", "value", "domain", "path")
                if key in cookie
            }
            if not entry.get("name") or "domain" not in entry:
                continue
            entry["httpOnly"] = bool(cookie.get("httpOnly"))
            entry["secure"] = bool(cookie.get("secure"))
            if isinstance(expires, (int, float)) and expires > 0:
                entry["expires"] = expires
            if same_site in {"Strict", "Lax", "None"}:
                entry["sameSite"] = same_site
            cookies.append(entry)
        if not cookies:
            return False
        try:
            await context.add_cookies(cookies)
        except Exception:  # noqa: BLE001
            return False
        return True

    async def _open_official_tab(self, port: int, url: str) -> None:
        driver, browser = await self._connect(port)
        try:
            context = self._select_context(browser)
            page = None
            for candidate in reversed(list(context.pages)):
                try:
                    if (
                        not candidate.is_closed()
                        and self.spec.matches_domain(
                            urlparse(candidate.url).hostname or ""
                        )
                    ):
                        page = candidate
                        break
                except Exception:  # noqa: BLE001
                    continue
            if page is None:
                page = await context.new_page()
                await page.goto(
                    self._official_url(url),
                    wait_until="domcontentloaded",
                    timeout=60_000,
                )
            await page.bring_to_front()
            # Type the owner's stored credentials into the provider's login
            # form so they only have to solve the human challenge — no
            # password typing through a phone on a remote screen. Runs on
            # reused tabs too, but only when a field is actually empty, so it
            # never clobbers what the owner is typing and never re-submits.
            # It deliberately does not press the provider's submit button.
            # A container restart SIGKILLs Chrome, which never flushes its
            # cookie DB, so a verified sign-in can vanish even though the
            # profile directory survives. Re-inject the cookies captured at
            # the last successful verification before deciding anything.
            try:
                if not await self._signed_in_marker(page):
                    if await self._restore_saved_cookies(context):
                        await page.reload(
                            wait_until="domcontentloaded", timeout=60_000
                        )
                        await page.wait_for_timeout(2500)
            except Exception:  # noqa: BLE001
                pass

            try:
                # Never touch a session that is already signed in: the
                # prefill clicks the provider's "Log in" control, which would
                # navigate a working session away to the login flow.
                already_signed_in = await self._signed_in_marker(page)
                if not already_signed_in and await self._needs_credentials(page):
                    from backend.app.services.verification_browser import (
                        _prepare_provider_sign_in,
                    )

                    await _prepare_provider_sign_in(page, self.spec.provider)
            except Exception:  # noqa: BLE001
                # Prefill is a convenience; never block the handoff on it.
                pass
        except NativeRecreationBrowserError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NativeRecreationBrowserError(
                f"Chrome is open, but {self.spec.display_name} could not be opened. Try again."
            ) from exc
        finally:
            await self._disconnect(driver)

    async def start(
        self,
        action_id: str,
        provider: str,
        url: Optional[str] = None,
    ) -> dict[str, Any]:
        if not action_id:
            raise NativeRecreationBrowserError("A human-action id is required.")
        if provider != self.spec.provider:
            raise NativeRecreationBrowserError(
                f"Native Chrome for this action is only available for "
                f"{self.spec.display_name}."
            )
        target = self._official_url(url or self.spec.official_url)
        port = self._cdp_port()

        async with self._lock:
            profile = self._profile_dir()
            current = self._sessions.get(action_id)
            if current and await self._cdp_ready(current.port):
                await self._open_official_tab(current.port, target)
                return {
                    "opened": True,
                    "provider": self.spec.provider,
                    "browser": "native_chrome",
                    "verified": False,
                    "reused": True,
                }
            self._sessions.pop(action_id, None)

            # A configured loopback endpoint may survive an API restart. Treat
            # it as owner-managed only when the private profile marker and
            # surviving process command prove this service launched it.
            if await self._cdp_ready(port):
                if not await self._managed_endpoint(profile, port):
                    raise NativeRecreationBrowserError(
                        "The configured local Chrome control port belongs to "
                        "another browser. Configure a dedicated free port."
                    )
                await self._open_official_tab(port, target)
                self._sessions[action_id] = _NativeSession(
                    action_id=action_id,
                    port=port,
                    profile_dir=profile,
                    process=None,
                )
                return {
                    "opened": True,
                    "provider": self.spec.provider,
                    "browser": "native_chrome",
                    "verified": False,
                    "reused": True,
                }

            if not self._port_available(port):
                raise NativeRecreationBrowserError(
                    "The configured local Chrome control port is already in use. "
                    "Close the conflicting app or configure another nonzero port."
                )

            # A previous container/host may have died holding this profile;
            # its Singleton* links then reference a foreign hostname and the
            # new Chrome refuses the profile (no window, no CDP). No Chrome
            # owns this profile here — the CDP probe above just failed — so
            # clearing the stale locks is safe.
            for stale in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
                try:
                    (profile / stale).unlink(missing_ok=True)
                except OSError:
                    pass

            executable = self._find_executable()
            command = self._chrome_command(
                executable,
                profile,
                port,
                target,
            )
            process = None
            try:
                process = await self._launch_process(command)
                await self._wait_for_cdp(port, process)
                self._write_owner_marker(
                    profile,
                    port=port,
                    process=process,
                )
            except NativeRecreationBrowserError:
                # A Chrome that never opened its control port would otherwise
                # linger holding this profile's Singleton locks, and the next
                # attempt would unlink the locks of a live process.
                await self._terminate(process)
                raise
            except Exception as exc:  # noqa: BLE001
                await self._terminate(process)
                raise NativeRecreationBrowserError(
                    f"The dedicated {self.spec.display_name} Chrome window "
                    "could not be opened."
                ) from exc
            self._sessions[action_id] = _NativeSession(
                action_id=action_id,
                port=port,
                profile_dir=profile,
                process=process,
            )
            return {
                "opened": True,
                "provider": self.spec.provider,
                "browser": "native_chrome",
                "verified": False,
                "reused": False,
            }

    # A solved AWS WAF leaves a collapsed challenge iframe in the DOM.
    # Presence is not proof a human is being asked anything, so an element
    # must actually occupy space to count as a visible challenge.
    _MIN_CHALLENGE_PIXELS = 40

    @staticmethod
    async def _any_visible(locator: Any, *, min_size: int = 0) -> bool:
        try:
            count = await locator.count()
        except Exception:  # noqa: BLE001
            return False
        for index in range(count):
            try:
                element = locator.nth(index)
                if not await element.is_visible():
                    continue
                if min_size:
                    box = await element.bounding_box()
                    if not box or (
                        box.get("width", 0) < min_size
                        or box.get("height", 0) < min_size
                    ):
                        continue
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    async def _visible_challenge(self, page: Any) -> bool:
        selectors = (
            'iframe[src*="captcha" i]',
            'iframe[title*="captcha" i]',
            'iframe[src*="challenge" i]',
            'iframe[src*="challenges.cloudflare.com" i]',
            "#aws-waf-captcha-container",
            '[id*="captcha-container" i]',
            '[data-testid*="captcha" i]',
            ".g-recaptcha",
        )
        for selector in selectors:
            if await self._any_visible(
                page.locator(selector), min_size=self._MIN_CHALLENGE_PIXELS
            ):
                return True
        phrases = re.compile(
            r"(verify (that )?you are human|human verification|"
            r"complete the security check|i(?:'| a)?m not a robot)",
            re.IGNORECASE,
        )
        try:
            return await self._any_visible(page.get_by_text(phrases, exact=False))
        except Exception:  # noqa: BLE001
            return False

    async def _visible_login(self, page: Any) -> bool:
        for selector in (
            '[role="dialog"] input[type="password"]',
            '[aria-modal="true"] input[type="password"]',
            'form input[type="password"]',
        ):
            if await self._any_visible(page.locator(selector)):
                return True
        return False

    async def _signed_in_marker(self, page: Any) -> bool:
        for selector in self.spec.signed_in_css:
            if await self._any_visible(page.locator(selector)):
                return True
        for text in self.spec.signed_in_texts:
            try:
                if await self._any_visible(page.get_by_text(text, exact=False)):
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    async def _inspect_signed_in(self, page: Any) -> dict[str, Any]:
        challenge_cleared_mode = self.spec.success_mode == "challenge_cleared"
        for _ in range(12):
            indicator = await self._signed_in_marker(page)
            challenge = await self._visible_challenge(page)
            login = await self._visible_login(page)
            if challenge_cleared_mode:
                # No account exists for these providers. Rendered content IS
                # the proof: an unsolved AWS WAF interstitial replaces the
                # page entirely, so if the real page text is present we are
                # past the wall. A reCAPTCHA widget may still sit on the
                # booking form itself (Itinio ships a 256x60 one) — that is
                # a form control, not a barrier, and must not fail the check.
                if indicator:
                    return {
                        "ok": True,
                        "status": "ok",
                        "detail": (
                            f"The {self.spec.display_name} page content "
                            "rendered in this Chrome context, so the human "
                            "challenge is cleared."
                        ),
                        "indicator": self.spec.indicator_label,
                    }
            elif indicator and not challenge and not login:
                return {
                    "ok": True,
                    "status": "ok",
                    "detail": (
                        f"The visible {self.spec.display_name} account marker "
                        "was confirmed in this same Chrome context."
                    ),
                    "indicator": self.spec.indicator_label,
                }
            if challenge:
                return {
                    "ok": False,
                    "status": "challenge_visible",
                    "detail": (
                        f"{self.spec.display_name} is still showing a human "
                        "challenge in the visible Chrome window."
                    ),
                }
            await page.wait_for_timeout(500)
        if challenge_cleared_mode:
            return {
                "ok": False,
                "status": "not_verified",
                "detail": (
                    f"The fresh {self.spec.display_name} tab did not render "
                    "the reservation content. Keep Chrome open, finish the "
                    "check, and try again."
                ),
            }
        return {
            "ok": False,
            "status": "sign_in_required" if await self._visible_login(page) else "not_verified",
            "detail": (
                f"The fresh {self.spec.display_name} tab does not yet show the "
                "signed-in account marker. Keep Chrome open, finish signing "
                "in, and try again."
            ),
        }

    async def _filtered_storage(self, context: Any, page: Any) -> dict[str, Any]:
        cookies = await context.cookies([self.spec.official_url])
        filtered_cookies = [
            cookie
            for cookie in cookies
            if self.spec.matches_domain(str(cookie.get("domain") or ""))
        ]
        local_storage = await page.evaluate(
            """() => Object.entries(window.localStorage).map(([name, value]) => ({
                name,
                value
            }))"""
        )
        return {
            "cookies": filtered_cookies,
            "origins": [
                {
                    "origin": self.spec.official_origin,
                    "localStorage": list(local_storage or []),
                }
            ],
        }

    async def _recover_session(self, action_id: str) -> _NativeSession:
        current = self._sessions.get(action_id)
        if current and await self._cdp_ready(current.port):
            return current
        port = self._cdp_port()
        if await self._cdp_ready(port):
            profile = self._profile_dir()
            if not await self._managed_endpoint(profile, port):
                raise NativeRecreationBrowserError(
                    "The configured local Chrome control port belongs to another "
                    f"browser. Reopen the dedicated {self.spec.display_name} window."
                )
            recovered = _NativeSession(
                action_id=action_id,
                port=port,
                profile_dir=profile,
                process=None,
            )
            self._sessions[action_id] = recovered
            return recovered
        raise NativeRecreationBrowserError(
            f"The dedicated {self.spec.display_name} Chrome window is not "
            "running. Open it again."
        )

    async def finish(self, action_id: str) -> dict[str, Any]:
        """Verify a fresh tab in the live context and save only official state."""
        async with self._lock:
            session = await self._recover_session(action_id)
            driver, browser = await self._connect(session.port)
            page = None
            owns_proof_page = False
            try:
                context = self._select_context(browser)
                if self.spec.success_mode == "challenge_cleared":
                    # WAF-style challenges re-trigger on every fresh
                    # navigation, so a new proof tab can never pass. The tab
                    # the owner just solved IS the evidence: inspect it in
                    # place and export its cookies (the WAF token) for the
                    # scanner. Skip tabs the scanner tagged as its own — a
                    # concurrent scan shares this browser context.
                    for candidate in reversed(list(context.pages)):
                        try:
                            if candidate.is_closed() or not self.spec.matches_domain(
                                urlparse(candidate.url).hostname or ""
                            ):
                                continue
                            is_scan_tab = await candidate.evaluate(
                                "() => Boolean(window.__campsiteWatchScanTab)"
                            )
                            if is_scan_tab:
                                continue
                            page = candidate
                            break
                        except Exception:  # noqa: BLE001
                            continue
                if page is None:
                    # Sign-in providers: a fresh tab in this exact context
                    # prevents stale challenge HTML from deciding the result
                    # while preserving the human's newly issued cookies.
                    page = await context.new_page()
                    owns_proof_page = True
                    await page.goto(
                        self.spec.official_url,
                        wait_until="domcontentloaded",
                        timeout=60_000,
                    )
                await page.bring_to_front()
                validation = await self._inspect_signed_in(page)
                if not validation["ok"]:
                    return {
                        "verified": False,
                        "provider": self.spec.provider,
                        "browser": "native_chrome",
                        "saved": False,
                        "validation": validation,
                    }

                state = await self._filtered_storage(context, page)
                meta = {
                    "saved_at": datetime.now(timezone.utc).isoformat(),
                    "url": self.spec.official_url,
                    "method": "human_native_chrome_cdp",
                    "provider": self.spec.provider,
                    "authenticated": True,
                    "indicator": self.spec.indicator_label,
                    "cookie_count": len(state["cookies"]),
                    "origin": self.spec.official_origin,
                }
                for session_name in (
                    self.spec.session_name,
                    *self.spec.extra_session_names,
                ):
                    path = _session_path(session_name)
                    _write_private_json(path, state)
                    _write_private_json(path.with_suffix(".meta.json"), meta)
                _save_auth_meta(
                    self.spec.provider,
                    True,
                    f"authenticated=True indicator={self.spec.indicator_label} "
                    "method=human_native_chrome_cdp",
                )
                return {
                    "verified": True,
                    "provider": self.spec.provider,
                    "browser": "native_chrome",
                    "saved": True,
                    "validation": validation,
                }
            except NativeRecreationBrowserError:
                raise
            except Exception as exc:  # noqa: BLE001
                # The external Chrome process and its tabs are intentionally
                # left untouched so the owner's work is never discarded.
                raise NativeRecreationBrowserError(
                    "The visible Chrome session could not be verified. "
                    "Keep it open and try Finish again."
                ) from exc
            finally:
                # Close only a temporary proof tab we created ourselves. The
                # owner's solved tab and the external Chrome stay untouched.
                if page is not None and owns_proof_page:
                    try:
                        if not page.is_closed():
                            await page.close()
                    except Exception:  # noqa: BLE001
                        pass
                await self._disconnect(driver)


native_recreation_browser = NativeRecreationBrowserManager()
native_reserve_california_browser = NativeRecreationBrowserManager(
    RESERVE_CALIFORNIA_SPEC
)
native_san_mateo_browser = NativeRecreationBrowserManager(SAN_MATEO_SPEC)

NATIVE_BROWSER_MANAGERS: dict[str, NativeRecreationBrowserManager] = {
    "recreation_gov": native_recreation_browser,
    "reserve_california": native_reserve_california_browser,
    "san_mateo": native_san_mateo_browser,
}
