"""Owner login for the dashboard when it is exposed beyond loopback.

Enabled by setting DASHBOARD_PASSWORD. With it set, every request must carry
a signed, expiring cookie; the only exemptions are the login endpoint itself
and the unauthenticated liveness probe (/api/ping) used by the container
healthcheck. With no password configured (local prototype on 127.0.0.1),
behavior is unchanged.

The cookie value is stateless: "<expiry_unix>.<hmac>" where the HMAC key is
derived from the configured password, so changing the password immediately
invalidates every outstanding cookie.
"""
from __future__ import annotations


import hashlib
import hmac
import time

from backend.app.core.config import get_settings

COOKIE_NAME = "cw_auth"
EXEMPT_PATHS = {"/api/ping", "/api/auth/login"}

LOGIN_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Campsite Watch — Sign in</title>
<style>
  body { font-family: -apple-system, system-ui, sans-serif; display: grid;
         place-items: center; min-height: 100vh; margin: 0; background: #101613;
         color: #e8f0ea; }
  form { background: #1a231e; padding: 2rem 2.2rem; border-radius: 14px;
         display: grid; gap: .9rem; min-width: 270px;
         box-shadow: 0 8px 30px rgba(0,0,0,.4); }
  h1 { font-size: 1.05rem; margin: 0 0 .3rem; font-weight: 600; }
  input { padding: .65rem .8rem; border-radius: 8px; border: 1px solid #33463b;
          background: #101613; color: inherit; font-size: 1rem; }
  button { padding: .65rem; border-radius: 8px; border: 0; background: #2e7d4f;
           color: white; font-size: 1rem; font-weight: 600; cursor: pointer; }
  p.err { color: #ff9c9c; font-size: .85rem; margin: 0; }
</style>
</head>
<body>
<form method="post" action="/api/auth/login">
  <h1>🏕️ Campsite Watch</h1>
  __ERROR__
  <input type="password" name="password" placeholder="Dashboard password"
         autofocus autocomplete="current-password">
  <button type="submit">Sign in</button>
</form>
</body>
</html>"""


def _key(password: str) -> bytes:
    return hashlib.sha256(f"campsite-watch-auth:{password}".encode()).digest()


def mint_token(password: str, *, days: int, now: float | None = None) -> str:
    expiry = int((now if now is not None else time.time()) + days * 86400)
    signature = hmac.new(_key(password), str(expiry).encode(), hashlib.sha256)
    return f"{expiry}.{signature.hexdigest()}"


def verify_token(token: str, password: str, *, now: float | None = None) -> bool:
    try:
        expiry_raw, signature = token.split(".", 1)
        expiry = int(expiry_raw)
    except (ValueError, AttributeError):
        return False
    if expiry < (now if now is not None else time.time()):
        return False
    expected = hmac.new(_key(password), expiry_raw.encode(), hashlib.sha256)
    return hmac.compare_digest(expected.hexdigest(), signature)


def password_matches(supplied: str) -> bool:
    configured = get_settings().dashboard_password
    return bool(configured) and hmac.compare_digest(
        supplied.encode(), configured.encode()
    )


# --- Brute-force throttle -------------------------------------------------
# A per-second sleep does not slow a parallel attack: concurrent requests
# sleep concurrently. Cap the number of failures allowed per window instead,
# and lock out afterwards. State is per-process and in-memory, which is the
# right scope for a single-container deployment.
MAX_FAILURES = 8
LOCKOUT_SECONDS = 900
_failures: list[float] = []
_locked_until: float = 0.0


def login_locked_out(now: float | None = None) -> bool:
    now = now if now is not None else time.time()
    return now < _locked_until


def record_login_failure(now: float | None = None) -> bool:
    """Record a failed attempt; returns True when it triggers a lockout."""
    global _locked_until
    now = now if now is not None else time.time()
    cutoff = now - LOCKOUT_SECONDS
    _failures[:] = [stamp for stamp in _failures if stamp > cutoff]
    _failures.append(now)
    if len(_failures) >= MAX_FAILURES:
        _locked_until = now + LOCKOUT_SECONDS
        _failures.clear()
        return True
    return False


def record_login_success() -> None:
    global _locked_until
    _failures.clear()
    _locked_until = 0.0


def reset_login_throttle() -> None:
    """Test helper: clear all throttle state."""
    record_login_success()


def login_page(error: str = "") -> str:
    message = f'<p class="err">{error}</p>' if error else ""
    return LOGIN_HTML.replace("__ERROR__", message)
