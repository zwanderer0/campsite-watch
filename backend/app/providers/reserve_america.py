"""ReserveAmerica public calendar inventory through a normal Chromium browser.

The East Bay facilities in the catalog expose a server-rendered, fourteen-day
``campsite-availability`` matrix.  This adapter reads that public matrix with
Playwright, preserving the same browser/session behavior an owner sees.  It
does not solve challenges, disguise the browser, place inventory in a cart, or
book anything.

Completeness is deliberately strict.  A scan is COMPLETE only after every
requested fourteen-day block proves:

* the expected facility URL and visible facility/date-range echo,
* a contiguous ``Sites X - Y of N`` page range,
* all pages through N, with the exact number of rows on each page, and
* exactly fourteen recognized availability cells for every site row.

Any drift or challenge makes the entire result PARTIAL with no inventory rows,
so an incomplete page can never create or close an opening.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from backend.app.core.config import get_settings
from backend.app.core.expert_criteria import looks_rv_only
from backend.app.models.schemas import AvailabilityStatus, Campground, CoverageMode
from backend.app.providers.base import (
    BaseProvider,
    ScanResult,
    SiteNight,
    SnapshotCompleteness,
)
from backend.app.services.browser_session import (
    _is_aws_waf_page,
    _is_recaptcha_page,
    _session_path,
    _write_private_json,
)

A1_ORIGIN = "https://a1.reserveamerica.com"
CALENDAR_DAYS = 14
MAX_PAGES = 100

PageLoader = Callable[[str], Awaitable["BrowserPage"]]


@dataclass(frozen=True, slots=True)
class BrowserPage:
    """Sanitized result of one browser navigation."""

    html: str
    final_url: str
    status: int = 200


@dataclass(slots=True)
class ParsedCalendarPage:
    """One fully inspected page of a fourteen-day calendar block."""

    site_nights: list[SiteNight] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    range_start: Optional[int] = None
    range_end: Optional[int] = None
    total_sites: Optional[int] = None
    site_ids: set[str] = field(default_factory=set)

    @property
    def complete(self) -> bool:
        return (
            not self.errors
            and self.range_start is not None
            and self.range_end is not None
            and self.total_sites is not None
        )


class ReserveAmericaProvider(BaseProvider):
    key = "reserve_america"

    def __init__(self, *, page_loader: PageLoader | None = None) -> None:
        # Tests inject a deterministic fixture loader.  Production keeps one
        # Chromium context open for the whole park scan.
        self._page_loader = page_loader

    async def scan(self, campground: Campground, nights: list[date]) -> ScanResult:
        requested_nights = sorted(set(nights))
        attrs = campground.attributes or {}

        if not bool(attrs.get("permit_recurring_poll")):
            return self._result(
                campground,
                ok=True,
                completeness=SnapshotCompleteness.PROBE,
                notes=(
                    "ReserveAmerica browser inventory is not enabled for this "
                    "catalog row (permit_recurring_poll=false)."
                ),
            )

        if not requested_nights:
            return self._result(
                campground,
                ok=True,
                completeness=SnapshotCompleteness.COMPLETE,
                scoped_nights=[],
                notes="No requested nights; no browser navigation was needed.",
            )

        config_error = self._catalog_error(campground)
        if config_error:
            return self._result(
                campground,
                ok=False,
                completeness=SnapshotCompleteness.PARTIAL,
                error=config_error,
                notes="ReserveAmerica catalog identifiers were incomplete.",
            )

        try:
            if self._page_loader is not None:
                return await self._scan_with_loader(
                    campground,
                    requested_nights,
                    self._page_loader,
                )
            return await self._scan_in_browser(campground, requested_nights)
        except Exception as exc:  # noqa: BLE001
            return self._result(
                campground,
                ok=False,
                completeness=SnapshotCompleteness.PARTIAL,
                error=f"ReserveAmerica browser scan failed: {exc}",
                notes="No inventory was accepted from the failed browser scan.",
            )

    async def _scan_in_browser(
        self,
        campground: Campground,
        requested_nights: list[date],
    ) -> ScanResult:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return self._result(
                campground,
                ok=False,
                completeness=SnapshotCompleteness.PARTIAL,
                error=(
                    "ReserveAmerica browser unavailable: install Playwright and "
                    "its Chromium browser."
                ),
            )

        settings = get_settings()
        session_path = _session_path("auth_reserve_america")
        storage_state: dict[str, Any] | None = None
        if session_path.exists():
            try:
                storage_state = json.loads(
                    session_path.read_text(encoding="utf-8")
                )
            except Exception:  # noqa: BLE001
                # Public inventory does not require login.  A malformed optional
                # account state must not prevent a clean public browser context.
                storage_state = None

        async with async_playwright() as playwright:
            launch_kwargs: dict[str, Any] = {
                "headless": settings.reserveamerica_browser_headless,
            }
            if not settings.reserveamerica_browser_headless:
                # The provider requires a real windowed browser, but the scan
                # window must not keep grabbing the owner's screen: park it
                # off-screen. Page rendering and the served matrix are
                # unaffected by window position.
                launch_kwargs["args"] = ["--window-position=-2400,-2400"]
            browser = await playwright.chromium.launch(**launch_kwargs)
            try:
                context_kwargs: dict[str, Any] = {
                    "viewport": {"width": 1440, "height": 1000},
                    "locale": "en-US",
                }
                if storage_state is not None:
                    context_kwargs["storage_state"] = storage_state
                context = await browser.new_context(**context_kwargs)
                page = await context.new_page()

                async def loader(url: str) -> BrowserPage:
                    response = await page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=90_000,
                    )
                    # The table is server-rendered, but a short settle lets the
                    # client preserve canonical URLs and accessibility labels.
                    try:
                        await page.wait_for_selector(
                            "table tbody tr",
                            state="attached",
                            timeout=20_000,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    await page.wait_for_timeout(750)
                    return BrowserPage(
                        html=await page.content(),
                        final_url=page.url,
                        status=response.status if response is not None else 0,
                    )

                result = await self._scan_with_loader(
                    campground,
                    requested_nights,
                    loader,
                )
                # Only refresh an already-existing owner session file.  Public
                # inventory scans do not create a misleading "authenticated"
                # state when no account session was supplied.
                if storage_state is not None:
                    try:
                        _write_private_json(
                            session_path,
                            await context.storage_state(),
                        )
                    except Exception:  # noqa: BLE001
                        pass
                return result
            finally:
                await browser.close()

    async def _scan_with_loader(
        self,
        campground: Campground,
        requested_nights: list[date],
        loader: PageLoader,
    ) -> ScanResult:
        blocks = self._night_blocks(requested_nights)
        accepted: list[SiteNight] = []
        errors: list[str] = []
        total_pages = 0
        total_sites = 0
        expected_observations = 0

        for block_start, scoped in blocks:
            page_number = 0
            expected_range_start = 1
            block_total: Optional[int] = None
            block_page_size: Optional[int] = None
            block_site_ids: set[str] = set()

            while page_number < MAX_PAGES:
                url = self.calendar_url(
                    campground,
                    block_start=block_start,
                    page_number=page_number,
                )
                try:
                    loaded = await loader(url)
                except Exception as exc:  # noqa: BLE001
                    errors.append(
                        f"{block_start.isoformat()} page {page_number + 1}: "
                        f"browser navigation failed: {exc}"
                    )
                    break

                challenge = self._challenge_error(loaded)
                if challenge:
                    # This exact phrase is consumed by the existing human-action
                    # path and produces a private-browser/Telegram handoff.
                    errors.append(
                        f"{block_start.isoformat()} page {page_number + 1}: "
                        f"human verification detected: {challenge}"
                    )
                    break

                parsed = self.parse_calendar_page(
                    campground,
                    loaded.html,
                    final_url=loaded.final_url,
                    block_start=block_start,
                    page_number=page_number,
                    requested_nights=set(scoped),
                )
                if parsed.errors:
                    errors.extend(
                        f"{block_start.isoformat()} page {page_number + 1}: {error}"
                        for error in parsed.errors
                    )
                    break

                assert parsed.range_start is not None
                assert parsed.range_end is not None
                assert parsed.total_sites is not None
                if parsed.range_start != expected_range_start:
                    errors.append(
                        f"{block_start.isoformat()} page {page_number + 1}: "
                        f"non-contiguous site range began at {parsed.range_start}; "
                        f"expected {expected_range_start}"
                    )
                    break

                page_size = parsed.range_end - parsed.range_start + 1
                if page_number == 0:
                    block_total = parsed.total_sites
                    block_page_size = page_size
                    if block_total < 1 or block_page_size < 1:
                        errors.append(
                            f"{block_start.isoformat()} page 1: invalid pagination totals"
                        )
                        break
                    expected_pages = math.ceil(block_total / block_page_size)
                    if expected_pages > MAX_PAGES:
                        errors.append(
                            f"{block_start.isoformat()}: pagination exceeded safety limit"
                        )
                        break
                elif parsed.total_sites != block_total:
                    errors.append(
                        f"{block_start.isoformat()} page {page_number + 1}: "
                        "site total changed between pages"
                    )
                    break

                duplicates = block_site_ids.intersection(parsed.site_ids)
                if duplicates:
                    errors.append(
                        f"{block_start.isoformat()} page {page_number + 1}: "
                        f"duplicate site IDs across pages: {sorted(duplicates)[:3]}"
                    )
                    break
                block_site_ids.update(parsed.site_ids)
                accepted.extend(parsed.site_nights)
                total_pages += 1

                if parsed.range_end == block_total:
                    assert block_total is not None
                    assert block_page_size is not None
                    expected_pages = math.ceil(block_total / block_page_size)
                    if page_number + 1 != expected_pages:
                        errors.append(
                            f"{block_start.isoformat()}: reached final site range on "
                            f"page {page_number + 1}, expected {expected_pages} pages"
                        )
                    if len(block_site_ids) != block_total:
                        errors.append(
                            f"{block_start.isoformat()}: parsed "
                            f"{len(block_site_ids)} unique sites, expected {block_total}"
                        )
                    total_sites += block_total
                    expected_observations += block_total * len(scoped)
                    break

                expected_range_start = parsed.range_end + 1
                page_number += 1
            else:
                errors.append(
                    f"{block_start.isoformat()}: pagination did not terminate"
                )

            # Never continue into another block after one untrusted block.  The
            # final result remains PARTIAL and does not expose earlier rows.
            if errors:
                break

        if errors:
            error_text = "; ".join(dict.fromkeys(errors))
            human_blocked = "human verification detected" in error_text.lower()
            return self._result(
                campground,
                ok=False,
                completeness=SnapshotCompleteness.PARTIAL,
                error=error_text,
                notes=(
                    (
                        "Human verification detected in the normal "
                        "ReserveAmerica browser; "
                        if human_blocked
                        else ""
                    )
                    + "ReserveAmerica calendar proof incomplete; fail-closed: "
                    "zero inventory rows accepted."
                ),
            )

        requested_set = set(requested_nights)
        observed_keys = {
            (row.campsite_id, row.night_date) for row in accepted
        }
        if (
            any(row.night_date not in requested_set for row in accepted)
            or len(observed_keys) != len(accepted)
            or len(accepted) != expected_observations
        ):
            return self._result(
                campground,
                ok=False,
                completeness=SnapshotCompleteness.PARTIAL,
                error=(
                    "ReserveAmerica calendar proof incomplete: requested "
                    "site/night coverage did not match the verified page totals."
                ),
                notes="Fail-closed: zero inventory rows accepted.",
            )

        return self._result(
            campground,
            ok=True,
            completeness=SnapshotCompleteness.COMPLETE,
            site_nights=accepted,
            scoped_nights=requested_nights,
            notes=(
                "ReserveAmerica public fourteen-day campsite matrix; "
                f"blocks={len(blocks)}; pages={total_pages}; "
                f"site_rows_across_blocks={total_sites}; "
                f"requested_site_nights={len(accepted)}; all page/range/cell "
                "proofs complete; official site/date links retained."
            ),
        )

    def parse_calendar_page(
        self,
        campground: Campground,
        html: str,
        *,
        final_url: str,
        block_start: date,
        page_number: int,
        requested_nights: set[date],
    ) -> ParsedCalendarPage:
        """Parse one SSR calendar page without inferring an unknown status."""

        parsed = ParsedCalendarPage()
        if not html.strip():
            parsed.errors.append("calendar page was empty")
            return parsed

        url_error = self._validate_calendar_url(
            campground,
            final_url,
            block_start=block_start,
            page_number=page_number,
        )
        if url_error:
            parsed.errors.append(url_error)

        soup = BeautifulSoup(html, "lxml")
        visible_text = " ".join(soup.stripped_strings)
        normalized_visible = self._normalize(visible_text)
        aliases = self._facility_aliases(campground)
        if not any(alias in normalized_visible for alias in aliases):
            parsed.errors.append("visible facility heading did not match the catalog")

        block_dates = [
            block_start + timedelta(days=offset)
            for offset in range(CALENDAR_DAYS)
        ]
        expected_range_text = (
            f"{block_dates[0]:%b %d %Y} - {block_dates[-1]:%b %d %Y}"
        )
        if self._normalize(expected_range_text) not in normalized_visible:
            parsed.errors.append(
                f"visible date range did not echo {expected_range_text}"
            )

        pagination = re.search(
            r"\bSites?\s+(\d+)\s*-\s*(\d+)\s+of\s+(\d+)\b",
            visible_text,
            flags=re.IGNORECASE,
        )
        if pagination is None:
            parsed.errors.append("missing 'Sites X - Y of N' pagination proof")
        else:
            parsed.range_start = int(pagination.group(1))
            parsed.range_end = int(pagination.group(2))
            parsed.total_sites = int(pagination.group(3))
            if not (
                1
                <= parsed.range_start
                <= parsed.range_end
                <= parsed.total_sites
            ):
                parsed.errors.append("invalid site pagination range")

        table = self._calendar_table(soup)
        if table is None:
            parsed.errors.append("calendar table/header selector was not found")
            return parsed

        headers = table.select("thead th")
        if len(headers) != CALENDAR_DAYS + 2:
            parsed.errors.append(
                f"calendar header had {len(headers)} cells; expected 16"
            )
        else:
            if "site" not in self._normalize(headers[0].get_text(" ", strip=True)):
                parsed.errors.append("first calendar header was not Site #")
            if "loop" not in self._normalize(headers[1].get_text(" ", strip=True)):
                parsed.errors.append("second calendar header was not Loop")
            for offset, expected in enumerate(block_dates, start=2):
                token = headers[offset].get_text(" ", strip=True)
                day_pattern = rf"\b0?{expected.day}\b"
                if (
                    re.search(day_pattern, token) is None
                    or expected.strftime("%a").lower() not in token.lower()
                ):
                    parsed.errors.append(
                        f"calendar date header {offset - 1} did not match "
                        f"{expected:%Y-%m-%d}"
                    )

        rows = table.select("tbody tr")
        if parsed.range_start is not None and parsed.range_end is not None:
            expected_rows = parsed.range_end - parsed.range_start + 1
            if len(rows) != expected_rows:
                parsed.errors.append(
                    f"calendar page had {len(rows)} site rows; expected {expected_rows}"
                )
        if not rows:
            parsed.errors.append("calendar page contained no site rows")

        for row_number, row in enumerate(rows, start=1):
            row_result = self._parse_site_row(
                campground,
                row,
                row_number=row_number,
                block_dates=block_dates,
                requested_nights=requested_nights,
            )
            parsed.errors.extend(row_result.errors)
            if row_result.site_ids:
                site_id = next(iter(row_result.site_ids))
                if site_id in parsed.site_ids:
                    parsed.errors.append(
                        f"row {row_number}: duplicate site ID {site_id}"
                    )
                parsed.site_ids.add(site_id)
            parsed.site_nights.extend(row_result.site_nights)

        return parsed

    def _parse_site_row(
        self,
        campground: Campground,
        row: Tag,
        *,
        row_number: int,
        block_dates: list[date],
        requested_nights: set[date],
    ) -> ParsedCalendarPage:
        parsed = ParsedCalendarPage()
        cells = row.find_all("td", recursive=False)
        if len(cells) != CALENDAR_DAYS + 2:
            parsed.errors.append(
                f"row {row_number}: had {len(cells)} cells; expected 16"
            )
            return parsed

        availability_cells = [
            cell
            for cell in cells
            if "availability-cell" in {
                str(value).lower() for value in (cell.get("class") or [])
            }
        ]
        if len(availability_cells) != CALENDAR_DAYS:
            parsed.errors.append(
                f"row {row_number}: had {len(availability_cells)} availability "
                "cells; expected 14"
            )
            return parsed
        if availability_cells != cells[2:]:
            parsed.errors.append(
                f"row {row_number}: availability cells were not aligned after Site/Loop"
            )
            return parsed

        link = cells[0].select_one("a[href*='/campsite-booking']")
        if link is None:
            parsed.errors.append(
                f"row {row_number}: missing official campsite-booking link"
            )
            return parsed
        official_href = urljoin(A1_ORIGIN, str(link.get("href") or ""))
        site_id = self._site_id_from_booking_href(official_href)
        if not site_id:
            parsed.errors.append(
                f"row {row_number}: booking link did not contain a stable site ID"
            )
            return parsed
        parsed.site_ids.add(site_id)

        site_label = " ".join(link.get_text(" ", strip=True).split())
        if not site_label:
            parsed.errors.append(f"row {row_number}: site label was empty")
            return parsed
        loop = " ".join(cells[1].get_text(" ", strip=True).split())
        if not loop:
            parsed.errors.append(f"row {row_number}: loop label was empty")
            return parsed

        aria_node = row.find(attrs={"aria-label": re.compile(r"Site Type:", re.I)})
        aria_label = (
            " ".join(str(aria_node.get("aria-label") or "").split())
            if isinstance(aria_node, Tag)
            else ""
        )
        details = self._site_details(aria_label)
        if details is None:
            parsed.errors.append(
                f"row {row_number}: missing or unrecognized site detail aria-label"
            )
            return parsed

        if self._site_number(details["site"]) != self._site_number(site_label):
            parsed.errors.append(
                f"row {row_number}: site detail label did not match link text"
            )
        if self._normalize(details["loop"]) != self._normalize(loop):
            parsed.errors.append(
                f"row {row_number}: site detail loop did not match Loop cell"
            )

        statuses: list[str] = []
        status_labels: list[str] = []
        for offset, cell in enumerate(availability_cells):
            status, label = self._status_from_cell(cell)
            if status is None:
                parsed.errors.append(
                    f"row {row_number}: unrecognized status for "
                    f"{block_dates[offset].isoformat()}"
                )
            statuses.append(status or AvailabilityStatus.UNKNOWN.value)
            status_labels.append(label)

        # Do not emit even the recognized cells from a malformed row.
        if parsed.errors:
            return parsed

        site_type = details["site_type"]
        attrs: dict[str, Any] = {
            "source": "reserveamerica_public_calendar",
            "facility_id": str(
                (campground.attributes or {}).get("ra_facility_id") or ""
            ),
            "unit_id": site_id,
            "site_number": site_label,
            "name": f"Site {site_label}",
            "loop": loop,
            "campsite_type": site_type,
            "site_type": site_type,
            "rv_only": looks_rv_only(site_type),
            "official_booking_href": official_href,
            "site_detail_aria_label": aria_label,
        }
        if details.get("max_people"):
            attrs["max_people"] = details["max_people"]
        if details.get("equipment"):
            attrs["equipment_length_driveway"] = details["equipment"]
            attrs["access"] = "drive-in"

        for offset, night in enumerate(block_dates):
            if night not in requested_nights:
                continue
            parsed.site_nights.append(
                SiteNight(
                    provider=self.key,
                    campground_external_id=campground.external_id,
                    park_name=campground.park_name,
                    campground_name=campground.campground_name,
                    campsite_id=site_id,
                    campsite_name=f"Site {site_label}",
                    night_date=night,
                    status=statuses[offset],
                    site_attributes={
                        **attrs,
                        "availability_label": status_labels[offset],
                    },
                    booking_url=self._booking_url_for_stay(
                        official_href,
                        start=night,
                        nights=1,
                    ),
                    raw={
                        "source": "reserveamerica_public_calendar",
                        "page_status": status_labels[offset],
                    },
                )
            )
        return parsed

    @staticmethod
    def _night_blocks(nights: list[date]) -> list[tuple[date, list[date]]]:
        """Group requested nights into non-overlapping fourteen-day matrices."""

        remaining = sorted(set(nights))
        blocks: list[tuple[date, list[date]]] = []
        while remaining:
            start = remaining[0]
            end = start + timedelta(days=CALENDAR_DAYS - 1)
            scoped = [night for night in remaining if night <= end]
            blocks.append((start, scoped))
            selected = set(scoped)
            remaining = [night for night in remaining if night not in selected]
        return blocks

    @classmethod
    def calendar_url(
        cls,
        campground: Campground,
        *,
        block_start: date,
        page_number: int,
    ) -> str:
        attrs = campground.attributes or {}
        slug = str(attrs.get("ra_slug") or "").strip()
        contract = str(attrs.get("ra_contract_code") or "").strip()
        facility = str(attrs.get("ra_facility_id") or "").strip()
        query = urlencode(
            {
                "arrivalDate": block_start.isoformat(),
                "lengthOfStay": 1,
                "availStartDate": block_start.isoformat(),
                "pageNumber": page_number,
            }
        )
        return (
            f"{A1_ORIGIN}/explore/{slug}/{contract}/{facility}/"
            f"campsite-availability?{query}"
        )

    @classmethod
    def _validate_calendar_url(
        cls,
        campground: Campground,
        final_url: str,
        *,
        block_start: date,
        page_number: int,
    ) -> Optional[str]:
        expected = urlsplit(
            cls.calendar_url(
                campground,
                block_start=block_start,
                page_number=page_number,
            )
        )
        actual = urlsplit(final_url)
        if (
            actual.scheme.lower() != "https"
            or (actual.hostname or "").lower() != "a1.reserveamerica.com"
            or actual.path.rstrip("/").lower()
            != expected.path.rstrip("/").lower()
        ):
            return "browser ended on the wrong facility/calendar URL"
        query = parse_qs(actual.query)
        expected_query = parse_qs(expected.query)
        for key in ("arrivalDate", "availStartDate", "lengthOfStay", "pageNumber"):
            if query.get(key) != expected_query.get(key):
                return f"calendar URL did not echo expected {key}"
        return None

    @staticmethod
    def _catalog_error(campground: Campground) -> Optional[str]:
        attrs = campground.attributes or {}
        slug = str(attrs.get("ra_slug") or "")
        contract = str(attrs.get("ra_contract_code") or "")
        facility = str(attrs.get("ra_facility_id") or "")
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            return "ReserveAmerica catalog ra_slug is missing or invalid"
        if not re.fullmatch(r"[A-Za-z0-9]+", contract):
            return "ReserveAmerica catalog ra_contract_code is missing or invalid"
        if not re.fullmatch(r"\d+", facility):
            return "ReserveAmerica catalog ra_facility_id is missing or invalid"
        return None

    @staticmethod
    def _challenge_error(page: BrowserPage) -> Optional[str]:
        html = page.html or ""
        lowered = html.lower()
        if page.status == 403:
            return "ReserveAmerica returned HTTP 403"
        if _is_aws_waf_page(html) or _is_recaptcha_page(html):
            return "ReserveAmerica presented a CAPTCHA/human-verification page"
        if any(
            marker in lowered
            for marker in (
                "verify you are human",
                "cf-chl-",
                "access denied",
                "attention required! | cloudflare",
            )
        ):
            return "ReserveAmerica presented a browser challenge"
        if page.status >= 400:
            return f"ReserveAmerica returned HTTP {page.status}"
        return None

    @staticmethod
    def _calendar_table(soup: BeautifulSoup) -> Optional[Tag]:
        for table in soup.find_all("table"):
            headers = table.select("thead th")
            if len(headers) < 2:
                continue
            first = " ".join(headers[0].get_text(" ", strip=True).lower().split())
            second = " ".join(headers[1].get_text(" ", strip=True).lower().split())
            if "site" in first and "loop" in second:
                return table
        return None

    @staticmethod
    def _status_from_cell(cell: Tag) -> tuple[Optional[str], str]:
        classes = {str(value).lower() for value in (cell.get("class") or [])}
        label = " ".join(cell.get_text(" ", strip=True).split())
        normalized = label.lower()

        available_class = "bg-available" in classes
        unavailable_classes = {
            "bg-reserved",
            "bg-unavailable",
            "bg-not-available",
            "bg-closed",
            "bg-restricted",
            "bg-first-come-first-served",
            "bg-walk-up",
            "bg-local-sale",
            "bg-hold",
            "bg-lottery",
            "bg-available-not-online",
        }
        unavailable_class = bool(classes.intersection(unavailable_classes))

        unavailable_text = any(
            marker in normalized
            for marker in (
                "reserved",
                "not available",
                "unavailable",
                "closed",
                "restricted",
                "first come",
                "walk up",
                "walk-up",
                "local sale",
                "call center",
                "hold",
                "lottery",
                "not reservable",
            )
        )
        available_text = (
            "available" in normalized and not unavailable_text
        )

        if available_class and available_text and not unavailable_class:
            return AvailabilityStatus.AVAILABLE.value, label
        if unavailable_class and unavailable_text and not available_class:
            return AvailabilityStatus.UNAVAILABLE.value, label
        return None, label

    @staticmethod
    def _site_details(aria_label: str) -> Optional[dict[str, str]]:
        if not aria_label:
            return None
        match = re.search(
            r"Site:\s*(?P<site>.*?),\s*"
            r"Loop:\s*(?P<loop>.*?),\s*"
            r"Site Type:\s*(?P<site_type>.*?)"
            r"(?:,\s*,|,\s*Max\s*#\s*of\s*People:|$)",
            aria_label,
            flags=re.IGNORECASE,
        )
        if match is None:
            return None
        values = {
            key: " ".join(value.split())
            for key, value in match.groupdict().items()
        }
        if not all(values.values()):
            return None
        max_people = re.search(
            r"Max\s*#\s*of\s*People:\s*([^,]+)",
            aria_label,
            flags=re.IGNORECASE,
        )
        equipment = re.search(
            r"Equipment\s*Length\s*/\s*Driveway:\s*([^,]+)",
            aria_label,
            flags=re.IGNORECASE,
        )
        values["max_people"] = (
            " ".join(max_people.group(1).split()) if max_people else ""
        )
        values["equipment"] = (
            " ".join(equipment.group(1).split()) if equipment else ""
        )
        return values

    @staticmethod
    def _site_id_from_booking_href(href: str) -> Optional[str]:
        parts = urlsplit(href)
        if (
            parts.scheme.lower() != "https"
            or (parts.hostname or "").lower() != "a1.reserveamerica.com"
        ):
            return None
        segments = [segment for segment in parts.path.split("/") if segment]
        if not segments or segments[-1].lower() != "campsite-booking":
            return None
        if len(segments) < 2 or not re.fullmatch(r"\d+", segments[-2]):
            return None
        return segments[-2]

    @classmethod
    def _booking_url_for_stay(
        cls,
        href: str,
        *,
        start: date,
        nights: int,
    ) -> str:
        parts = urlsplit(href)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query["availStartDate"] = start.isoformat()
        query["arrivalDate"] = start.isoformat()
        query["lengthOfStay"] = str(max(1, nights))
        return urlunsplit(
            (
                "https",
                "a1.reserveamerica.com",
                parts.path,
                urlencode(query),
                "",
            )
        )

    @staticmethod
    def _site_number(value: str) -> str:
        match = re.search(r"\d+", value)
        if match:
            return str(int(match.group(0)))
        return re.sub(r"[^a-z0-9]+", "", value.lower())

    @classmethod
    def _facility_aliases(cls, campground: Campground) -> set[str]:
        attrs = campground.attributes or {}
        values = [
            campground.campground_name,
            attrs.get("ra_query"),
            *(attrs.get("ra_alert_names") or []),
        ]
        return {
            normalized
            for value in values
            if (normalized := cls._normalize(str(value or "")))
        }

    @staticmethod
    def _normalize(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    @staticmethod
    def _result(
        campground: Campground,
        *,
        ok: bool,
        completeness: SnapshotCompleteness,
        site_nights: Optional[list[SiteNight]] = None,
        error: Optional[str] = None,
        notes: str = "",
        scoped_nights: Optional[list[date]] = None,
    ) -> ScanResult:
        return ScanResult(
            campground_external_id=campground.external_id,
            provider="reserve_america",
            ok=ok,
            site_nights=site_nights or [],
            error=error,
            coverage_mode=CoverageMode.LOCAL_POLLING.value,
            notes=notes,
            scanned_at=datetime.utcnow(),
            snapshot_completeness=completeness.value,
            scoped_nights=scoped_nights or [],
        )
