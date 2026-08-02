"""Playwright browser sessions with human verification and cookie reuse.

Session storage lives under data/browser_sessions/ so 24/7 scans skip
the human handoff until the WAF cookie expires.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from backend.app.core.config import DATA_DIR, get_settings

logger = logging.getLogger("campsite_watch.browser")

SESSION_DIR = DATA_DIR / "browser_sessions"
SESSION_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
try:
    os.chmod(SESSION_DIR, 0o700)
    for _existing_session_file in SESSION_DIR.glob("*.json"):
        os.chmod(_existing_session_file, 0o600)
except OSError:
    pass


@dataclass
class BrowserFetchResult:
    ok: bool
    url: str = ""
    final_url: str = ""
    status: int = 0
    html: str = ""
    captcha_detected: bool = False
    captcha_solved: bool = False
    captcha_type: str = ""
    notes: list[str] = field(default_factory=list)
    error: Optional[str] = None
    cookies: dict[str, str] = field(default_factory=dict)


def _session_path(name: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", name)
    return SESSION_DIR / f"{safe}.json"


def _write_private_json(path: Path, value: Any) -> None:
    """Write session/auth material readable only by the monitor account."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _extract_aws_waf_props(html: str) -> dict[str, str]:
    """Parse gokuProps + script URLs from AWS WAF Human Verification page."""
    out: dict[str, str] = {}
    # gokuProps block
    m = re.search(
        r"window\.gokuProps\s*=\s*(\{.*?\});",
        html,
        re.DOTALL,
    )
    if m:
        block = m.group(1)
        for key in ("key", "iv", "context"):
            km = re.search(rf'"{key}"\s*:\s*"([^"]+)"', block)
            if km:
                out[f"aws_{key}"] = km.group(1)
    # challenge / captcha js
    for kind, pat in (
        ("challenge_js", r'src="(https://[^"]+challenge\.js)"'),
        ("captcha_js", r'src="(https://[^"]+captcha\.js)"'),
    ):
        sm = re.search(pat, html)
        if sm:
            out[kind] = sm.group(1)
    return out


def _extract_recaptcha_sitekey(html: str) -> Optional[str]:
    m = re.search(r'data-sitekey=["\']([^"\']+)["\']', html)
    if m:
        return m.group(1)
    m = re.search(r'sitekey["\']?\s*[:=]\s*["\']([^"\']+)["\']', html, re.I)
    return m.group(1) if m else None


def _is_aws_waf_page(html: str) -> bool:
    h = html.lower()
    return (
        "awswafintegration" in h
        or "gokuprops" in h
        or "token.awswaf.com" in h
        or "captcha.awswaf.com" in h
        or ("human verification" in h and "captcha-container" in h)
    )


def _is_recaptcha_page(html: str) -> bool:
    """True only for a blocking reCAPTCHA challenge — not invisible v3 scripts on real pages."""
    h = html.lower()
    if "human verification" in h and "g-recaptcha" in h:
        return True
    if "g-recaptcha" in h and "data-size=\"invisible\"" not in h and "size=invisible" not in h:
        # visible checkbox challenge
        if "recaptcha-checkbox" in h or "i'm not a robot" in h or "im not a robot" in h:
            return True
    # Invisible reCAPTCHA (api.js?render=) is common on booking shells — not a wall
    return False


