# Campsite Watch

A self-hosted campsite cancellation monitor for a NAS, Raspberry Pi, or any
always-on Linux box. It watches public availability for the campgrounds you
care about, alerts you the moment a suitable site frees up, and links straight
to the official booking page.

It never books, never pays, and never solves a CAPTCHA on your behalf.

## Why

Popular campgrounds sell out months ahead, but cancellations appear constantly
and disappear within minutes. Refreshing reservation sites by hand does not
work. This runs continuously on hardware you already own, applies your own
site preferences, and only interrupts you when something worth booking opens.

## Features

**Multi-provider monitoring**
- Recreation.gov (public availability API)
- ReserveCalifornia / California State Parks (public availability pages)
- ReserveAmerica (public availability matrix)
- Santa Clara County / Go Outside and Play (public camping search)
- San Mateo County / Itinio (CAPTCHA-gated, human-assisted)
- Adding a provider means implementing a single `scan()` method

**Truthful monitoring, by design**
- A failed or blocked scan is reported as a failure, never as "no availability"
- Openings are built only from live AVAILABLE inventory; probes, heartbeats,
  and challenge pages can never invent a site
- Complete snapshots only close the dates they actually covered
- Per-park state distinguishes live inventory, page reachability, account
  status, and human-assisted checks

**Ranking that reflects your taste**
- Per-campground pick order and avoid lists in one config module
- Rankings drive alert priority, dashboard sort order, and site badges
- Weekend-shape search: Fri-Sun, Fri-Sat, Sat-Sun, single nights, and
  adjacent nights that combine into a usable stay
- Filters for tent and car camping, group sites, RV-only, ADA, cabins, yurts

**Alerting that stays quiet**
- Telegram notifications carrying the exact booking link
- Opening alerts restricted to your ranked sites (configurable)
- Outage notifications only after a sustained failure, not on every blip
- Per-scan and per-park push caps, plus a daily heartbeat so silence is
  never ambiguous

**Built to run unattended**
- Bounded retention and compaction keep the database flat over months
- Daily consistent SQLite backups with rotation and a tested restore path
- Log rotation, disk-space thresholds, and storage reporting in health
- Scheduler heartbeat plus a watchdog that exits a wedged process so the
  container supervisor restarts it
- Provider failures isolate per park with exponential backoff and recovery
- Interrupted scans and expired job leases reconcile on restart

**Remote operation**
- Password-protected dashboard suitable for private remote exposure
- Mobile-first browse view grouped by campground
- Built-in live view of the server's browser for the rare human step: a real,
  non-automated Chrome runs on the server and you drive it from your phone to
  complete a provider CAPTCHA or sign-in, after which the session is saved

## Architecture

```
FastAPI + APScheduler        providers/   one scan() per provider
        |                    services/    detection, ranking, alerting,
        |                                 retention, health, handoffs
        |                    core/        catalog, site preferences
        v
SQLite: observations -> openings -> availability episodes
        |
        +--> Telegram alerts with official booking links
        +--> React dashboard (browse, health, human actions)
```

Availability is stored as observations, collapsed into openings, and tracked
as episodes, so a site that closes and reopens is a new event rather than a
stale row resurfacing.

## Requirements

- Docker and Docker Compose
- x86_64 or arm64; Raspberry Pi 4/5 class hardware is sufficient
- About 1 GB RAM for the headless providers, 3 GB if you enable the
  browser-based provider and the live view
- Python 3.11+ and Node 18+ only if running outside Docker

## Quick start

```bash
git clone https://github.com/<your-account>/campsite-watch.git
cd campsite-watch
cp .env.example .env
# edit .env: owner email, Telegram token and chat id, providers allowed to poll
docker compose up -d --build
```

Open http://127.0.0.1:8765

Polling is opt-in per provider. Nothing contacts a reservation site until
`ENABLE_NETWORK_POLLING=true` and the provider is listed in
`PERMITTED_POLLING_PROVIDERS`.

### Configuring parks and preferences

- `backend/app/core/catalog.py` - campgrounds to watch, drive times, coverage
- `backend/app/core/site_preferences.py` - per-campground pick order, avoid
  lists, and the note shown in the dashboard

### Exposing it beyond your LAN

This is a single-owner tool with no multi-user model. Set
`DASHBOARD_PASSWORD` before exposing it anywhere beyond loopback; the
container refuses to start if `DASHBOARD_BASE_URL` is a public origin while
the password is empty. A mesh VPN such as Tailscale is the recommended
transport.

## Testing

```bash
PYTHONPATH=. pytest -q                          # backend suite
cd frontend && npm test -- --run && npm run build
python scripts/smoke_test.py                    # safe end-to-end check
```

The smoke test exercises the full API contract against a temporary database
with polling, Telegram, and desktop notifications disabled, so it is safe to
run anywhere.

## Operating notes

- `scripts/db_maintenance.py status|prune|backup|restore` for storage work
- `/api/health` reports per-park state, disk space, and database size
- Retention defaults hold the database in the low hundreds of MB indefinitely
- Set both `TIMEZONE` and the container `TZ` to your local zone

## Legal and etiquette

This tool reads public availability endpoints at a deliberately modest rate
with a descriptive user agent. It is intended for personal use on parks you
would otherwise refresh by hand. It does not bypass access controls, does not
solve CAPTCHAs, and does not automate booking or payment. Review each
provider's terms before enabling it and keep the polling interval polite.

## License

MIT
