"""Santa Clara County Go Outside and Play live inventory adapter.

The county's camping search at
``https://gooutsideandplay.org/reservation/camping/index.asp`` is public: a
plain GET (which issues the ASP session cookie and serves the search form)
followed by a form POST returns a server-rendered result that either lists
every reservable site for the requested stay as a card, or states
``No sites are available for an arrive date of ...``. Each result page also
carries the sentence ``Sites not listed below are not available.``, which is
the completeness guarantee automated monitoring needs: absence from the page
is a truthful "not available", never a guess.

Login is required only to book, never to search, so this adapter needs no
account session and cannot break on session expiry. Cards without an online
"Reserve" button ("Not Reservable Online") are excluded — the owner books
online, so a site that cannot be reserved online is not an actionable
opening.

Scans are per-night (arrive = night, depart = night + 1) so results map
directly onto the site/night model, and are rate-limited with the same
per-provider politeness gap as every other adapter.
"""
from __future__ import annotations

import asyncio
import re
from datetime import date, timedelta
from typing import Any

import httpx
from bs4 import BeautifulSoup

from backend.app.core.config import get_settings
from backend.app.models.schemas import AvailabilityStatus, Campground, CoverageMode
from backend.app.providers.base import (
    BaseProvider,
    ScanResult,
    SiteNight,
    SnapshotCompleteness,
)

SEARCH_URL = "https://gooutsideandplay.org/reservation/camping/index.asp"
BOOKING_URL = "https://gooutsideandplay.org/reservation/camping/index.asp"

# Portal parent_idno for each configured campground external_id.
PARK_IDS = {
    "coyote_lake": "3",
    "joseph_d_grant": "6",
    "mount_madonna": "8",
    "sanborn": "9",
    "uvas_canyon": "12",
}

_NO_SITES_RE = re.compile(r"No sites are available for an arrive date", re.IGNORECASE)
_COMPLETENESS_SENTENCE = "Sites not listed below are not available."
_FEE_RE = re.compile(r"Use Fee:\s*\$([0-9][0-9,]*\.?[0-9]*)")
_SITE_NAME_RE = re.compile(r"^\s*Site:\s*(.+)$")

# Attribute phrases copied verbatim from result cards when present.
_ATTRIBUTE_PHRASES = (
    "Campfire",
    "BBQ",
    "Picnic Table",
    "Shaded Picnic Table",
    "Water",
    "Tents Allowed",
    "No Tents Allowed",
    "ADA Accessible",
    "Electric",
)


class SantaClaraSearchError(RuntimeError):
    """The portal answered, but not with a recognizable result page."""


def _form_fields(form_html: str) -> dict[str, str]:
    """Collect the search form's fields the way a browser would submit them.

    Unchecked checkboxes/radios must be omitted — submitting their values
    turns them into active filters and silently hides real availability.
    """
    soup = BeautifulSoup(form_html, "lxml")
    form = None
    for candidate in soup.find_all("form"):
        if "camping/index.asp" in str(candidate.get("action") or ""):
            form = candidate
            break
    if form is None:
        raise SantaClaraSearchError("camping search form not found")
    fields: dict[str, str] = {}
    for element in form.find_all(["input", "select"]):
        name = element.get("name")
        if not name:
            continue
        if (
            element.name == "input"
            and element.get("type") in ("checkbox", "radio")
            and not element.has_attr("checked")
        ):
            continue
        fields[name] = str(element.get("value") or "")
    return fields


def _card_site_name(card) -> str:
    for line in card.get_text("\n", strip=True).splitlines():
        match = _SITE_NAME_RE.match(line)
        if match:
            return match.group(1).strip()
    button = card.find("button", attrs={"data-siteidno": True})
    # RV/yurt-style cards title the site directly (e.g. "9RV") in the first
    # non-button text line of the card.
    for line in card.get_text("\n", strip=True).splitlines():
        text = line.strip()
        if text and text.lower() not in {"reserve", "details", "not reservable online"}:
            return text
    return str(button.get("data-siteidno")) if button else ""


def _card_attributes(card_text: str) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    site_type_match = re.search(
        r"(Camping - Tent|Camping - RV[^|\n]*|Group Camping|Yurt[^|\n]*)",
        card_text,
    )
    if site_type_match:
        attrs["site_type"] = site_type_match.group(1).strip()
    for phrase in _ATTRIBUTE_PHRASES:
        if phrase in card_text:
            attrs[phrase.lower().replace(" ", "_")] = True
    if "No Tents Allowed" in card_text:
        attrs.pop("tents_allowed", None)
        if attrs.get("site_type", "").startswith("Camping - RV"):
            attrs["rv_only"] = True
    if "Group Camping" in card_text:
        attrs["group"] = True
    if attrs.get("campfire"):
        attrs["fire_ring"] = True
    attrs["access"] = "drive-in"
    return attrs


