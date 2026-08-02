"""Provider interface and shared inventory types."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Optional

from backend.app.models.schemas import AvailabilityStatus, Campground, CoverageMode


@dataclass
class SiteNight:
    provider: str
    campground_external_id: str
    park_name: str
    campground_name: str
    campsite_id: str
    campsite_name: str
    night_date: date
    status: str  # AvailabilityStatus value
    price: Optional[float] = None
    site_attributes: dict[str, Any] = field(default_factory=dict)
    booking_url: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class SnapshotCompleteness(str, Enum):
    """Whether absence from a result is safe to interpret as unavailable."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    PROBE = "probe"


@dataclass
class ScanResult:
    campground_external_id: str
    provider: str
    ok: bool
    site_nights: list[SiteNight] = field(default_factory=list)
    error: Optional[str] = None
    coverage_mode: str = CoverageMode.LOCAL_POLLING.value
    notes: str = ""
    scanned_at: datetime = field(default_factory=datetime.utcnow)
    snapshot_completeness: str = SnapshotCompleteness.PARTIAL.value
    scoped_nights: list[date] = field(default_factory=list)

    @property
    def completeness(self) -> str:
        """Compatibility alias for callers written before the contract was named."""
        return self.snapshot_completeness


class BaseProvider(ABC):
    key: str

    @abstractmethod
    async def scan(
        self,
        campground: Campground,
        nights: list[date],
    ) -> ScanResult:
        ...

    def is_excluded_site(self, attrs: dict[str, Any], prefs: dict[str, Any]) -> bool:
        text = " ".join(str(v).lower() for v in attrs.values()) + " " + str(attrs.get("name", "")).lower()
        checks = [
            (prefs.get("exclude_group", False), ("group", "double", "triple")),
            (prefs.get("exclude_horse", True), ("horse", "equestrian")),
            (prefs.get("exclude_bike_only", True), ("bicycle", "bike only", "bike-only")),
            (prefs.get("exclude_rv_only", True), ("rv only", "rv-only", "trailer only")),
            (prefs.get("exclude_accessible_only", True), ("accessible only", "ada only")),
            (prefs.get("exclude_cabin", True), ("cabin",)),
            (prefs.get("exclude_yurt", True), ("yurt",)),
        ]
        for enabled, needles in checks:
            if not enabled:
                continue
            if any(n in text for n in needles):
                # accessible-only is strict; "accessible" alone is ok
                if needles == ("accessible only", "ada only"):
                    if "accessible only" in text or "ada only" in text:
                        return True
                    continue
                return True
        if prefs.get("exclude_accessible_only", True):
            # Bare uppercase "ADA" in site names ("2RV-ADA"); word-boundary
            # so "Canada" never matches.
            import re as _re

            raw_name = str(attrs.get("name", ""))
            if _re.search(r"\bADA\b", raw_name):
                return True
        return False
