"""Campsite Watch FastAPI application."""
from __future__ import annotations

import asyncio
import logging
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import asyncio as _asyncio
import os
from urllib.parse import urlencode

from fastapi import FastAPI, Form, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

# Ensure project root on path when launched as script
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.api.routes import router  # noqa: E402
from backend.app.core.config import get_settings  # noqa: E402
from backend.app.db.session import init_db, session_scope  # noqa: E402
from backend.app.scheduler.jobs import start_scheduler, stop_scheduler  # noqa: E402
from backend.app.services.monitor import ensure_seeded, reconcile_stale_scan_runs  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


class _SecretRedactionFilter(logging.Filter):
    """Prevent credentials embedded in third-party request URLs reaching logs."""

    _telegram_token = re.compile(
        r"(?P<prefix>(?:https?://api\.telegram\.org/)?bot)"
        r"[0-9]+:[A-Za-z0-9_-]+",
        flags=re.IGNORECASE,
    )
    _bearer = re.compile(
        r"(?P<prefix>authorization[\"']?\s*[:=]\s*[\"']?bearer\s+)"
        r"[A-Za-z0-9._~-]+",
        flags=re.IGNORECASE,
    )

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = self._telegram_token.sub(
            r"\g<prefix><redacted>",
            message,
        )
        redacted = self._bearer.sub(
            r"\g<prefix><redacted>",
            redacted,
        )
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


for _handler in logging.getLogger().handlers:
    _handler.addFilter(_SecretRedactionFilter())

# HTTPX logs full Telegram method URLs at INFO; APScheduler logs every one-second
# outbox tick. Keep operational logs useful without leaking credentials or
# producing unbounded noise.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("apscheduler.executors.default").setLevel(logging.WARNING)

logger = logging.getLogger("campsite_watch")


