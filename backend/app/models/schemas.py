"""Pydantic / SQLModel domain models."""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any, Optional
from uuid import uuid4

from sqlalchemy import Column, JSON, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class ProviderKey(str, Enum):
    SANTA_CLARA = "santa_clara"
    RESERVE_CALIFORNIA = "reserve_california"
    RESERVE_AMERICA = "reserve_america"
    RECREATION_GOV = "recreation_gov"
    SAN_MATEO = "san_mateo"


class CoverageMode(str, Enum):
    """How this park is monitored — shown truthfully in the UI."""

    LOCAL_POLLING = "local_polling"  # our inventory requests
    OFFICIAL_ALERTS = "official_alerts"  # provider Notify Me
    HYBRID = "hybrid"  # both, clearly labeled
    MANUAL_CAPTCHA = "manual_check_required"  # CAPTCHA blocks inventory
    DISABLED = "disabled"


class AvailabilityStatus(str, Enum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"
    MANUAL = "manual_check_required"


class EventType(str, Enum):
    NEW_OPENING = "new_opening"
    UNAVAILABLE_TO_AVAILABLE = "unavailable_to_available"
    MULTI_NIGHT_FORMED = "multi_night_formed"
    DISMISSED_RETURNED = "dismissed_returned"
    BETTER_RANKED = "better_ranked"


class Preferences(SQLModel, table=True):
    id: Optional[int] = Field(default=1, primary_key=True)
    adults: int = 2
    vehicles: int = 1
    equipment: str = "tent"
    site_type: str = "standard_family"
    max_drive_minutes: int = 90
    prefer_saturday_night: bool = True
    prefer_fri_sun: bool = True
    prefer_drive_in: bool = True
    walk_in_allowed: bool = True
    prefer_fire_ring: bool = True
    exclude_group: bool = False  # group sites allowed
    exclude_horse: bool = True
    exclude_bike_only: bool = True
    exclude_rv_only: bool = True
    exclude_accessible_only: bool = True
    exclude_cabin: bool = True
    exclude_yurt: bool = True
    # Weekend stay lengths to watch (UI toggles)
    monitor_1_night: bool = True   # Fri-only, Sat-only, Sat–Sun
    monitor_2_night: bool = True   # Fri–Sun preferred
    monitor_3_night: bool = True   # Fri–Mon holiday / long weekend
    # Keep scanning all weekend inventory so anytime cancellations are caught
    monitor_anytime_booking: bool = True
    alert_on_new_opening: bool = True
    alert_on_connection_break: bool = True
    prefer_redwoods: bool = True
    prefer_shaded: bool = True
    origin_zip: str = "94041"
    origin_label: str = "Mountain View, CA"
    owner_email: str = "owner@example.com"
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ConnectionState(str, Enum):
    UP = "up"
    DOWN = "down"
    DEGRADED = "degraded"
    MANUAL = "manual"  # CAPTCHA / official-alerts-only — not a hard outage
    UNKNOWN = "unknown"


class Campground(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    provider: str = Field(index=True)
    external_id: str = Field(index=True)
    park_name: str
    campground_name: str
    enabled: bool = True
    coverage_mode: str = CoverageMode.LOCAL_POLLING.value
    coverage_notes: str = ""
    booking_url: str = ""
    drive_minutes_from_94041: Optional[int] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    attributes: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    official_alert_supported: bool = False
    official_alert_configured: bool = False
    # ``configured`` is evidence-backed: only a successful provider-account
    # check may set it.  These fields let the dashboard distinguish verified,
    # missing, and never-checked without relying on owner self-attestation.
    official_alert_verified_at: Optional[datetime] = None
    official_alert_last_checked_at: Optional[datetime] = None
    official_alert_match_count: int = 0
    last_scan_at: Optional[datetime] = None
    last_scan_status: str = "never"
    last_error: Optional[str] = Field(default=None, sa_column=Column(Text))
    # Connection health (24/7)
    connection_state: str = ConnectionState.UNKNOWN.value
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    last_success_at: Optional[datetime] = None
    last_failure_at: Optional[datetime] = None
    last_recovery_at: Optional[datetime] = None
    next_retry_at: Optional[datetime] = None


class ConnectionEvent(SQLModel, table=True):
    """Provider/campground connection transitions for 24/7 ops."""

    id: Optional[int] = Field(default=None, primary_key=True)
    provider: str = Field(index=True)
    campground_name: str = ""
    campground_external_id: str = ""
    from_state: str = ""
    to_state: str = Field(index=True)
    reason: str = Field(default="", sa_column=Column(Text))
    alerted: bool = False
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)



class Observation(SQLModel, table=True):
    """Normalized per-campsite-night inventory snapshot."""

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "campground_external_id",
            "campsite_id",
            "night_date",
            "observed_at_bucket",
            name="uq_obs_bucket",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    provider: str = Field(index=True)
    campground_external_id: str = Field(index=True)
    park_name: str
    campground_name: str
    campsite_id: str = Field(index=True)
    campsite_name: str = ""
    night_date: date = Field(index=True)
    status: str = Field(index=True)
    price: Optional[float] = None
    site_attributes: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    booking_url: str = ""
    observed_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    # Coarse bucket for uniqueness within a scan cycle (ISO minute)
    observed_at_bucket: str = Field(default="", index=True)
    raw: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))


