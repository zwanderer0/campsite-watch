# UGREEN NAS: private dashboard with Tailscale

Run Campsite Watch only on your Tailscale network. Do not port-forward the
dashboard or use Tailscale Funnel for it.

## Start the container

```bash
cd /volume1/docker/campsite-watch
docker compose up -d --build
curl -s http://127.0.0.1:8765/api/health
curl -s http://127.0.0.1:8765/api/automation
```

The named Docker volume `campsite_watch_data` keeps the SQLite database and
alert receipts when the container restarts.

## Expose it privately

Install/sign in to Tailscale on the NAS and then use Tailscale Serve to expose
the host-local service to your tailnet:

```bash
sudo tailscale serve --bg http://127.0.0.1:8765
tailscale serve status
```

Open the HTTPS URL shown by `tailscale serve status` from a device signed in to
the same tailnet. Keep Tailscale ACLs limited to your own devices.

Put that exact origin in `.env`; Telegram human-action buttons are built from
it:

```env
DASHBOARD_BASE_URL=https://your-nas.your-tailnet.ts.net
```

Do not use a trailing public proxy, port forwarding, or Tailscale Funnel. The
dashboard is intentionally protected by the tailnet boundary, while the
interactive human-action browser additionally requires a short-lived signed
token.

## Remote operating model

- Telegram is the immediate alert channel for openings, DOWN/RECOVERED, and
  human-verification handoffs.
- The dashboard is for current inventory, activity progress, action queue,
  preferences, and durable alert history.
- CAPTCHA is a human browser action inside a relayed monitor-owned Chromium
  session. Your click/keyboard input is forwarded, the saved cookie jar remains
  on the NAS, and the app never solves it automatically.
- Live provider polling remains disabled until a permitted feed is explicitly
  configured in `.env`.

## Checks after every change

```bash
docker compose ps
docker compose logs --tail=200 campsite-watch
curl -s http://127.0.0.1:8765/api/automation | python3 -m json.tool
curl -s http://127.0.0.1:8765/api/action-needed | python3 -m json.tool
curl -s http://127.0.0.1:8765/api/command-center | python3 -m json.tool
```

Back up the named volume before upgrades. The app is intentionally not a
public internet service; Tailscale is the remote-access boundary.