@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio

    settings = get_settings()
    init_db()
    with session_scope() as session:
        ensure_seeded(session)
        reconcile_stale_scan_runs(session, process_restarted=True)
    start_scheduler()

    stop_tg = asyncio.Event()
    tg_task = None
    if settings.telegram_bot_token and settings.telegram_chat_id and settings.telegram_poll_commands:
        from backend.app.services.telegram import telegram_poll_loop

        tg_task = asyncio.create_task(telegram_poll_loop(stop_tg))
        logger.info("Telegram command poll enabled")

    async def _scheduler_watchdog() -> None:
        """Exit the process when the scheduler heartbeat goes stale.

        A wedged scheduler behind a live HTTP server is invisible to the
        container healthcheck; exiting lets `restart: unless-stopped`
        recover it. Uses a monotonic-clock startup grace so a slow boot is
        never mistaken for staleness.
        """
        from backend.app.services import watchdog

        loop = asyncio.get_running_loop()
        started = loop.time()
        while True:
            await asyncio.sleep(watchdog.CHECK_INTERVAL_SECONDS)
            if loop.time() - started < watchdog.STARTUP_GRACE_SECONDS:
                continue
            try:
                with session_scope() as session:
                    age = watchdog.heartbeat_age_seconds(session)
            except Exception:  # noqa: BLE001
                # A broken DB is the readiness system's problem; the
                # watchdog only judges scheduler freshness.
                continue
            if watchdog.is_stale(age):
                logger.critical(
                    "scheduler heartbeat is %.0f s old (limit %s) — exiting "
                    "so the container supervisor restarts a working scheduler",
                    age,
                    watchdog.STALE_AFTER_SECONDS,
                )
                import os as _os

                _os._exit(watchdog.EXIT_CODE_STALE_SCHEDULER)

    watchdog_task = asyncio.create_task(_scheduler_watchdog())

    logger.info(
        "Campsite Watch up — origin %s owner %s tz %s telegram=%s",
        settings.origin_zip,
        settings.owner_email,
        settings.timezone,
        bool(settings.telegram_bot_token and settings.telegram_chat_id),
    )
    yield
    stop_tg.set()
    watchdog_task.cancel()
    try:
        await watchdog_task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass
    if tg_task:
        tg_task.cancel()
        try:
            await tg_task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            pass
    from backend.app.services.verification_browser import verification_browser

    await verification_browser.close_all()
    stop_scheduler()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    from backend.app.services import dashboard_auth

    @app.middleware("http")
    async def _dashboard_auth_gate(request, call_next):
        password = get_settings().dashboard_password
        if not password or request.url.path in dashboard_auth.EXEMPT_PATHS:
            return await call_next(request)
        token = request.cookies.get(dashboard_auth.COOKIE_NAME) or ""
        if dashboard_auth.verify_token(token, password):
            return await call_next(request)
        # Bookmarkable auto-login: `?k=<dashboard password>` on any page logs
        # in and redirects to the same URL without the key, so the owner's
        # phone shortcut opens straight into the dashboard or live view.
        # The key is equivalent to the password — keep such links private.
        supplied_key = request.query_params.get("k") or ""
        if supplied_key and dashboard_auth.password_matches(supplied_key):
            dashboard_auth.record_login_success()
            clean = [
                (name, value)
                for name, value in request.query_params.multi_items()
                if name != "k"
            ]
            target = request.url.path
            if clean:
                # safe="/" keeps values like path=vnc/websockify intact:
                # percent-encoding that slash breaks noVNC's connection URL.
                target += "?" + urlencode(clean, safe="/")
            response = RedirectResponse(target, status_code=303)
            response.set_cookie(
                dashboard_auth.COOKIE_NAME,
                dashboard_auth.mint_token(
                    password,
                    days=max(1, get_settings().dashboard_session_days),
                ),
                max_age=max(1, get_settings().dashboard_session_days) * 86400,
                httponly=True,
                samesite="lax",
            )
            return response
        if request.url.path.startswith("/api/"):
            return JSONResponse(
                {"detail": "authentication required"}, status_code=401
            )
        return HTMLResponse(dashboard_auth.login_page(), status_code=401)

    @app.get("/api/ping")
    def ping() -> dict:
        """Unauthenticated liveness probe for container healthchecks only."""
        return {"ok": True}

    @app.post("/api/auth/login")
    async def dashboard_login(password: str = Form("")):
        current = get_settings()
        if not current.dashboard_password:
            return RedirectResponse("/", status_code=303)
        if dashboard_auth.login_locked_out():
            return HTMLResponse(
                dashboard_auth.login_page(
                    "Too many failed attempts. Try again later."
                ),
                status_code=429,
            )
        if not dashboard_auth.password_matches(password):
            # Sleep alone cannot slow a parallel attack (concurrent requests
            # sleep concurrently); the failure counter + lockout does.
            locked = dashboard_auth.record_login_failure()
            await _asyncio.sleep(0.8)
            if locked:
                logger.warning(
                    "dashboard login locked out after %s failed attempts",
                    dashboard_auth.MAX_FAILURES,
                )
            return HTMLResponse(
                dashboard_auth.login_page(
                    "Too many failed attempts. Try again later."
                    if locked
                    else "Wrong password — try again."
                ),
                status_code=429 if locked else 401,
            )
        dashboard_auth.record_login_success()
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            dashboard_auth.COOKIE_NAME,
            dashboard_auth.mint_token(
                current.dashboard_password,
                days=max(1, current.dashboard_session_days),
            ),
            max_age=max(1, current.dashboard_session_days) * 86400,
            httponly=True,
            samesite="lax",
        )
        return response

    app.include_router(router, prefix="/api")

    # --- Live browser view (noVNC) on the same origin and same login ---
    # The x11vnc server runs passwordless but bound to container loopback;
    # the ONLY way in from outside is this websocket bridge, which requires
    # the same signed dashboard cookie as everything else. One login covers
    # the dashboard and the live view.
    novnc_dir = Path(os.environ.get("NOVNC_WEB_DIR", "/usr/share/novnc"))
    vnc_host = "127.0.0.1"
    vnc_port = int(os.environ.get("VNC_TCP_PORT", "5900"))

    # noVNC defaults to a root-level "websockify" path when the page URL
    # carries no ?path= parameter, so serve both spellings. Otherwise a link
    # missing that parameter fails with a bare "failed to connect".
    @app.websocket("/websockify")
    @app.websocket("/vnc/websockify")
    async def vnc_bridge(websocket: WebSocket) -> None:
        from backend.app.services import dashboard_auth as _auth

        password = get_settings().dashboard_password
        if password:
            token = websocket.cookies.get(_auth.COOKIE_NAME) or ""
            if not _auth.verify_token(token, password):
                await websocket.close(code=4401)
                return
        offered = websocket.headers.get("sec-websocket-protocol") or ""
        subprotocol = "binary" if "binary" in offered else None
        await websocket.accept(subprotocol=subprotocol)
        try:
            reader, writer = await _asyncio.open_connection(vnc_host, vnc_port)
        except OSError:
            await websocket.close(code=1011)
            return

        async def pump_ws_to_tcp() -> None:
            while True:
                data = await websocket.receive_bytes()
                writer.write(data)
                await writer.drain()

        async def pump_tcp_to_ws() -> None:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                await websocket.send_bytes(data)

        tasks = [
            _asyncio.create_task(pump_ws_to_tcp()),
            _asyncio.create_task(pump_tcp_to_ws()),
        ]
        try:
            done, pending = await _asyncio.wait(
                tasks, return_when=_asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                await websocket.close()
            except Exception:  # noqa: BLE001
                pass

    if novnc_dir.exists():
        app.mount(
            "/vnc",
            StaticFiles(directory=str(novnc_dir), html=True),
            name="novnc",
        )

    frontend_dist = ROOT / "frontend" / "dist"
    frontend_src = ROOT / "frontend"
    # Prefer built assets; fall back to simple static dashboard
    static_dir = frontend_dist if frontend_dist.exists() else frontend_src
    index = static_dir / "index.html"
    if static_dir.exists():
        assets = static_dir / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

        @app.get("/")
        def index_page():
            if index.exists():
                # The HTML shell names content-hashed frontend assets. Browsers
                # and reverse proxies must revalidate the shell so a restart or
                # deployment cannot leave the owner looking at an obsolete UI.
                # Hashed files under /assets remain independently cacheable.
                return FileResponse(
                    index,
                    headers={
                        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                        "Pragma": "no-cache",
                        "Expires": "0",
                    },
                )
            return {"message": "Campsite Watch API", "docs": "/docs"}

    return app


app = create_app()