async def fetch_with_captcha(
    url: str,
    *,
    session_name: str,
    wait_ms: int = 2500,
    force_refresh: bool = False,
) -> BrowserFetchResult:
    """Open a saved Chromium session and report any human-verification wall.

    This function never solves, clicks, or submits a CAPTCHA. A clear page is
    persisted for later monitor reuse; a blocking challenge is returned as a
    truthful human action.
    """
    settings = get_settings()
    notes: list[str] = []
    session_file = _session_path(session_name)

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return BrowserFetchResult(
            ok=False,
            url=url,
            error="Playwright not installed. pip install playwright && playwright install chromium",
            notes=["playwright missing"],
        )

    storage_state = None
    if session_file.exists() and not force_refresh:
        try:
            storage_state = json.loads(session_file.read_text())
            notes.append(f"loaded session {session_file.name}")
        except Exception as exc:  # noqa: BLE001
            notes.append(f"session load failed: {exc}")
    elif force_refresh:
        notes.append("explicit force_refresh — skipping saved session")

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.browser_headless)
            context_kwargs: dict[str, Any] = {
                "viewport": {"width": 1280, "height": 900},
                "locale": "en-US",
            }
            if storage_state:
                context_kwargs["storage_state"] = storage_state
            context = await browser.new_context(**context_kwargs)
            page = await context.new_page()
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(wait_ms)
            html = await page.content()
            final_url = page.url
            status = resp.status if resp else 0
            notes.append(f"initial HTTP~{status} url={final_url}")

            captcha_detected = False
            captcha_solved = False
            captcha_type = ""

            # --- AWS WAF ---
            if _is_aws_waf_page(html) or status in {405, 202, 403}:
                captcha_detected = True
                captcha_type = "aws_waf"
                notes.append("AWS WAF CAPTCHA / human verification detected")
                props = _extract_aws_waf_props(html)
                if not props.get("aws_key"):
                    # wait for scripts to inject
                    await page.wait_for_timeout(2000)
                    html = await page.content()
                    props = _extract_aws_waf_props(html)
                notes.append(f"waf props keys={list(props.keys())}")
                await browser.close()
                return BrowserFetchResult(
                    ok=False,
                    url=url,
                    final_url=final_url,
                    status=status,
                    html=html,
                    captcha_detected=True,
                    captcha_type="aws_waf",
                    notes=notes
                    + [
                        "Human verification is required in the monitor-owned browser "
                        "session; no automated solver is available."
                    ],
                    error="human_verification_required",
                )

            # --- Blocking reCAPTCHA only (invisible v3 on real pages is ignored) ---
            elif _is_recaptcha_page(html):
                captcha_detected = True
                captcha_type = "recaptcha_v2"
                sitekey = _extract_recaptcha_sitekey(html)
                notes.append(f"blocking reCAPTCHA sitekey={sitekey}")
                await browser.close()
                return BrowserFetchResult(
                    ok=False,
                    url=url,
                    final_url=final_url,
                    status=status,
                    html=html,
                    captcha_detected=True,
                    captcha_type="recaptcha_v2",
                    notes=notes
                    + [
                        "Human verification is required in the monitor-owned browser "
                        "session; no automated solver is available."
                    ],
                    error="human_verification_required",
                )
            else:
                # Real booking shell (Memorial Park etc.) — no wall
                if not _is_aws_waf_page(html) and status < 400:
                    captcha_solved = True
                    notes.append("no captcha wall — session ok (page is bookable shell)")

            # Persist session for 24/7 reuse
            try:
                state = await context.storage_state()
                _write_private_json(session_file, state)
                still_waf_now = _is_aws_waf_page(html)
                meta = {
                    "saved_at": datetime.utcnow().isoformat() + "Z",
                    "url": final_url,
                    "captcha_solved": bool(captcha_solved or (not still_waf_now and status < 400)),
                    "captcha_type": captcha_type or ("none" if not still_waf_now else "unknown"),
                    "past_waf": not still_waf_now,
                }
                _write_private_json(session_file.with_suffix(".meta.json"), meta)
                notes.append(f"saved session → {session_file.name}")
            except Exception as exc:  # noqa: BLE001
                notes.append(f"session save failed: {exc}")

            cookies_list = await context.cookies()
            cookies = {c["name"]: c["value"] for c in cookies_list}
            await browser.close()

            still_blocked = _is_aws_waf_page(html)
            ok = (not still_blocked) and bool(html) and status < 500
            return BrowserFetchResult(
                ok=ok,
                url=url,
                final_url=final_url,
                status=status,
                html=html,
                captcha_detected=captcha_detected,
                captcha_solved=captcha_solved,
                captcha_type=captcha_type,
                notes=notes,
                error=None if ok else ("still_blocked" if still_blocked else "fetch_failed"),
                cookies=cookies,
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("browser fetch failed")
        return BrowserFetchResult(
            ok=False, url=url, error=str(exc), notes=notes + [str(exc)]
        )
