"""Campsite Watch configuration."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Campsite Watch"
    owner_email: str = "owner@example.com"
    origin_zip: str = "94041"
    origin_city: str = "Mountain View, California"
    timezone: str = "America/Los_Angeles"

    # Override with DATABASE_URL in Docker if needed
    database_url: str = Field(
        default=f"sqlite:///{DATA_DIR / 'campsite_watch.db'}",
        validation_alias="DATABASE_URL",
    )
    api_host: str = Field(default="127.0.0.1", validation_alias="API_HOST")
    api_port: int = Field(default=8765, validation_alias="API_PORT")
    # Base address embedded in Telegram action links. Keep loopback for local
    # work; set this to the private Tailscale Serve URL on the NAS.
    dashboard_base_url: str = Field(
        default="http://127.0.0.1:8765",
        validation_alias="DASHBOARD_BASE_URL",
    )
    # Setting a password locks the whole dashboard and API behind an owner
    # login (required before any public exposure, e.g. Tailscale Funnel).
    # Blank keeps the historical open-on-loopback behavior.
    dashboard_password: str = Field(
        default="", validation_alias="DASHBOARD_PASSWORD"
    )
    dashboard_session_days: int = Field(
        default=30, validation_alias="DASHBOARD_SESSION_DAYS"
    )
    # Where the owner can watch/drive the watcher machine's browser (noVNC).
    # Shown as a "live view" link whenever a native browser handoff starts.
    dashboard_novnc_url: str = Field(default="", validation_alias="NOVNC_URL")

    # Monitor cadence (seconds). Prototype-friendly; still polite to providers.
    scan_interval_seconds: int = 180
    routine_scan_interval_seconds: int = Field(
        default=1800,
        validation_alias="ROUTINE_SCAN_INTERVAL_SECONDS",
    )
    request_timeout_seconds: float = 25.0
    min_provider_gap_seconds: float = 1.25
    # Parallelism: different providers run together; facilities within RCA limited
    facility_concurrency: int = 3
    # Hard cap so one park (e.g. Portola multi-facility) cannot freeze the scan forever
    campground_scan_timeout_seconds: float = Field(
        default=90.0,
        validation_alias="CAMPGROUND_SCAN_TIMEOUT_SECONDS",
    )
    # Cap noisy Telegram/macos pushes when many sites open at once (file log still keeps all)
    max_push_alerts_per_scan: int = 8
    max_push_alerts_per_park: int = 3
    # Push only the owner's hand-ranked sites (see core/site_preferences.py).
    # Unranked openings stay visible in Browse without buzzing the phone.
    alert_only_owner_picks: bool = Field(
        default=True, validation_alias="ALERT_ONLY_OWNER_PICKS"
    )
    # When a campground has NO ranked site open, strict mode stays silent;
    # non-strict falls back to the best available site at that park.
    alert_only_owner_picks_strict: bool = Field(
        default=True, validation_alias="ALERT_ONLY_OWNER_PICKS_STRICT"
    )

    # Live availability polling is deliberately opt-in.  A provider account is
    # not, by itself, permission to automate a reservation portal.  Enable
    # only providers for which you have a documented permitted feed or written
    # authorization; leave this false for dashboard/demo/fixture operation.
    enable_network_polling: bool = Field(
        default=False, validation_alias="ENABLE_NETWORK_POLLING"
    )
    permitted_polling_providers: str = Field(
        default="", validation_alias="PERMITTED_POLLING_PROVIDERS"
    )
    # Optional second gate for narrowing a permitted provider to specific
    # campground external IDs. Blank means every campground for an allowlisted
    # provider; otherwise only the comma-separated IDs may make requests.
    permitted_polling_campgrounds: str = Field(
        default="", validation_alias="PERMITTED_POLLING_CAMPGROUNDS"
    )
    # A process killed mid-scan leaves a running row behind.  It is reconciled
    # on the next startup/run so the dashboard never reports a phantom scan.
    scan_stale_after_seconds: int = Field(
        default=900, validation_alias="SCAN_STALE_AFTER_SECONDS"
    )

    # --- Storage maintenance: bounded retention so unattended operation
    # cannot fill the disk. Observations keep the newest row per site/night
    # (needed for transition detection) plus a short transition history;
    # AvailabilityEpisode rows remain the long-term open/close evidence.
    maintenance_enabled: bool = Field(default=True, validation_alias="MAINTENANCE_ENABLED")
    maintenance_interval_seconds: int = Field(
        default=3600, validation_alias="MAINTENANCE_INTERVAL_SECONDS"
    )
    observation_retention_days: int = Field(
        default=7, validation_alias="OBSERVATION_RETENTION_DAYS"
    )
    observation_past_night_grace_days: int = Field(
        default=2, validation_alias="OBSERVATION_PAST_NIGHT_GRACE_DAYS"
    )
    # Raw provider payloads are debugging-only; nothing reads them back.
    observation_raw_retention_hours: int = Field(
        default=24, validation_alias="OBSERVATION_RAW_RETENTION_HOURS"
    )
    scan_history_retention_days: int = Field(
        default=14, validation_alias="SCAN_HISTORY_RETENTION_DAYS"
    )
    outbox_retention_days: int = Field(
        default=14, validation_alias="OUTBOX_RETENTION_DAYS"
    )
    connection_event_retention_days: int = Field(
        default=30, validation_alias="CONNECTION_EVENT_RETENTION_DAYS"
    )
    alert_retention_days: int = Field(
        default=90, validation_alias="ALERT_RETENTION_DAYS"
    )
    log_rotate_max_mb: int = Field(default=32, validation_alias="LOG_ROTATE_MAX_MB")
    log_rotate_keep: int = Field(default=2, validation_alias="LOG_ROTATE_KEEP")
    backup_enabled: bool = Field(default=True, validation_alias="BACKUP_ENABLED")
    backup_keep_days: int = Field(default=7, validation_alias="BACKUP_KEEP_DAYS")
    backup_dir: str = Field(
        default=str(DATA_DIR / "backups"), validation_alias="BACKUP_DIR"
    )
    disk_min_free_gb: float = Field(default=2.0, validation_alias="DISK_MIN_FREE_GB")

    # Search horizon
    weekend_count: int = 12
    horizon_days: int = 70

    # Default preferences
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

    # Alerting — file + optional SMTP. Never auto-books.
    alert_log_path: str = str(DATA_DIR / "alerts.jsonl")
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "campsite-watch@localhost"
    smtp_use_tls: bool = True
    # Optional macOS notification via osascript
    macos_notify: bool = True

    # Provider credentials (optional login for official Notify Me flows)
    reservecalifornia_user: str = Field(default="", validation_alias="RESERVECALIFORNIA_USER")
    reservecalifornia_password: str = Field(default="", validation_alias="RESERVECALIFORNIA_PASSWORD")
    gooutside_user: str = Field(default="", validation_alias="GOUTSIDE_USER")
    gooutside_password: str = Field(default="", validation_alias="GOUTSIDE_PASSWORD")
    reserveamerica_user: str = Field(default="", validation_alias="RESERVEAMERICA_USER")
    reserveamerica_password: str = Field(default="", validation_alias="RESERVEAMERICA_PASSWORD")
    recreation_gov_user: str = Field(default="", validation_alias="RECREATION_GOV_USER")
    recreation_gov_password: str = Field(default="", validation_alias="RECREATION_GOV_PASSWORD")

    # Owner-visible Chrome handoff for Recreation.gov. This is deliberately a
    # normal system Chrome process with a provider-only persistent profile.
    # CDP is bound to loopback and is used only to open/verify the owner's
    # visible browser context after they complete any human challenge.
    native_chrome_executable: str = Field(
        default="",
        validation_alias="NATIVE_CHROME_EXECUTABLE",
    )
    native_chrome_profile_root: str = Field(
        default=str(DATA_DIR / "native_chrome_profiles"),
        validation_alias="NATIVE_CHROME_PROFILE_ROOT",
    )
    native_chrome_cdp_port: int = Field(
        default=9333,
        ge=1,
        le=65535,
        validation_alias="NATIVE_CHROME_CDP_PORT",
    )
    native_chrome_start_timeout_seconds: float = Field(
        default=15.0,
        gt=0,
        le=60,
        validation_alias="NATIVE_CHROME_START_TIMEOUT_SECONDS",
    )

    # --- NAS / unattended process controls ---
    # This only controls process operation.  It never enables CAPTCHA solving
    # or a provider poll by itself.
    full_automation: bool = Field(default=False, validation_alias="FULL_AUTOMATION")

    # Retained only so older .env files load safely.  Automated CAPTCHA solving
    # is disabled; the dashboard sends a human-verification handoff instead.
    captcha_provider: str = Field(default="none", validation_alias="CAPTCHA_PROVIDER")
    captcha_api_key: str = Field(default="", validation_alias="CAPTCHA_API_KEY")
    captcha_timeout_seconds: float = Field(default=180.0, validation_alias="CAPTCHA_TIMEOUT_SECONDS")
    captcha_poll_seconds: float = Field(default=3.0, validation_alias="CAPTCHA_POLL_SECONDS")
    # Browser for CAPTCHA-gated inventory (Playwright) — always headless on NAS
    browser_headless: bool = Field(default=True, validation_alias="BROWSER_HEADLESS")
    # ReserveAmerica serves its account UI and public availability matrix most
    # reliably to a normal visible Chromium session.  Both owner-triggered
    # alert verification and the explicitly enabled public-calendar watcher use
    # this setting.  On a headless NAS, keep false and run Chromium under Xvfb.
    reserveamerica_browser_headless: bool = Field(
        default=False,
        validation_alias="RESERVEAMERICA_BROWSER_HEADLESS",
    )
    # Legacy compatibility only; no automated CAPTCHA path uses this flag.
    captcha_force_solve: bool = Field(default=False, validation_alias="CAPTCHA_FORCE_SOLVE")

    # Telegram bot (openings + connection health + CAPTCHA-needed prompts)
    telegram_enabled: bool = Field(default=True, validation_alias="TELEGRAM_ENABLED")
    telegram_bot_token: str = Field(default="", validation_alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = Field(default="", validation_alias="TELEGRAM_CHAT_ID")
    # Poll for /status /scan /solvesmc commands
    telegram_poll_commands: bool = Field(default=True, validation_alias="TELEGRAM_POLL_COMMANDS")
    # Rate-limit CAPTCHA-needed pings (seconds)
    captcha_notify_cooldown_seconds: int = Field(
        default=3600, validation_alias="CAPTCHA_NOTIFY_COOLDOWN_SECONDS"
    )

    # OpenAI natural-language search + daily digest (optional)
    openai_api_key: str = Field(default="", validation_alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4o-mini", validation_alias="OPENAI_MODEL")
    openai_daily_digest: bool = Field(default=True, validation_alias="OPENAI_DAILY_DIGEST")
    openai_daily_digest_hour: int = Field(default=8, validation_alias="OPENAI_DAILY_DIGEST_HOUR")
    # Cap completion tokens to stay cheap
    openai_max_completion_tokens: int = Field(
        default=700, validation_alias="OPENAI_MAX_COMPLETION_TOKENS"
    )

    user_agent: str = (
        "CampsiteWatch/1.0 (+personal prototype; owner=owner@example.com; "
        "no auto-booking; polite polling)"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
