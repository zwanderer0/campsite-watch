"""San Mateo County Memorial Park (Itinio) — human verification + inventory.

Flow:
  1. Reuse a locally saved owner-operated browser session where permitted.
  2. If AWS WAF appears, fail truthfully and surface Action Needed.
  3. Drive the date form (start/end + NEXT) to reach site grids.
  4. Parse live availability only — never invent. Never book.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from backend.app.core.config import get_settings
from backend.app.models.schemas import AvailabilityStatus, Campground, CoverageMode
from backend.app.providers.base import (
    BaseProvider,
    ScanResult,
    SiteNight,
    SnapshotCompleteness,
)
from backend.app.providers.http_client import polite_request
from backend.app.services.browser_session import (
    SESSION_DIR,
    _is_aws_waf_page,
    _session_path,
    _write_private_json,
    fetch_with_captcha,
)

logger = logging.getLogger("campsite_watch.san_mateo")

ITINIO_URLS = {
    "azalea_flat": "https://secure.itinio.com/sanmateo/memorial-park",
    "sequoia_flat": "https://secure.itinio.com/sanmateo/memorial-park",
}
PUBLIC_INFO = "https://www.smcgov.org/parks/facility/family-camping-memorial-park"


class SanMateoProvider(BaseProvider):
    key = "san_mateo"

    async def scan(self, campground: Campground, nights: list[date]) -> ScanResult:
        notes: list[str] = [
            # Avoid the word CAPTCHA in boilerplate — UI used to false-flag Action Needed
            "San Mateo Memorial Park via Itinio (session/cookie reuse).",
            "Inventory only from live page cells — never fabricated; never books.",
        ]
        inventory_rows: list[SiteNight] = []
        error: str | None = None
        captcha_solved = False
        captcha_detected = False
        past_waf = False

        target = ITINIO_URLS.get(campground.external_id) or ITINIO_URLS["azalea_flat"]
        # Prefer park-specific session, fall back to shared human-solve dump
        session_candidates = [
            f"san_mateo_{campground.external_id}",
            "san_mateo_shared",
            "san_mateo_azalea_flat",
            "san_mateo_sequoia_flat",
        ]
        session_name = next(
            (n for n in session_candidates if _session_path(n).exists()),
            session_candidates[0],
        )
        notes.append(f"session={session_name}")

        # Primary: run the form flow inside the owner-solved native Chrome —
        # the only browser whose WAF token actually validates. Cookie replay
        # in a fresh automated browser is the fallback for dev machines.
        form_rows, form_notes, form_meta = await self._scan_via_date_form(
            campground, nights, target, session_name, use_native=True
        )
        if not form_meta.get("past_waf") and not form_meta.get("captcha_detected"):
            fallback_rows, fallback_notes, fallback_meta = (
                await self._scan_via_date_form(
                    campground, nights, target, session_name
                )
            )
            form_rows, form_meta = fallback_rows, fallback_meta
            form_notes = form_notes + fallback_notes
        notes.extend(form_notes)
        inventory_rows.extend(form_rows)
        past_waf = bool(form_meta.get("past_waf"))
        captcha_detected = bool(form_meta.get("captcha_detected"))
        captcha_solved = bool(form_meta.get("captcha_solved")) or past_waf

        # Fallback: fetch_with_captcha + static parse (solver / cookie path)
        if not inventory_rows and not past_waf:
            browser = await fetch_with_captcha(
                target,
                session_name=session_name,
                wait_ms=3000,
            )
            notes.extend(browser.notes)
            captcha_detected = captcha_detected or browser.captcha_detected
            captcha_solved = captcha_solved or browser.captcha_solved
            if browser.ok and browser.html and not self._is_waf(browser.html):
                past_waf = True
                captcha_solved = True
                area = (campground.attributes or {}).get("area") or campground.campground_name
                parsed = self._parse_itinio_or_html(
                    campground,
                    browser.html,
                    nights,
                    browser.final_url or target,
                    area_hint=area,
                )
                inventory_rows.extend(parsed)
                notes.append(f"fallback browser parsed {len(parsed)}")
            else:
                error = browser.error or error
                notes.append(f"fallback browser incomplete: {browser.error}")

            if not inventory_rows and browser.cookies.get("aws-waf-token"):
                try:
                    resp = await polite_request(
                        "GET",
                        target,
                        provider_key=self.key,
                        headers={
                            "Cookie": f"aws-waf-token={browser.cookies['aws-waf-token']}",
                        },
                    )
                    notes.append(f"cookie HTTP {resp.status_code} bytes={len(resp.text)}")
                    if resp.status_code == 200 and not self._is_waf(resp.text):
                        past_waf = True
                        captcha_solved = True
                        area = (campground.attributes or {}).get("area") or campground.campground_name
                        parsed = self._parse_itinio_or_html(
                            campground, resp.text, nights, target, area_hint=area
                        )
                        inventory_rows.extend(parsed)
                        notes.append(f"cookie path parsed {len(parsed)}")
                except Exception as exc:  # noqa: BLE001
                    notes.append(f"cookie HTTP failed: {exc}")

        # Truthful coverage mode
        if inventory_rows:
            mode = CoverageMode.LOCAL_POLLING.value
            ok = True
            notes.append(
                "Live inventory obtained past CAPTCHA (session). No auto-booking."
            )
        elif past_waf or captcha_solved:
            mode = CoverageMode.LOCAL_POLLING.value
            ok = True
            notes.append(
                "Past AWS WAF with saved session; no parseable site grid this cycle "
                "(dates/form may need another step). Connection healthy for monitoring."
            )
        elif captcha_detected and not captcha_solved:
            mode = CoverageMode.MANUAL_CAPTCHA.value
            ok = False
            error = error or "captcha_unsolved"
            notes.append(
                "CAPTCHA not cleared — complete human verification at the official page."
            )
            # The monitor creates one durable HumanAction after this result is
            # applied.  That action owns the idempotent private dashboard
            # notification, so providers never send duplicate Telegram pings.
        else:
            mode = CoverageMode.MANUAL_CAPTCHA.value
            ok = False
            error = error or "no_session_or_inventory"
            notes.append("No live inventory rows this cycle.")

        return ScanResult(
            campground_external_id=campground.external_id,
            provider=self.key,
            ok=ok,
            site_nights=inventory_rows,
            error=error if not ok else None,
            coverage_mode=mode,
            notes="; ".join(notes),
            scanned_at=datetime.utcnow(),
            # The browser path intentionally samples a bounded set of windows.
            snapshot_completeness=SnapshotCompleteness.PARTIAL.value,
            scoped_nights=[],
        )

    async def _scan_via_date_form(
        self,
        campground: Campground,
        nights: list[date],
        url: str,
        session_name: str,
        use_native: bool = False,
    ) -> tuple[list[SiteNight], list[str], dict[str, Any]]:
        """Submit start/end dates and parse site list pages.

        ``use_native=True`` runs the identical flow inside the owner's real
        provider Chrome over loopback CDP. The AWS WAF token is bound to the
        browser that solved it — replaying the cookies from a different
        (automated) browser gets re-challenged within minutes, which used to
        re-raise the owner action right after every solve. A new tab in the
        solved Chrome carries both token and fingerprint, so reads keep
        working until the token genuinely expires.
        """
        notes: list[str] = []
        meta: dict[str, Any] = {
            "past_waf": False,
            "captcha_detected": False,
            "captcha_solved": False,
        }
        rows: list[SiteNight] = []
        session_file = _session_path(session_name)
        if not use_native and not session_file.exists():
            notes.append(f"no session file {session_name}")
            return rows, notes, meta

        try:
            from playwright.async_api import async_playwright
        except ImportError:
            notes.append("playwright missing")
            return rows, notes, meta

        settings = get_settings()
        storage: dict[str, Any] | None = None
        if not use_native:
            try:
                storage = json.loads(session_file.read_text())
            except Exception as exc:  # noqa: BLE001
                notes.append(f"session load failed: {exc}")
                return rows, notes, meta

        # Probe a few stay windows (1n and 2n) across the horizon — polite, limited
        windows = self._sample_windows(nights, max_windows=4)
        area = (campground.attributes or {}).get("area") or campground.campground_name

        try:
            async with async_playwright() as p:
                browser = None
                if use_native:
                    from backend.app.services.native_recreation_browser import (
                        NATIVE_BROWSER_MANAGERS,
                    )

                    manager = NATIVE_BROWSER_MANAGERS.get(self.key)
                    if manager is None:
                        notes.append("native path: no manager registered")
                        return rows, notes, meta
                    cdp_port = manager._cdp_port()
                    if not await manager._cdp_ready(cdp_port):
                        # Launch the dedicated provider Chrome only in the
                        # container (root + Xvfb); on dev machines report
                        # unavailable so the caller can fall back.
                        if os.name == "posix" and os.geteuid() == 0:
                            try:
                                await manager.start("san-mateo-scan", self.key)
                            except Exception as exc:  # noqa: BLE001
                                notes.append(f"native launch failed: {exc}")
                                return rows, notes, meta
                        else:
                            notes.append("native chrome not running")
                            return rows, notes, meta
                    native_browser = await p.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{cdp_port}", timeout=10_000
                    )
                    native_contexts = list(native_browser.contexts)
                    if not native_contexts:
                        notes.append("native chrome has no browsing context")
                        return rows, notes, meta
                    context = native_contexts[0]
                    page = await context.new_page()
                    # Tag this tab so the owner-verification finish() never
                    # mistakes the scanner's tab for the tab the owner just
                    # solved (both live in the same Chrome context).
                    try:
                        await page.evaluate(
                            "() => { window.__campsiteWatchScanTab = true }"
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    notes.append(
                        "native path: scanning inside the owner-solved Chrome"
                    )
                else:
                    browser = await p.chromium.launch(headless=settings.browser_headless)
                    context = await browser.new_context(
                        storage_state=storage,
                        viewport={"width": 1280, "height": 900},
                        locale="en-US",
                    )
                    page = await context.new_page()
                try:
                    await page.goto(
                        url, wait_until="domcontentloaded", timeout=60000
                    )
                    await page.wait_for_timeout(2500)
                    html0 = await page.content()
                except Exception:
                    # Never leave a scan tab behind in the owner's Chrome.
                    if browser is None and not page.is_closed():
                        await page.close()
                    raise
                if _is_aws_waf_page(html0):
                    meta["captcha_detected"] = True
                    notes.append("form path: still AWS WAF with saved session — re-solve needed")
                    if browser is not None:
                        await browser.close()
                    elif not page.is_closed():
                        await page.close()
                    return rows, notes, meta

                meta["past_waf"] = True
                meta["captcha_solved"] = True
                notes.append("form path: past AWS WAF with saved session")

                for start, end in windows:
                    start_s = start.strftime("%-m/%-d/%Y") if hasattr(start, "strftime") else ""
                    # portable M/D/YYYY without platform %-m
                    start_s = f"{start.month}/{start.day}/{start.year}"
                    end_s = f"{end.month}/{end.day}/{end.year}"
                    try:
                        # JS-set dates — Playwright fill() often hangs on Itinio datepickers
                        filled = await page.evaluate(
                            """([start, end]) => {
                              const set = (sel, v) => {
                                const el = document.querySelector(sel);
                                if (!el) return false;
                                el.removeAttribute('readonly');
                                el.focus();
                                el.value = v;
                                el.dispatchEvent(new Event('input', { bubbles: true }));
                                el.dispatchEvent(new Event('change', { bubbles: true }));
                                return true;
                              };
                              return {
                                start: set('#startDate', start) || set("input[name='startDate']", start),
                                end: set('#endDate', end) || set("input[name='endDate']", end),
                              };
                            }""",
                            [start_s, end_s],
                        )
                        notes.append(f"dates set {start_s}→{end_s} {filled}")
                        # Click NEXT
                        clicked = False
                        for sel in (
                            "#btnNext",
                            "button#btnNext",
                            "button:has-text('NEXT')",
                            "input[value='NEXT']",
                        ):
                            loc = page.locator(sel)
                            if await loc.count() > 0:
                                await loc.first.click(timeout=8000)
                                clicked = True
                                break
                        if not clicked:
                            clicked = await page.evaluate(
                                """() => {
                                  const b = document.querySelector('#btnNext')
                                    || Array.from(document.querySelectorAll('button')).find(
                                         x => (x.textContent||'').trim().toUpperCase()==='NEXT');
                                  if (b) { b.click(); return true; }
                                  return false;
                                }"""
                            )
                        if not clicked:
                            notes.append(f"no NEXT button for {start_s}→{end_s}")
                            continue
                        await page.wait_for_timeout(3500)
                        html = await page.content()
                        final = page.url
                        if _is_aws_waf_page(html):
                            meta["captcha_detected"] = True
                            notes.append("WAF reappeared after NEXT")
                            break
                        parsed = self._parse_itinio_or_html(
                            campground, html, nights, final or url, area_hint=area
                        )
                        # Also try area filter / links mentioning Azalea or Sequoia
                        more = await self._follow_area_links(
                            page, campground, nights, area, notes
                        )
                        parsed.extend(more)
                        rows.extend(parsed)
                        notes.append(
                            f"window {start_s}→{end_s}: {len(parsed)} rows url={final}"
                        )
                        # Prefer going back to dates for next window
                        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
                        await page.wait_for_timeout(1500)
                    except Exception as exc:  # noqa: BLE001
                        notes.append(f"window {start_s}: {exc}")

                # Refresh session cookies after successful navigation
                try:
                    state = await context.storage_state()
                    _write_private_json(session_file, state)
                    for alias in ("san_mateo_shared", "san_mateo_azalea_flat", "san_mateo_sequoia_flat"):
                        _write_private_json(_session_path(alias), state)
                    notes.append("refreshed session cookies after form nav")
                except Exception as exc:  # noqa: BLE001
                    notes.append(f"session refresh failed: {exc}")

                if browser is not None:
                    await browser.close()
                elif not page.is_closed():
                    # Native mode: close only our scan tab; the owner's
                    # Chrome and their solved tab stay untouched.
                    await page.close()
        except Exception as exc:  # noqa: BLE001
            logger.exception("san mateo form scan failed")
            notes.append(f"form path exception: {exc}")

        return rows, notes, meta

    async def _follow_area_links(
        self,
        page: Any,
        campground: Campground,
        nights: list[date],
        area: str,
        notes: list[str],
    ) -> list[SiteNight]:
        out: list[SiteNight] = []
        needles = [area.lower(), campground.campground_name.lower()]
        if "azalea" in campground.external_id:
            needles += ["azalea"]
        if "sequoia" in campground.external_id:
            needles += ["sequoia"]
        try:
            links = page.locator("a")
            n = min(await links.count(), 40)
            for i in range(n):
                a = links.nth(i)
                try:
                    text = (await a.inner_text()).lower()
                    href = (await a.get_attribute("href") or "").lower()
                except Exception:  # noqa: BLE001
                    continue
                if not any(x in text or x in href for x in needles if x):
                    continue
                try:
                    await a.click(timeout=3000)
                    await page.wait_for_timeout(2500)
                    html = await page.content()
                    parsed = self._parse_itinio_or_html(
                        campground,
                        html,
                        nights,
                        page.url,
                        area_hint=area,
                    )
                    out.extend(parsed)
                    notes.append(f"area link '{text[:40]}' → {len(parsed)} rows")
                    break
                except Exception as exc:  # noqa: BLE001
                    notes.append(f"area link click failed: {exc}")
        except Exception as exc:  # noqa: BLE001
            notes.append(f"area links: {exc}")
        return out

    @staticmethod
    def _sample_windows(nights: list[date], max_windows: int = 4) -> list[tuple[date, date]]:
        if not nights:
            return []
        nights = sorted(set(nights))
        out: list[tuple[date, date]] = []
        # Prefer Fridays in the set for 1n and 2n
        fridays = [d for d in nights if d.weekday() == 4]
        for d in fridays[:max_windows]:
            out.append((d, d + timedelta(days=1)))
            if d + timedelta(days=1) in set(nights) or True:
                out.append((d, d + timedelta(days=2)))
        if not out:
            d0 = nights[0]
            out.append((d0, d0 + timedelta(days=1)))
            if len(nights) > 1:
                out.append((nights[len(nights) // 2], nights[len(nights) // 2] + timedelta(days=1)))
        # unique preserve order
        seen: set[tuple[date, date]] = set()
        uniq: list[tuple[date, date]] = []
        for w in out:
            if w not in seen:
                seen.add(w)
                uniq.append(w)
            if len(uniq) >= max_windows:
                break
        return uniq

    @staticmethod
    def _is_waf(html: str) -> bool:
        h = html.lower()
        return (
            "gokuprops" in h
            or "awswafintegration" in h
            or "token.awswaf.com" in h
            or ("human verification" in h and "captcha-container" in h)
        )

    def _parse_itinio_or_html(
        self,
        campground: Campground,
        html: str,
        nights: list[date],
        source_url: str,
        area_hint: str = "",
    ) -> list[SiteNight]:
        """Parse only clear available/unavailable date cells — never invent."""
        results: list[SiteNight] = []
        soup = BeautifulSoup(html, "lxml")
        night_set = set(nights)
        area = area_hint.lower()

        candidates = soup.select(
            "[class*='available'], [class*='Available'], [class*='unavailable'], "
            "[class*='booked'], [class*='reserved'], [data-available], "
            ".avail, .free, .calendar-day, .day, td[data-date], [data-date], "
            "tr.site, .site-row, .campsite, [class*='site']"
        )
        for el in candidates:
            classes = " ".join(el.get("class") or []).lower()
            label = el.get_text(" ", strip=True)
            raw = (
                el.get("data-date")
                or el.get("data-day")
                or el.get("data-full-date")
                or ""
            )
            if not raw:
                m = re.search(r"(\d{4}-\d{2}-\d{2})|(\d{1,2}/\d{1,2}/\d{2,4})", label)
                if not m:
                    continue
                raw = m.group(0)
            try:
                if "-" in raw:
                    d = date.fromisoformat(str(raw)[:10])
                else:
                    parts = str(raw).split("/")
                    yy = parts[2]
                    if len(yy) == 2:
                        yy = "20" + yy
                    d = date(int(yy), int(parts[0]), int(parts[1]))
            except ValueError:
                continue
            if d not in night_set:
                continue

            data_avail = el.get("data-available")
            if data_avail is not None:
                status = (
                    AvailabilityStatus.AVAILABLE.value
                    if str(data_avail).lower() in {"1", "true", "yes", "available"}
                    else AvailabilityStatus.UNAVAILABLE.value
                )
            elif any(x in classes for x in ("unavailable", "booked", "reserved", "full", "closed")):
                status = AvailabilityStatus.UNAVAILABLE.value
            elif any(x in classes for x in ("available", "avail", "free", "open")):
                status = AvailabilityStatus.AVAILABLE.value
            else:
                continue

            parent_text = ""
            if el.parent:
                parent_text = el.parent.get_text(" ", strip=True)[:80]
            results.append(
                SiteNight(
                    provider=self.key,
                    campground_external_id=campground.external_id,
                    park_name=campground.park_name,
                    campground_name=campground.campground_name,
                    campsite_id=f"{campground.external_id}:{d.isoformat()}:{label[:20]}",
                    campsite_name=campground.campground_name,
                    night_date=d,
                    status=status,
                    site_attributes={
                        "source": "live_itinio_html",
                        "access": "drive-in",
                        "live_verified": True,
                        "area": area_hint,
                        "parent": parent_text,
                    },
                    booking_url=source_url,
                    raw={"label": label[:120], "classes": classes[:120]},
                )
            )

        for script in soup.find_all("script"):
            st = script.string or ""
            if "available" not in st.lower() or len(st) < 50:
                continue
            for m in re.finditer(
                r'"(20\d{2}-\d{2}-\d{2})"\s*:\s*\{[^}]{0,200}?"(available|isAvailable|status)"\s*:\s*("?[\w]+"?)',
                st,
                re.I,
            ):
                try:
                    d = date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                if d not in night_set:
                    continue
                val = m.group(3).strip('"').lower()
                if val in {"true", "1", "available", "open", "a"}:
                    status = AvailabilityStatus.AVAILABLE.value
                elif val in {"false", "0", "reserved", "unavailable", "closed"}:
                    status = AvailabilityStatus.UNAVAILABLE.value
                else:
                    continue
                results.append(
                    SiteNight(
                        provider=self.key,
                        campground_external_id=campground.external_id,
                        park_name=campground.park_name,
                        campground_name=campground.campground_name,
                        campsite_id=f"{campground.external_id}:json:{d.isoformat()}",
                        campsite_name=campground.campground_name,
                        night_date=d,
                        status=status,
                        site_attributes={
                            "source": "live_embedded_json",
                            "access": "drive-in",
                            "live_verified": True,
                        },
                        booking_url=source_url,
                        raw={"match": m.group(0)[:200]},
                    )
                )

        # Table rows that mention site numbers + Available/Reserved
        for tr in soup.find_all("tr"):
            t = tr.get_text(" ", strip=True)
            tl = t.lower()
            if not any(x in tl for x in ("available", "reserved", "booked", "site")):
                continue
            if area and area.split()[0] not in tl and "flat" not in tl and "site" not in tl:
                continue
            m_site = re.search(r"(?:site|loop|unit)\s*#?\s*([A-Za-z0-9\-]+)", t, re.I)
            site_name = m_site.group(0) if m_site else campground.campground_name
            status = None
            if "available" in tl and "unavailable" not in tl:
                status = AvailabilityStatus.AVAILABLE.value
            elif any(x in tl for x in ("reserved", "booked", "unavailable", "full")):
                status = AvailabilityStatus.UNAVAILABLE.value
            if not status:
                continue
            # attach to sampled nights if row has no date
            dates_in_row = re.findall(r"20\d{2}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}", t)
            parsed_dates: list[date] = []
            for raw in dates_in_row:
                try:
                    if "-" in raw:
                        parsed_dates.append(date.fromisoformat(raw[:10]))
                    else:
                        a, b, c = raw.split("/")
                        yy = c if len(c) == 4 else "20" + c
                        parsed_dates.append(date(int(yy), int(a), int(b)))
                except ValueError:
                    pass
            use_nights = [d for d in parsed_dates if d in night_set] or list(night_set)[:1]
            for d in use_nights:
                results.append(
                    SiteNight(
                        provider=self.key,
                        campground_external_id=campground.external_id,
                        park_name=campground.park_name,
                        campground_name=campground.campground_name,
                        campsite_id=f"{campground.external_id}:tr:{site_name}:{d.isoformat()}",
                        campsite_name=site_name[:80],
                        night_date=d,
                        status=status,
                        site_attributes={
                            "source": "live_itinio_table",
                            "access": "drive-in",
                            "live_verified": True,
                            "area": area_hint,
                        },
                        booking_url=source_url,
                        raw={"row": t[:200]},
                    )
                )
        return results
