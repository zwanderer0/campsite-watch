# UGREEN NAS monitor: operational automation, human-gated portal access

This deployment keeps the monitor alive and useful around the clock. It does
not automate CAPTCHA completion, reservations, carts, checkout, or payment.

## What runs autonomously

```text
permitted provider feed → normalize → availability episode → rank → Telegram
provider failure → backoff → durable job retry → RECOVERED alert
Telegram failure/429 → persistent outbox → bounded exponential retry
process restart → recover leases/jobs → Docker restart → continue
human verification → private action link → owner completes it → verify again
```

The dashboard's important states are deliberately separate:

- `Working`: a single admitted scan is making progress.
- `Healthy`: last permitted scan succeeded.
- `Degraded` or `Down`: retry/backoff is in progress; you receive one useful alert and a recovery alert.
- `Action Needed`: a human decision is required, such as official-site verification.
- `Dashboard only`: no network provider is enabled, so no portal requests are made.

## Required configuration before deployment

```env
API_HOST=0.0.0.0
API_PORT=8765
DASHBOARD_BASE_URL=https://your-nas.your-tailnet.ts.net
TZ=America/Los_Angeles
MACOS_NOTIFY=false

TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
TELEGRAM_POLL_COMMANDS=true

# Leave false until you have a documented permitted feed or written authorization.
ENABLE_NETWORK_POLLING=false
PERMITTED_POLLING_PROVIDERS=
PERMITTED_POLLING_CAMPGROUNDS=
```

When a provider feed is explicitly authorized, enable only that provider:

```env
ENABLE_NETWORK_POLLING=true
PERMITTED_POLLING_PROVIDERS=reserve_california
PERMITTED_POLLING_CAMPGROUNDS=rca:695,rca:655
ROUTINE_SCAN_INTERVAL_SECONDS=900
```

Do not set CAPTCHA solver keys. A CAPTCHA always becomes a human handoff in
the dashboard and Telegram. `DASHBOARD_BASE_URL` must be the private HTTPS URL
shown by Tailscale Serve so Telegram can open the monitor-owned browser panel.

Keep `.env` readable only by the NAS service account (`chmod 600 .env`). Saved
browser storage contains account cookies; the app stores that directory as
mode `700` and its JSON files as mode `600`. Do not print expanded Compose
configuration into logs; use `docker compose config --quiet` for syntax checks.

## Adaptive schedule

Jobs are stored in SQLite rather than held only in process memory, so a restart
does not lose the next useful check.

- The official California State Parks availability source reports a 15-minute
  refresh. Automated checks therefore run at 8:00, 8:15, and 8:30 a.m.; the
  7:55 preflight prepares the exact ReserveCalifornia page for the owner's
  faster manual refresh.
- When a Friday or Saturday first enters the six-calendar-month window,
  Portola and Henry Cowell use that bounded public-feed cadence but no
  “cancellation found” warning, because new inventory is not a cancellation.
- County parks: far weekends check in the morning; nearer weekends add an
  evening check; next-weekend Thursday/Friday/Saturday checks follow the
  decision windows in the dashboard plan.
- A newly observed transition gets a brief one-minute county burst. Provider
  backoff and `Retry-After` always override an aggressive cadence.
- Quiet routine checks use `ROUTINE_SCAN_INTERVAL_SECONDS`, not a constant
  all-day refresh loop.

Every scoped check asks for independent Fri-Sun, Fri-Sat, Sat-Sun, Friday-only,
and Saturday-only variants. Adjacent single nights at the same site can form a
usable stay.

## NAS startup

```bash
cd /volume1/docker/campsite-watch
docker compose up -d --build
docker compose logs -f campsite-watch
curl -s http://127.0.0.1:8765/api/automation | python3 -m json.tool
```

`/api/automation` is the go/no-go check. It reports whether an authorized feed
and Telegram are configured, whether a scan is active, and the exact next
human action. Do not deploy a polling loop until it reports `ready: true`.

## Reliability contract

| Event | System response | Human response |
|---|---|---|
| Duplicate Scan now / Scheduler / bot request | Rejects the duplicate; the active scan keeps running | None |
| Process dies mid-scan | Marks stale run `interrupted` on startup, then resumes scheduled work | None |
| Provider timeout/failure | Per-provider isolation and exponential backoff | Investigate only if it remains DOWN |
| Provider recovers | Sends RECOVERED alert and resumes normal cadence | None |
| Opening found in an enabled permitted feed | Opens one availability episode, ranks it, sends an exact-link Telegram alert, and retries transient delivery failures | Tap **Book Now** and book manually |
| CAPTCHA/human check | Sends one private Action Needed link and hosts the monitor-owned browser; does not solve it | Click/type through the official challenge, then tap **Finish & verify** |
| Human step completed but source still blocked | Keeps the action open and health non-green | Retry the human step |
| Daily heartbeat missing | No false “healthy” claim is made | Check the NAS/container and Telegram |

## Before calling it production-ready

1. Run the safe smoke test locally: `python scripts/smoke_test.py`.
2. Build the UI: `cd frontend && npm run build && cd ..`.
3. On the NAS, verify `/api/automation`; it must be ready only after Telegram
   and a documented permitted source are configured.
4. Use Tailscale Serve rather than exposing port 8765 publicly; see
   [`NAS_TAILSCALE.md`](NAS_TAILSCALE.md).
5. Trigger one permitted scan and confirm a file receipt plus Telegram test.
6. Force a temporary Telegram failure in a staging configuration and confirm
   the outbox retries rather than marking an unsent alert successful.
7. Complete a staging human-action flow and confirm health changes only after
   the independent verification succeeds.

The container volume preserves the SQLite database and alert receipts across
restarts. Back it up before upgrades.