class Opening(SQLModel, table=True):
    """Usable stay window (possibly multi-night after merge).

    Only live AVAILABLE inventory becomes openings — never probes/unknowns.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    fingerprint: str = Field(index=True, unique=True)
    provider: str
    campground_external_id: str
    park_name: str
    campground_name: str
    campsite_id: str
    campsite_name: str = ""
    start_date: date
    end_date: date  # exclusive checkout
    nights: int
    price_total: Optional[float] = None
    site_attributes: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    booking_url: str = ""
    rank_score: float = 0.0
    rank_reason: str = ""
    event_type: str = EventType.NEW_OPENING.value
    first_seen_at: datetime = Field(default_factory=datetime.utcnow)
    last_seen_at: datetime = Field(default_factory=datetime.utcnow)
    is_available: bool = True
    dismissed: bool = False
    alerted: bool = False
    alerted_at: Optional[datetime] = None
    # Authenticity: only true when built from live AVAILABLE site-nights
    live_verified: bool = True
    data_source: str = "live_provider_api"


class AvailabilityEpisode(SQLModel, table=True):
    """One continuous period during which an opening was freshly available.

    ``Opening`` remains the stable browse record for a provider/site/date
    fingerprint. Episodes make disappearance and return explicit so a returned
    cancellation can alert again without duplicating the browse record.
    """

    __table_args__ = (
        UniqueConstraint(
            "opening_fingerprint",
            "episode_number",
            name="uq_availability_episode_number",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    opening_fingerprint: str = Field(index=True)
    episode_number: int = Field(default=1, index=True)
    provider: str = Field(index=True)
    campground_external_id: str = Field(index=True)
    campsite_id: str = Field(index=True)
    start_date: date = Field(index=True)
    end_date: date
    state: str = Field(default="open", index=True)  # open | closed
    event_type: str = EventType.NEW_OPENING.value
    opened_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    last_seen_at: datetime = Field(default_factory=datetime.utcnow)
    closed_at: Optional[datetime] = None


class ReleaseCandidate(SQLModel, table=True):
    """Authoritative provider signal for inventory expected to unlock later."""

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "campground_external_id",
            "campsite_id",
            "start_date",
            "end_date",
            name="uq_release_candidate_stay",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    provider: str = Field(index=True)
    campground_external_id: str = Field(index=True)
    park_name: str
    campground_name: str
    campsite_id: str = Field(index=True)
    campsite_name: str = ""
    start_date: date
    end_date: date
    status: str = Field(default="pending", index=True)
    expected_release_at: datetime = Field(index=True)
    detected_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    warned_30m_at: Optional[datetime] = None
    warned_5m_at: Optional[datetime] = None
    released_at: Optional[datetime] = None
    booking_url: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))


class HumanAction(SQLModel, table=True):
    """A stable human handoff whose completion still requires verification."""

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    provider: str = Field(index=True)
    campground_external_id: str = Field(index=True)
    campground_name: str = ""
    action_type: str = Field(default="human_verification", index=True)
    status: str = Field(default="pending", index=True)
    title: str = "Human verification required"
    detail: str = Field(default="", sa_column=Column(Text))
    action_url: str = ""
    started_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    completed_at: Optional[datetime] = None
    verified_at: Optional[datetime] = None
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    verification_error: Optional[str] = Field(default=None, sa_column=Column(Text))


class NotificationOutbox(SQLModel, table=True):
    """Retryable notification intent; delivery workers own state transitions."""

    id: Optional[int] = Field(default=None, primary_key=True)
    idempotency_key: str = Field(index=True, unique=True)
    channel: str = Field(index=True)
    kind: str = Field(index=True)
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    status: str = Field(default="pending", index=True)  # pending | sent | failed
    attempts: int = 0
    next_attempt_at: Optional[datetime] = Field(default=None, index=True)
    last_error: Optional[str] = Field(default=None, sa_column=Column(Text))
    receipt: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    sent_at: Optional[datetime] = None


class ScheduledCheck(SQLModel, table=True):
    """Durable, narrowly scoped check claimed by the scheduler executor."""

    id: Optional[int] = Field(default=None, primary_key=True)
    idempotency_key: str = Field(index=True, unique=True)
    provider: str = Field(index=True)
    campground_external_id: str = Field(index=True)
    arrival_date: date
    departure_date: date
    search_variants: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    kind: str = Field(index=True)
    cadence_mode: str = Field(index=True)
    priority: int = Field(default=0, index=True)
    due_at: datetime = Field(index=True)
    status: str = Field(default="pending", index=True)
    attempts: int = 0
    lease_owner: Optional[str] = Field(default=None, index=True)
    lease_until: Optional[datetime] = Field(default=None, index=True)
    last_error: Optional[str] = Field(default=None, sa_column=Column(Text))
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    completed_at: Optional[datetime] = None


class SchedulerLease(SQLModel, table=True):
    """Singleton-style lease that prevents two processes running the planner."""

    name: str = Field(primary_key=True)
    owner_id: str = Field(index=True)
    acquired_at: datetime = Field(default_factory=datetime.utcnow)
    expires_at: datetime = Field(index=True)
    heartbeat_at: datetime = Field(default_factory=datetime.utcnow)


class SystemMarker(SQLModel, table=True):
    """Idempotent marker for safe one-time local data reconciliation."""

    key: str = Field(primary_key=True)
    value: str = ""
    created_at: datetime = Field(default_factory=datetime.utcnow)


class Alert(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    opening_fingerprint: str = Field(index=True)
    channel: str  # email | file | macos | smtp
    recipient: str
    subject: str
    body: str = Field(sa_column=Column(Text))
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    success: bool = False
    error: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    receipt: Optional[str] = None  # delivery proof token/path


class ScanRun(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    started_at: datetime = Field(default_factory=datetime.utcnow)
    finished_at: Optional[datetime] = None
    status: str = "running"
    campgrounds_scanned: int = 0
    openings_found: int = 0
    alerts_sent: int = 0
    errors: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    notes: str = ""


# --- API DTOs ---


class PreferencesUpdate(SQLModel):
    adults: Optional[int] = None
    vehicles: Optional[int] = None
    equipment: Optional[str] = None
    site_type: Optional[str] = None
    max_drive_minutes: Optional[int] = None
    prefer_saturday_night: Optional[bool] = None
    prefer_fri_sun: Optional[bool] = None
    prefer_drive_in: Optional[bool] = None
    walk_in_allowed: Optional[bool] = None
    prefer_fire_ring: Optional[bool] = None
    exclude_group: Optional[bool] = None
    exclude_horse: Optional[bool] = None
    exclude_bike_only: Optional[bool] = None
    exclude_rv_only: Optional[bool] = None
    exclude_accessible_only: Optional[bool] = None
    exclude_cabin: Optional[bool] = None
    exclude_yurt: Optional[bool] = None
    monitor_1_night: Optional[bool] = None
    monitor_2_night: Optional[bool] = None
    monitor_3_night: Optional[bool] = None
    monitor_anytime_booking: Optional[bool] = None
    alert_on_new_opening: Optional[bool] = None
    alert_on_connection_break: Optional[bool] = None
    prefer_redwoods: Optional[bool] = None
    prefer_shaded: Optional[bool] = None
    origin_zip: Optional[str] = None
    origin_label: Optional[str] = None
    owner_email: Optional[str] = None


class CampgroundUpdate(SQLModel):
    enabled: Optional[bool] = None
    official_alert_configured: Optional[bool] = None


class OpeningOut(SQLModel):
    model_config = {"extra": "ignore"}  # type: ignore[assignment]

    id: int
    fingerprint: str
    provider: str
    campground_external_id: str = ""
    park_name: str
    campground_name: str
    catalog_campground_name: Optional[str] = None
    facility_name: Optional[str] = None
    campsite_id: str
    campsite_name: str
    start_date: date
    end_date: date
    nights: int
    price_total: Optional[float]
    site_attributes: dict[str, Any]
    booking_url: str
    rank_score: float
    rank_reason: str
    event_type: str
    first_seen_at: datetime
    last_seen_at: datetime
    is_available: bool
    dismissed: bool
    alerted: bool
    alerted_at: Optional[datetime]
    drive_minutes_from_94041: Optional[int] = None
    origin_label: str = "Mountain View, CA"
    has_fire_ring: Optional[bool] = None
    access: Optional[str] = None
    live_verified: bool = True
    stay_label: Optional[str] = None
    day_labels: list[str] = []
    tags: list[str] = []
    booking_note: Optional[str] = None
    link_quality: Optional[str] = None


class OpeningDismissRequest(SQLModel):
    fingerprint: str


class HumanActionStart(SQLModel):
    provider: str
    campground_external_id: str
    campground_name: str = ""
    action_type: str = "human_verification"
    title: str = "Human verification required"
    detail: str = ""
    action_url: str = ""


class HumanActionComplete(SQLModel):
    detail: Optional[str] = None


class AlertOut(SQLModel):
    id: int
    opening_fingerprint: str
    channel: str
    recipient: str
    subject: str
    success: bool
    error: Optional[str]
    created_at: datetime
    receipt: Optional[str]


class ProviderStatusOut(SQLModel):
    id: Optional[int] = None
    external_id: str = ""
    provider: str
    campground_name: str
    park_name: str
    enabled: bool
    coverage_mode: str
    coverage_notes: str
    official_alert_supported: bool
    official_alert_configured: bool
    official_alert_verified_at: Optional[datetime] = None
    official_alert_last_checked_at: Optional[datetime] = None
    official_alert_match_count: int = 0
    last_scan_at: Optional[datetime]
    last_scan_status: str
    last_error: Optional[str]
    drive_minutes_from_94041: Optional[int]
    booking_url: str
    connection_state: str = "unknown"
    consecutive_failures: int = 0
    last_success_at: Optional[datetime] = None
    last_recovery_at: Optional[datetime] = None
    next_retry_at: Optional[datetime] = None
    # Clickable recovery links for the dashboard
    solve_url: Optional[str] = None  # CAPTCHA / human verification page
    recovery_url: Optional[str] = None  # same as booking or login page
    action_needed: Optional[str] = None  # short label for UI
    # Decision-ready monitoring truth. These fields deliberately distinguish
    # inventory checks from page reachability and owner-configured alerts.
    monitoring_state: str = "unknown"
    monitoring_label: str = "Status unavailable"
    monitoring_detail: str = ""
    alert_setup_url: Optional[str] = None
    can_alert_telegram: bool = False


class ConnectionStatusOut(SQLModel):
    provider: str
    campground_name: str
    connection_state: str
    last_scan_status: str
    last_scan_at: Optional[datetime]
    last_success_at: Optional[datetime]
    last_failure_at: Optional[datetime]
    last_recovery_at: Optional[datetime]
    consecutive_failures: int
    consecutive_successes: int
    next_retry_at: Optional[datetime]
    last_error: Optional[str]
    coverage_mode: str


class HealthOut(SQLModel):
    status: str
    app: str
    timezone: str
    origin: str
    owner_email: str
    db_ok: bool
    last_scan_at: Optional[datetime]
    inventory_last_verified_at: Optional[datetime] = None
    openings_available: int
    alerts_total: int
    connections_up: int = 0
    connections_down: int = 0
    connections_degraded: int = 0
    connections_manual: int = 0
    live_data_only: bool = True
    disk_free_gb: Optional[float] = None
    db_size_mb: Optional[float] = None
    storage_ok: bool = True
    authenticity_note: str = (
        "Openings are created only from live AVAILABLE inventory. "
        "UNKNOWN probes, CAPTCHA walls, and official-alert heartbeats never invent sites."
    )
    connections: list[ConnectionStatusOut] = Field(default_factory=list)
