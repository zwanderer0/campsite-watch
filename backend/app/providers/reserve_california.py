"""ReserveCalifornia inventory from California State Parks public pages.

The source is the public California State Parks availability table; this
module does not call ReserveCalifornia's private Tyler/RDR backend.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from bs4 import BeautifulSoup
from bs4.element import Tag

from backend.app.models.schemas import AvailabilityStatus, Campground, CoverageMode
from backend.app.providers.base import (
    BaseProvider,
    ScanResult,
    SiteNight,
    SnapshotCompleteness,
)
from backend.app.providers.http_client import polite_request

AVAILABILITY_URL = "https://www.parks.ca.gov/AvailabilityInfo"
PUBLIC_PAGE_IDS = {
    "rca:695": 539,  # Portola Redwoods State Park
    "rca:655": 546,  # Henry Cowell Redwoods State Park
    "rca:685": 542,  # New Brighton State Beach
    "rca:652": 531,  # Half Moon Bay State Beach
    "rca:726": 544,  # Sunset State Beach
    "rca:672": 545,  # Manresa State Beach (Uplands)
}

ProgressCb = Optional[Callable[[str], None]]


@dataclass
class _LogicalRow:
    """A table row with row/column spans expanded to stable column indexes."""

    cells: dict[int, Tag]
    direct_cell_ids: set[int]


@dataclass
class _ParsedAvailability:
    site_nights: list[SiteNight] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    tables_with_dates: int = 0
    unit_rows: int = 0
    explicit_no_availability: bool = False

    @property
    def complete(self) -> bool:
        if self.explicit_no_availability:
            return not self.errors
        return (
            self.tables_with_dates > 0
            and self.unit_rows > 0
            and not self.errors
        )


class ReserveCaliforniaProvider(BaseProvider):
    key = "reserve_california"

    async def scan(
        self,
        campground: Campground,
        nights: list[date],
        *,
        progress: ProgressCb = None,
    ) -> ScanResult:
        requested_nights = sorted(set(nights))
        page_id = PUBLIC_PAGE_IDS.get(campground.external_id)

        if page_id is None:
            return ScanResult(
                campground_external_id=campground.external_id,
                provider=self.key,
                ok=True,
                site_nights=[],
                coverage_mode=CoverageMode.HYBRID.value,
                notes=(
                    "Skipped: this park is not supported by the narrow California "
                    "State Parks public-availability adapter; no network request made."
                ),
                snapshot_completeness=SnapshotCompleteness.PROBE.value,
                scoped_nights=[],
            )

        if not requested_nights:
            return ScanResult(
                campground_external_id=campground.external_id,
                provider=self.key,
                ok=True,
                site_nights=[],
                coverage_mode=CoverageMode.HYBRID.value,
                notes=(
                    "California State Parks public availability page; empty requested "
                    "night scope, so no network request was needed."
                ),
                snapshot_completeness=SnapshotCompleteness.COMPLETE.value,
                scoped_nights=[],
            )

        chunks = self._night_chunks(requested_nights)
        site_nights: list[SiteNight] = []
        errors: list[str] = []
        all_complete = True
        parsed_unit_rows = 0

        # length=1 asks the public matrix for single-night inventory.  Each
        # response covers an eight-day window, which prevents a two-night
        # aggregate from hiding an independently bookable Friday or Saturday.
        for chunk_number, chunk in enumerate(chunks, start=1):
            arrival = chunk[0]
            query = urlencode(
                {
                    "page_id": page_id,
                    "arrival_date": arrival.isoformat(),
                    "length": 1,
                }
            )
            source_url = f"{AVAILABILITY_URL}?{query}"

            if progress:
                try:
                    progress(
                        f"{campground.campground_name}: official public "
                        f"availability window {chunk_number}/{len(chunks)} "
                        f"from {arrival.isoformat()}"
                    )
                except Exception:  # noqa: BLE001
                    pass

            # One dropped connection must not fail the whole park: the state
            # parks host resets connections under burst load (many dates x
            # many parks per cycle), and those errors carry an empty message,
            # so the exception type is logged too.
            # 5xx responses are retried alongside dropped connections: the
            # state parks host returns sporadic 500s for individual date
            # requests during a burst, and a GET is safe to repeat.
            response = None
            request_error: Exception | None = None
            for attempt in range(3):
                if attempt:
                    await asyncio.sleep(1.5 * attempt)
                try:
                    response = await polite_request(
                        "GET",
                        source_url,
                        provider_key=self.key,
                        headers={
                            "Accept": "text/html,application/xhtml+xml",
                            "Referer": "https://www.parks.ca.gov/",
                        },
                    )
                    request_error = None
                    if response.status_code < 500:
                        break
                except Exception as exc:  # noqa: BLE001
                    request_error = exc
                    response = None
            if request_error is not None or response is None:
                all_complete = False
                detail = str(request_error) or type(request_error).__name__
                errors.append(
                    f"{arrival.isoformat()}: availability request failed "
                    f"after 3 attempts: {detail}"
                )
                continue

            if response.status_code != 200:
                all_complete = False
                errors.append(
                    f"{arrival.isoformat()}: California State Parks returned "
                    f"HTTP {response.status_code}"
                )
                continue

            parsed = self._parse_availability_html(
                campground,
                response.text,
                set(chunk),
                source_url=source_url,
                page_id=page_id,
            )
            parsed_unit_rows += parsed.unit_rows
            site_nights.extend(parsed.site_nights)
            if not parsed.complete:
                all_complete = False
                errors.extend(
                    f"{arrival.isoformat()}: {error}" for error in parsed.errors
                )

        errors = list(dict.fromkeys(errors))

        # A partial matrix is useful diagnostic evidence but is not safe
        # inventory. Do not let any successfully parsed subset become an
        # opening when another chunk, row, date, status, or booking link was
        # incomplete.
        safe_site_nights = site_nights if all_complete else []

        return ScanResult(
            campground_external_id=campground.external_id,
            provider=self.key,
            ok=all_complete,
            site_nights=safe_site_nights,
            error="; ".join(errors) if errors else None,
            coverage_mode=CoverageMode.HYBRID.value,
            notes=(
                "California State Parks public availability table "
                f"(page_id={page_id}); exact official booking links retained; "
                f"single-night_windows={len(chunks)}; "
                f"unit_rows={parsed_unit_rows}."
            ),
            scanned_at=datetime.utcnow(),
            snapshot_completeness=(
                SnapshotCompleteness.COMPLETE.value
                if all_complete
                else SnapshotCompleteness.PARTIAL.value
            ),
            scoped_nights=requested_nights if all_complete else [],
        )

    @staticmethod
    def _night_chunks(nights: list[date]) -> list[list[date]]:
        """Group requested nights into public-page windows of at most eight days."""
        remaining = list(nights)
        chunks: list[list[date]] = []
        while remaining:
            start = remaining[0]
            chunk = [night for night in remaining if (night - start).days <= 7]
            chunks.append(chunk)
            selected = set(chunk)
            remaining = [night for night in remaining if night not in selected]
        return chunks

    def _parse_availability_html(
        self,
        campground: Campground,
        html: str,
        night_set: set[date],
        *,
        source_url: str,
        page_id: int,
    ) -> _ParsedAvailability:
        parsed = _ParsedAvailability()
        if not html.strip():
            parsed.errors.append("availability page was empty")
            return parsed

        soup = BeautifulSoup(html, "lxml")
        requested = sorted(night_set)
        observations: dict[tuple[str, date], SiteNight] = {}
        tables = soup.find_all("table")

        if not tables and self._says_no_availability(soup):
            parsed.explicit_no_availability = True
            return parsed

        for table_number, table in enumerate(tables, start=1):
            logical_rows = self._logical_rows(table)
            if not logical_rows:
                continue

            date_columns = self._date_columns(logical_rows, night_set)
            if not night_set.issubset(date_columns):
                # Some responsive tables put the date on each status cell.
                inline_dates = {
                    found
                    for row in logical_rows
                    for cell_id in row.direct_cell_ids
                    for cell in row.cells.values()
                    if id(cell) == cell_id
                    for found in [self._date_from_tag(cell, requested)]
                    if found in night_set
                }
                if not night_set.issubset(inline_dates):
                    continue

            parsed.tables_with_dates += 1
            table_campground = self._table_campground_name(table)
            section_booking = self._section_booking_href(table)

            for row_number, row in enumerate(logical_rows, start=1):
                date_cells: dict[date, Tag] = {}
                for requested_night in requested:
                    cell = self._inline_date_cell(
                        row, requested_night, requested
                    )
                    if cell is None:
                        column = date_columns.get(requested_night)
                        cell = row.cells.get(column) if column is not None else None
                    if cell is not None and cell.name == "td":
                        date_cells[requested_night] = cell

                # Header, caption and spacer rows are not inventory rows.
                if not date_cells:
                    continue
                recognized = {
                    night: self._status_from_cell(cell)
                    for night, cell in date_cells.items()
                }
                if not any(status is not None for status in recognized.values()):
                    # A row occupying the date columns is inventory-shaped. Refuse
                    # completeness instead of interpreting unknown CSS as unavailable.
                    parsed.errors.append(
                        f"table {table_number} row {row_number}: "
                        "unrecognized availability cells"
                    )
                    continue

                campground_name, unit_name, unit_element = self._row_names(
                    row,
                    set(date_cells.values()),
                    table_campground=table_campground,
                )
                if not campground_name or not unit_name:
                    parsed.errors.append(
                        f"table {table_number} row {row_number}: "
                        "could not parse exact campground and unit"
                    )
                    continue

                parsed.unit_rows += 1
                row_booking = self._official_booking_href(
                    self._links_in_row(
                        row,
                        excluded_cell_ids={id(cell) for cell in date_cells.values()},
                    )
                ) or section_booking
                campsite_id, facility_id, unit_id = self._unit_identity(
                    row,
                    unit_element,
                    row_booking,
                    campground_name,
                    unit_name,
                )
                unit_type = self._unit_type(row, set(date_cells.values()))
                access_blob = f"{campground_name} {unit_name} {unit_type}".lower()
                access = (
                    "walk-in"
                    if any(word in access_blob for word in ("walk", "hike", "bike"))
                    else "drive-in"
                )

                missing = [night for night in requested if night not in date_cells]
                unknown = [
                    night
                    for night, status in recognized.items()
                    if status is None
                ]
                if missing:
                    parsed.errors.append(
                        f"{campground_name} / {unit_name}: missing cells for "
                        + ", ".join(day.isoformat() for day in missing)
                    )
                if unknown:
                    parsed.errors.append(
                        f"{campground_name} / {unit_name}: unknown status for "
                        + ", ".join(day.isoformat() for day in unknown)
                    )

                for night, cell in date_cells.items():
                    status = recognized.get(night)
                    if status is None:
                        continue
                    cell_booking = self._official_booking_href(
                        list(cell.find_all("a", href=True))
                    )
                    if (
                        status == AvailabilityStatus.AVAILABLE.value
                        and not cell_booking
                    ):
                        parsed.errors.append(
                            f"{campground_name} / {unit_name}: available cell "
                            f"for {night.isoformat()} lacks an exact official "
                            "booking href"
                        )
                        continue
                    booking_url = (
                        cell_booking
                        or row_booking
                        or self._official_url(campground.booking_url)
                    )
                    if not booking_url:
                        parsed.errors.append(
                            f"{campground_name} / {unit_name}: "
                            "official ReserveCalifornia booking href missing"
                        )
                        continue

                    attrs: dict[str, Any] = {
                        "source": "california_state_parks_public",
                        "source_page_id": page_id,
                        "source_url": source_url,
                        "campground_name": campground_name,
                        "unit_name": unit_name,
                        "unit_type": unit_type,
                        "access": access,
                        "has_fire_ring": None,
                        "availability_title": self._availability_title(cell),
                        "availability_classes": list(cell.get("class") or []),
                        "official_booking_href": booking_url,
                    }
                    if facility_id:
                        attrs["facility_id"] = facility_id
                    if unit_id:
                        attrs["unit_id"] = unit_id

                    site_night = SiteNight(
                        provider=self.key,
                        campground_external_id=campground.external_id,
                        park_name=campground.park_name,
                        campground_name=campground_name,
                        campsite_id=campsite_id,
                        campsite_name=unit_name,
                        night_date=night,
                        status=status,
                        site_attributes=attrs,
                        booking_url=booking_url,
                        raw={
                            "source_page_id": page_id,
                            "cell_title": self._availability_title(cell),
                            "cell_classes": list(cell.get("class") or []),
                        },
                    )
                    key = (campsite_id, night)
                    existing = observations.get(key)
                    if existing and (
                        existing.status != site_night.status
                        or existing.booking_url != site_night.booking_url
                    ):
                        parsed.errors.append(
                            f"conflicting duplicate row for {campsite_id} "
                            f"on {night.isoformat()}"
                        )
                        continue
                    observations[key] = site_night

        if parsed.tables_with_dates == 0:
            parsed.errors.append(
                "no availability table covered every requested date"
            )
        elif parsed.unit_rows == 0:
            parsed.errors.append("no exact campground/unit rows were parsed")

        parsed.site_nights = sorted(
            observations.values(),
            key=lambda item: (
                item.campground_name.lower(),
                item.campsite_name.lower(),
                item.night_date,
            ),
        )
        return parsed

    @staticmethod
    def _says_no_availability(soup: BeautifulSoup) -> bool:
        text = " ".join(soup.stripped_strings)
        return bool(
            re.search(r"\bavailability\s*:\s*no\b", text, flags=re.IGNORECASE)
        )

    @staticmethod
    def _logical_rows(table: Tag) -> list[_LogicalRow]:
        rows: list[_LogicalRow] = []
        active: dict[int, tuple[Tag, int]] = {}

        for tr in table.find_all("tr"):
            logical = {column: value[0] for column, value in active.items()}
            direct_ids: set[int] = set()
            new_spans: dict[int, tuple[Tag, int]] = {}
            column = 0

            for cell in tr.find_all(["th", "td"], recursive=False):
                while column in logical:
                    column += 1
                try:
                    colspan = max(1, int(cell.get("colspan", 1)))
                except (TypeError, ValueError):
                    colspan = 1
                try:
                    rowspan = max(1, int(cell.get("rowspan", 1)))
                except (TypeError, ValueError):
                    rowspan = 1

                placed = 0
                while placed < colspan:
                    while column in logical:
                        column += 1
                    logical[column] = cell
                    direct_ids.add(id(cell))
                    if rowspan > 1:
                        new_spans[column] = (cell, rowspan - 1)
                    placed += 1
                    column += 1

            if logical:
                rows.append(
                    _LogicalRow(cells=logical, direct_cell_ids=direct_ids)
                )

            next_active: dict[int, tuple[Tag, int]] = {}
            for active_column, (cell, remaining) in active.items():
                if remaining > 1:
                    next_active[active_column] = (cell, remaining - 1)
            next_active.update(new_spans)
            active = next_active

        return rows

    def _date_columns(
        self,
        rows: list[_LogicalRow],
        night_set: set[date],
    ) -> dict[date, int]:
        requested = sorted(night_set)
        best: dict[date, int] = {}
        for row in rows:
            candidate: dict[date, int] = {}
            for column, cell in row.cells.items():
                found = self._date_from_tag(cell, requested)
                if found in night_set:
                    candidate[found] = column
            if len(candidate) > len(best):
                best = candidate
        return best

    def _inline_date_cell(
        self,
        row: _LogicalRow,
        requested_night: date,
        requested: list[date],
    ) -> Optional[Tag]:
        seen: set[int] = set()
        for cell in row.cells.values():
            if id(cell) in seen or id(cell) not in row.direct_cell_ids:
                continue
            seen.add(id(cell))
            if (
                cell.name == "td"
                and self._date_from_tag(cell, requested) == requested_night
            ):
                return cell
        return None

    @staticmethod
    def _date_from_tag(tag: Tag, requested: list[date]) -> Optional[date]:
        candidates: list[str] = []
        for attribute in (
            "data-date",
            "data-day",
            "data-arrival-date",
            "datetime",
            "title",
            "aria-label",
        ):
            value = tag.get(attribute)
            if value:
                candidates.append(str(value))
        for descendant in tag.find_all(True):
            for attribute in (
                "data-date",
                "data-day",
                "datetime",
                "title",
                "aria-label",
            ):
                value = descendant.get(attribute)
                if value:
                    candidates.append(str(value))
        candidates.append(" ".join(tag.stripped_strings))

        for candidate in candidates:
            iso = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", candidate)
            if iso:
                try:
                    return date(
                        int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
                    )
                except ValueError:
                    pass

            us_date = re.search(
                r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", candidate
            )
            if us_date:
                try:
                    return date(
                        int(us_date.group(3)),
                        int(us_date.group(1)),
                        int(us_date.group(2)),
                    )
                except ValueError:
                    pass

            month_day = re.search(r"\b(\d{1,2})/(\d{1,2})\b", candidate)
            if month_day:
                matches = [
                    day
                    for day in requested
                    if day.month == int(month_day.group(1))
                    and day.day == int(month_day.group(2))
                ]
                if len(matches) == 1:
                    return matches[0]

            month_name = re.search(
                r"\b("
                r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|"
                r"May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|"
                r"Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
                r")\s+(\d{1,2}),?\s+(20\d{2})\b",
                candidate,
                flags=re.IGNORECASE,
            )
            if month_name:
                try:
                    parsed = datetime.strptime(
                        " ".join(month_name.groups()), "%B %d %Y"
                    ).date()
                except ValueError:
                    try:
                        parsed = datetime.strptime(
                            " ".join(month_name.groups()), "%b %d %Y"
                        ).date()
                    except ValueError:
                        continue
                return parsed
        return None

    @staticmethod
    def _status_from_cell(cell: Tag) -> Optional[str]:
        signals: list[str] = []
        class_tokens = [str(value).lower() for value in (cell.get("class") or [])]
        for attribute in (
            "title",
            "aria-label",
            "data-status",
            "data-availability",
        ):
            value = cell.get(attribute)
            if value:
                signals.append(str(value))
        signals.extend(class_tokens)
        signals.extend(cell.stripped_strings)
        for descendant in cell.find_all(True):
            for attribute in ("title", "alt", "aria-label"):
                value = descendant.get(attribute)
                if value:
                    signals.append(str(value))

        normalized = " ".join(
            re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
            for value in signals
        )
        compact = normalized.replace(" ", "")
        negative = (
            "not available",
            "unavailable",
            "notavailable",
            "reserved",
            "booked",
            "closed",
            "occupied",
            "blocked",
            "sold out",
            "soldout",
        )
        if any(token in normalized or token in compact for token in negative):
            return AvailabilityStatus.UNAVAILABLE.value

        positive_words = {"available", "open", "free"}
        if positive_words & set(normalized.split()):
            return AvailabilityStatus.AVAILABLE.value
        if any(
            token in {"available", "avail", "open", "status-a", "status_a"}
            for token in class_tokens
        ):
            return AvailabilityStatus.AVAILABLE.value
        if ReserveCaliforniaProvider._official_booking_href(
            list(cell.find_all("a", href=True))
        ):
            return AvailabilityStatus.AVAILABLE.value
        return None

    def _row_names(
        self,
        row: _LogicalRow,
        date_cells: set[Tag],
        *,
        table_campground: Optional[str],
    ) -> tuple[Optional[str], Optional[str], Optional[Tag]]:
        date_ids = {id(cell) for cell in date_cells}
        label_cells: list[Tag] = []
        seen: set[int] = set()
        for column in sorted(row.cells):
            cell = row.cells[column]
            if id(cell) in seen or id(cell) in date_ids:
                continue
            seen.add(id(cell))
            text = self._clean_text(cell)
            if text:
                label_cells.append(cell)

        campground_cell = self._semantic_cell(
            label_cells, ("campground", "facility", "loop", "area")
        )
        unit_cell = self._semantic_cell(
            label_cells, ("campsite", "unit", "site")
        )
        campground_name = (
            self._clean_text(campground_cell)
            if campground_cell is not None
            else table_campground
        )
        unit_name = (
            self._clean_text(unit_cell) if unit_cell is not None else None
        )

        useful = [
            cell
            for cell in label_cells
            if self._clean_text(cell).lower()
            not in {"book", "reserve", "details", "availability"}
        ]
        if campground_name is None and len(useful) >= 2:
            campground_cell = useful[0]
            campground_name = self._clean_text(campground_cell)
        if unit_name is None:
            candidates = [
                cell for cell in useful if cell is not campground_cell
            ]
            if candidates:
                unit_cell = candidates[0]
                unit_name = self._clean_text(unit_cell)

        return campground_name, unit_name, unit_cell

    @staticmethod
    def _semantic_cell(cells: list[Tag], terms: tuple[str, ...]) -> Optional[Tag]:
        for cell in cells:
            signal = " ".join(
                [
                    " ".join(str(value) for value in (cell.get("class") or [])),
                    str(cell.get("id") or ""),
                    str(cell.get("data-label") or ""),
                    str(cell.get("headers") or ""),
                ]
            ).lower()
            if any(re.search(rf"\b{re.escape(term)}\b", signal) for term in terms):
                return cell
        return None

    @staticmethod
    def _clean_text(tag: Optional[Tag]) -> str:
        if tag is None:
            return ""
        return " ".join(tag.stripped_strings).strip()

    def _table_campground_name(self, table: Tag) -> Optional[str]:
        for attribute in ("data-campground-name", "data-facility-name"):
            value = table.get(attribute)
            if value:
                return str(value).strip()
        caption = table.find("caption")
        if caption is not None and self._clean_text(caption):
            return self._clean_text(caption)
        heading = table.find_previous(["h2", "h3", "h4"])
        if heading is not None:
            text = self._clean_text(heading)
            if text and text.lower() not in {
                "availability",
                "campsite availability",
                "camping availability",
            }:
                return text
        section_link = self._preceding_official_section_link(table)
        if section_link is not None:
            text = self._clean_text(section_link)
            if text and not self._looks_like_booking_cta(text):
                return text
        return None

    @staticmethod
    def _looks_like_booking_cta(text: str) -> bool:
        normalized = " ".join(text.lower().split())
        return (
            normalized in {"book", "book now", "reserve", "reserve now"}
            or normalized.startswith("book your ")
            or "at reservecalifornia" in normalized
        )

    def _section_booking_href(self, table: Tag) -> Optional[str]:
        caption = table.find("caption")
        if caption is not None:
            found = self._official_booking_href(
                list(caption.find_all("a", href=True))
            )
            if found:
                return found
        heading = table.find_previous(["h2", "h3", "h4", "h5"])
        if heading is not None:
            found = self._official_booking_href(
                list(heading.find_all("a", href=True))
            )
            if found:
                return found
        section_link = self._preceding_official_section_link(table)
        if section_link is not None:
            return self._official_booking_href([section_link])
        return None

    @staticmethod
    def _preceding_official_section_link(table: Tag) -> Optional[Tag]:
        """Find the nearest non-table ReserveCalifornia link before a matrix."""
        for link in table.find_all_previous("a", href=True, limit=40):
            if link.find_parent("table") is not None:
                continue
            if ReserveCaliforniaProvider._official_booking_href([link]):
                return link
        return None

    @staticmethod
    def _links_in_row(
        row: _LogicalRow,
        *,
        excluded_cell_ids: Optional[set[int]] = None,
    ) -> list[Tag]:
        links: list[Tag] = []
        excluded = excluded_cell_ids or set()
        seen_cells: set[int] = set()
        seen_links: set[int] = set()
        for cell in row.cells.values():
            if id(cell) in seen_cells or id(cell) in excluded:
                continue
            seen_cells.add(id(cell))
            for link in cell.find_all("a", href=True):
                if id(link) not in seen_links:
                    links.append(link)
                    seen_links.add(id(link))
        return links

    @staticmethod
    def _official_booking_href(links: list[Tag]) -> Optional[str]:
        for link in links:
            raw_href = str(link.get("href") or "").strip()
            if not raw_href:
                continue
            if raw_href.startswith("/Web/"):
                candidate = f"https://www.reservecalifornia.com{raw_href}"
            else:
                candidate = urljoin(AVAILABILITY_URL, raw_href)
            hostname = (urlparse(candidate).hostname or "").lower()
            if hostname == "reservecalifornia.com" or hostname.endswith(
                ".reservecalifornia.com"
            ):
                return candidate
        return None

    @staticmethod
    def _official_url(raw_url: str) -> Optional[str]:
        candidate = str(raw_url or "").strip()
        if not candidate:
            return None
        hostname = (urlparse(candidate).hostname or "").lower()
        if hostname == "reservecalifornia.com" or hostname.endswith(
            ".reservecalifornia.com"
        ):
            return candidate
        return None

    @staticmethod
    def _availability_title(cell: Tag) -> str:
        value = cell.get("title")
        if value:
            return str(value)
        for descendant in cell.find_all(True):
            for attribute in ("title", "aria-label", "alt"):
                value = descendant.get(attribute)
                if value:
                    return str(value)
        return ""

    @staticmethod
    def _unit_identity(
        row: _LogicalRow,
        unit_element: Optional[Tag],
        booking_url: Optional[str],
        campground_name: str,
        unit_name: str,
    ) -> tuple[str, Optional[str], Optional[str]]:
        unit_id: Optional[str] = None
        facility_id: Optional[str] = None
        candidates: list[Tag] = []
        if unit_element is not None:
            candidates.append(unit_element)
        candidates.extend(
            cell
            for cell_id in row.direct_cell_ids
            for cell in row.cells.values()
            if id(cell) == cell_id
        )
        for candidate in candidates:
            for attribute in (
                "data-unit-id",
                "data-site-id",
                "data-campsite-id",
                "data-unitid",
            ):
                value = candidate.get(attribute)
                if value:
                    unit_id = str(value).strip()
                    break
            for attribute in ("data-facility-id", "data-facilityid"):
                value = candidate.get(attribute)
                if value:
                    facility_id = str(value).strip()
                    break
            if unit_id:
                break

        if booking_url:
            parsed_url = urlparse(booking_url)
            query = parse_qs(parsed_url.query)
            fragment_query = (
                parse_qs(parsed_url.fragment.split("?", 1)[1])
                if "?" in parsed_url.fragment
                else {}
            )
            for source in (query, fragment_query):
                if not facility_id:
                    values = source.get("facilityId") or source.get("facility_id")
                    if values:
                        facility_id = str(values[0])
                if not unit_id:
                    values = (
                        source.get("unitId")
                        or source.get("unit_id")
                        or source.get("siteId")
                    )
                    if values:
                        unit_id = str(values[0])
            if not facility_id:
                route = f"{parsed_url.path}/{parsed_url.fragment.split('?', 1)[0]}"
                route_match = re.search(
                    r"(?:!?#?)?(?:park/\d+|facility)/(\d+)\b",
                    route,
                    flags=re.IGNORECASE,
                )
                if route_match:
                    facility_id = route_match.group(1)

        if unit_id and ":" in unit_id:
            return unit_id, facility_id, unit_id.split(":", 1)[-1]
        if facility_id and unit_id:
            return f"{facility_id}:{unit_id}", facility_id, unit_id
        if unit_id:
            return unit_id, facility_id, unit_id
        # Exact visible values make a deterministic identity without inventing
        # a provider ID that the public page did not expose.
        return f"{campground_name}::{unit_name}", facility_id, None

    def _unit_type(self, row: _LogicalRow, date_cells: set[Tag]) -> str:
        date_ids = {id(cell) for cell in date_cells}
        seen: set[int] = set()
        for cell in row.cells.values():
            if id(cell) in seen or id(cell) in date_ids:
                continue
            seen.add(id(cell))
            signal = " ".join(
                [
                    " ".join(str(value) for value in (cell.get("class") or [])),
                    str(cell.get("data-label") or ""),
                ]
            ).lower()
            if any(term in signal for term in ("type", "equipment")):
                return self._clean_text(cell)
        return ""

    @staticmethod
    def _explicit_release_signal(slice_val: Any) -> Optional[str]:
        """Recognize only an explicit locked-cancellation provider signal.

        This compatibility helper is retained for persisted/raw historical
        records. Generic reserved/unavailable states do not prove a release.
        """
        if not isinstance(slice_val, dict):
            return None
        candidate_values: list[str] = []
        for key in (
            "ReservationStatus",
            "Status",
            "AvailabilityStatus",
            "BookingStatus",
            "ReleaseStatus",
            "Message",
            "Reason",
        ):
            value = slice_val.get(key)
            if isinstance(value, str):
                candidate_values.append(value)
        normalized = {
            " ".join(
                value.lower().replace("_", " ").replace("-", " ").split()
            )
            for value in candidate_values
        }
        explicit = {
            "locked cancellation",
            "cancellation locked",
            "cancelled locked",
            "canceled locked",
            "cancellation hold",
            "cancelled pending release",
            "canceled pending release",
            "locked pending release",
        }
        if normalized & explicit:
            return "locked_cancellation"
        return None
