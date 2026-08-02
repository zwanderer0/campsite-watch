#!/usr/bin/env python3
"""Free local path for CAPTCHA-gated parks: YOU solve once, system reuses the session.

San Mateo / Itinio uses AWS WAF CAPTCHA. There is no reliable open local ML model
for that wall. This script opens a real Chromium window; after you complete the
puzzle, cookies are saved under data/browser_sessions/ and 24/7 polling reuses them
until the WAF token expires (then run this again).

Usage:
  source .venv/bin/activate
  export PYTHONPATH=.
  python scripts/human_solve_captcha.py
  # optional URL / session name:
  python scripts/human_solve_captcha.py https://secure.itinio.com/sanmateo/memorial-park san_mateo_azalea_flat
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
# Save under both campground session names so both SMC parks share the token
DEFAULT_SESSIONS = ["san_mateo_azalea_flat", "san_mateo_sequoia_flat", "san_mateo_shared"]


async def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    session_names = (
        [sys.argv[2]]
        if len(sys.argv) > 2
        else DEFAULT_SESSIONS
    )

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("Install: pip install playwright && playwright install chromium")
        return 1

    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    print("=" * 60)
    print("HUMAN CAPTCHA SOLVE (local, free)")
    print("=" * 60)
    print(f"URL: {url}")
    print("A Chromium window will open.")
    print("1) Complete the AWS WAF / Human Verification puzzle yourself.")
    print("2) Wait until you see the real reservation / Memorial Park page.")
    print("3) Come back here and press ENTER to save the session.")
    print("No local ML model can reliably solve AWS WAF; this is the free path.")
    print("=" * 60)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            locale="en-US",
        )
        page = await context.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=90000)
        print(f"\nOpened: {page.url}")
        print("Solve the captcha in the browser window, then press ENTER here…")
        await asyncio.get_event_loop().run_in_executor(None, input)

        html = await page.content()
        final = page.url
        still_waf = _is_aws_waf_page(html)
        if still_waf:
            print("\nWARNING: page still looks like AWS WAF. Session may not work.")
            print("Press ENTER again to save anyway, or Ctrl+C to abort.")
            await asyncio.get_event_loop().run_in_executor(None, input)

        state = await context.storage_state()
        cookies = {c["name"]: c["value"] for c in await context.cookies()}
        has_token = "aws-waf-token" in cookies
        print(f"final_url={final}")
        print(f"aws-waf-token present={has_token}")
        print(f"cookie count={len(cookies)}")

        for name in session_names:
            path = _session_path(name)
            _write_private_json(path, state)
            meta = {
                "saved_at": datetime.utcnow().isoformat() + "Z",
                "url": final,
                "method": "human_local",
                "captcha_solved": not still_waf,
                "has_aws_waf_token": has_token,
            }
            _write_private_json(path.with_suffix(".meta.json"), meta)
            print(f"saved → {path}")

        await browser.close()

    print("\nDone. Restart or wait for the next scan cycle.")
    print("Polling will reuse these cookies until WAF expires, then re-run this script")
    print("If it expires, repeat the human verification in this browser.")
    print(f"Sessions dir: {SESSION_DIR}")
    return 0 if not still_waf else 3


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
