#!/usr/bin/env python3
"""Headed CAPTCHA capture that auto-saves when past AWS WAF (no ENTER required).

Opens Chromium to San Mateo Memorial Park Itinio. If you already solved (or solve
in the window), we poll until the WAF wall is gone, then persist cookies for all
SMC session names so 24/7 monitoring reuses them.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.services.browser_session import (
    SESSION_DIR,
    _is_aws_waf_page,
    _session_path,
    _write_private_json,
)

DEFAULT_URL = "https://secure.itinio.com/sanmateo/memorial-park"
DEFAULT_SESSIONS = ["san_mateo_azalea_flat", "san_mateo_sequoia_flat", "san_mateo_shared"]
# How long to wait for you to finish the puzzle in the opened window
WAIT_SECONDS = 180


async def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    wait_s = int(sys.argv[2]) if len(sys.argv) > 2 else WAIT_SECONDS

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("Install: pip install playwright && playwright install chromium")
        return 1

    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    print("=" * 60)
    print("HUMAN CAPTCHA — auto-save when past WAF")
    print(f"URL: {url}")
    print(f"Wait up to {wait_s}s for real reservation page…")
    print("=" * 60)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            locale="en-US",
        )
        page = await context.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=90000)
        print(f"Opened: {page.url}")
        print("Solve CAPTCHA in that window if needed — I will auto-detect and save.")

        deadline = asyncio.get_event_loop().time() + wait_s
        still_waf = True
        html = ""
        while asyncio.get_event_loop().time() < deadline:
            try:
                html = await page.content()
            except Exception as exc:  # noqa: BLE001
                print(f"page read: {exc}")
                await asyncio.sleep(2)
                continue
            still_waf = _is_aws_waf_page(html)
            final = page.url
            if not still_waf and len(html) > 2000:
                print(f"Past WAF at {final} (html={len(html)} bytes)")
                break
            print(f"  still WAF/blocked… url={final[:60]} remaining={int(deadline - asyncio.get_event_loop().time())}s")
            await asyncio.sleep(3)
        else:
            html = await page.content()
            still_waf = _is_aws_waf_page(html)
            print("Wait timed out.")

        final = page.url
        state = await context.storage_state()
        cookies = {c["name"]: c["value"] for c in await context.cookies()}
        has_token = "aws-waf-token" in cookies
        print(f"final_url={final}")
        print(f"aws-waf-token present={has_token}")
        print(f"cookie count={len(cookies)}")
        print(f"still_waf={still_waf}")

        # Save if we have a token OR page is past WAF
        if has_token or not still_waf:
            for name in DEFAULT_SESSIONS:
                path = _session_path(name)
                _write_private_json(path, state)
                meta = {
                    "saved_at": datetime.utcnow().isoformat() + "Z",
                    "url": final,
                    "method": "human_local_auto",
                    "captcha_solved": not still_waf,
                    "has_aws_waf_token": has_token,
                }
                _write_private_json(path.with_suffix(".meta.json"), meta)
                print(f"saved → {path}")
            await browser.close()
            return 0 if not still_waf or has_token else 3

        print("No usable session — solve CAPTCHA in the window and re-run.")
        await browser.close()
        return 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