def parse_search_results(
    html: str,
    *,
    campground: Campground,
    night: date,
) -> list[SiteNight]:
    """Parse one night's result page into AVAILABLE site/night rows.

    Raises ``SantaClaraSearchError`` when the page is neither a result
    listing nor an explicit no-availability answer, so an unexpected portal
    change can never be silently read as "everything is booked".
    """
    text = BeautifulSoup(html, "lxml").get_text(" ", strip=True)
    if _NO_SITES_RE.search(text):
        return []
    if _COMPLETENESS_SENTENCE not in text:
        raise SantaClaraSearchError(
            "result page had neither a site listing nor a no-availability notice"
        )

    soup = BeautifulSoup(html, "lxml")
    site_nights: list[SiteNight] = []
    seen: set[str] = set()
    for button in soup.find_all("button", attrs={"data-siteidno": True}):
        site_id = str(button.get("data-siteidno") or "").strip()
        if not site_id or site_id in seen:
            continue
        seen.add(site_id)
        card = button
        for _ in range(10):
            card = card.parent
            classes = " ".join(card.get("class") or [])
            if "card-col" in classes and "card-col-img" not in classes:
                break
        card_text = card.get_text(" | ", strip=True)
        fee_match = _FEE_RE.search(card_text)
        site_name = _card_site_name(card)
        attributes = _card_attributes(card_text)
        # The preference filters (horse-only, group, RV-only) match against
        # attribute text, and names like "#1-Horse Camp Only*" carry the
        # only signal for horse sites.
        attributes["name"] = site_name
        site_nights.append(
            SiteNight(
                provider=campground.provider,
                campground_external_id=campground.external_id,
                park_name=campground.park_name,
                campground_name=campground.campground_name,
                campsite_id=site_id,
                campsite_name=site_name,
                night_date=night,
                status=AvailabilityStatus.AVAILABLE.value,
                price=float(fee_match.group(1).replace(",", "")) if fee_match else None,
                site_attributes=attributes,
                booking_url=BOOKING_URL,
                raw={"parent_idno": str(button.get("data-parent_idno") or "")},
            )
        )
    return site_nights


class SantaClaraProvider(BaseProvider):
    key = "santa_clara"

    async def _search_night(
        self,
        client: httpx.AsyncClient,
        base_fields: dict[str, str],
        park_id: str,
        night: date,
    ) -> str:
        fields = dict(base_fields)
        fields.update(
            {
                "parent_idno": park_id,
                "camping_arrive_date": night.strftime("%m/%d/%Y"),
                "camping_depart_date": (night + timedelta(days=1)).strftime(
                    "%m/%d/%Y"
                ),
                "site_type_idno": "-1",
            }
        )
        response = await client.post(SEARCH_URL, data=fields)
        response.raise_for_status()
        return response.text

    async def scan(self, campground: Campground, nights: list[date]) -> ScanResult:
        park_id = PARK_IDS.get(campground.external_id)
        if not park_id:
            return ScanResult(
                campground_external_id=campground.external_id,
                provider=self.key,
                ok=False,
                error=f"no portal park id configured for {campground.external_id}",
                coverage_mode=CoverageMode.LOCAL_POLLING.value,
            )
        wanted = sorted({night for night in nights})
        if not wanted:
            return ScanResult(
                campground_external_id=campground.external_id,
                provider=self.key,
                ok=True,
                notes="no nights requested",
                coverage_mode=CoverageMode.LOCAL_POLLING.value,
                snapshot_completeness=SnapshotCompleteness.COMPLETE.value,
            )

        settings = get_settings()
        gap = max(0.5, float(settings.min_provider_gap_seconds))
        site_nights: list[SiteNight] = []
        errors: list[str] = []
        try:
            async with httpx.AsyncClient(
                timeout=settings.request_timeout_seconds,
                follow_redirects=True,
                headers={
                    "User-Agent": settings.user_agent,
                    "Accept": "text/html,application/xhtml+xml,*/*",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            ) as client:
                form_page = await client.get(SEARCH_URL)
                form_page.raise_for_status()
                base_fields = _form_fields(form_page.text)
                for index, night in enumerate(wanted):
                    if index:
                        await asyncio.sleep(gap)
                    try:
                        html = await self._search_night(
                            client, base_fields, park_id, night
                        )
                        site_nights.extend(
                            parse_search_results(
                                html,
                                campground=campground,
                                night=night,
                            )
                        )
                    except SantaClaraSearchError as exc:
                        errors.append(f"{night.isoformat()}: {exc}")
                    except httpx.HTTPError as exc:
                        errors.append(f"{night.isoformat()}: {exc}")
        except httpx.HTTPError as exc:
            return ScanResult(
                campground_external_id=campground.external_id,
                provider=self.key,
                ok=False,
                error=f"camping search unavailable: {exc}",
                coverage_mode=CoverageMode.LOCAL_POLLING.value,
            )
        except SantaClaraSearchError as exc:
            return ScanResult(
                campground_external_id=campground.external_id,
                provider=self.key,
                ok=False,
                error=str(exc),
                coverage_mode=CoverageMode.LOCAL_POLLING.value,
            )

        if errors and len(errors) == len(wanted):
            return ScanResult(
                campground_external_id=campground.external_id,
                provider=self.key,
                ok=False,
                error="; ".join(errors)[:2000],
                coverage_mode=CoverageMode.LOCAL_POLLING.value,
            )

        clean_nights = [
            night
            for night in wanted
            if not any(error.startswith(night.isoformat()) for error in errors)
        ]
        return ScanResult(
            campground_external_id=campground.external_id,
            provider=self.key,
            ok=True,
            site_nights=site_nights,
            error="; ".join(errors)[:2000] if errors else None,
            coverage_mode=CoverageMode.LOCAL_POLLING.value,
            notes=(
                f"public camping search; {len(clean_nights)}/{len(wanted)} "
                "nights verified"
            ),
            snapshot_completeness=(
                SnapshotCompleteness.COMPLETE.value
                if not errors
                else SnapshotCompleteness.PARTIAL.value
            ),
            scoped_nights=clean_nights,
        )
