"""Telegram Bot API — alerts + human-verification assist prompts.

What Telegram CAN do for CAPTCHA:
  - Notify you instantly when San Mateo AWS WAF session expires
  - Send a screenshot of the wall
  - Show the official link and explain the next human step

What Telegram CANNOT do:
  - Solve AWS WAF by typing text in chat (interactive puzzle, not a text code)
  - Solve or bypass a CAPTCHA on your behalf

Setup:
  1. Message @BotFather → /newbot → copy token
  2. Message your bot once, then get chat id:
       curl "https://api.telegram.org/bot<TOKEN>/getUpdates"
  3. .env:
       TELEGRAM_BOT_TOKEN=...
       TELEGRAM_CHAT_ID=...
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Optional

import httpx

from backend.app.core.config import get_settings

logger = logging.getLogger("campsite_watch.telegram")

API = "https://api.telegram.org"


class TelegramClient:
    def __init__(self) -> None:
        s = get_settings()
        self.token = (s.telegram_bot_token or "").strip()
        self.chat_id = (s.telegram_chat_id or "").strip()
        self.enabled_flag = bool(s.telegram_enabled)

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id and self.enabled_flag is not False)

    def _url(self, method: str) -> str:
        return f"{API}/bot{self.token}/{method}"

    async def send_message(
        self,
        text: str,
        *,
        chat_id: Optional[str] = None,
        parse_mode: Optional[str] = None,
        disable_preview: bool = True,
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not self.configured:
            return {"ok": False, "error": "telegram_not_configured"}
        payload: dict[str, Any] = {
            "chat_id": chat_id or self.chat_id,
            "text": text[:4000],
            "disable_web_page_preview": disable_preview,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                r = await client.post(self._url("sendMessage"), json=payload)
                try:
                    data = r.json()
                except ValueError:
                    data = {
                        "ok": False,
                        "description": f"Telegram returned HTTP {r.status_code}",
                    }
                data.setdefault("http_status", r.status_code)
                parameters = data.get("parameters") if isinstance(data, dict) else None
                if isinstance(parameters, dict) and parameters.get("retry_after") is not None:
                    data["retry_after"] = parameters["retry_after"]
                if not data.get("ok"):
                    logger.warning("telegram sendMessage failed: %s", data)
                return data
        except Exception as exc:  # noqa: BLE001
            logger.exception("telegram send failed")
            return {"ok": False, "error": str(exc)}

    def send_message_sync(self, text: str, **kwargs: Any) -> dict[str, Any]:
        try:
            return asyncio.run(self.send_message(text, **kwargs))
        except RuntimeError:
            # already in event loop
            loop = asyncio.get_event_loop()
            return loop.run_until_complete(self.send_message(text, **kwargs))

    async def send_photo(
        self,
        photo_path: Path,
        *,
        caption: str = "",
        chat_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if not self.configured:
            return {"ok": False, "error": "telegram_not_configured"}
        if not photo_path.exists():
            return {"ok": False, "error": "photo_missing"}
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                with photo_path.open("rb") as fh:
                    r = await client.post(
                        self._url("sendPhoto"),
                        data={
                            "chat_id": chat_id or self.chat_id,
                            "caption": caption[:1024],
                        },
                        files={"photo": fh},
                    )
                return r.json()
        except Exception as exc:  # noqa: BLE001
            logger.exception("telegram photo failed")
            return {"ok": False, "error": str(exc)}

    async def get_me(self) -> dict[str, Any]:
        if not self.token:
            return {"ok": False, "error": "no_token"}
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(self._url("getMe"))
            return r.json()

    async def get_updates(self, offset: Optional[int] = None, timeout: int = 0) -> dict[str, Any]:
        if not self.token:
            return {"ok": False, "error": "no_token"}
        params: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            params["offset"] = offset
        async with httpx.AsyncClient(timeout=timeout + 15) as client:
            r = await client.get(self._url("getUpdates"), params=params)
            return r.json()


def get_telegram() -> TelegramClient:
    return TelegramClient()


async def notify_opening(
    *,
    park: str,
    campground: str,
    campsite: str,
    start: str,
    end: str,
    nights: int,
    score: float,
    reason: str,
    booking_url: str,
    event_type: str,
) -> dict[str, Any]:
    tg = get_telegram()
    text = (
        "SITE OPEN\n"
        f"{park} / {campground}\n"
        f"Site: {campsite}\n"
        f"Dates: {start} → {end} ({nights}n)\n"
        f"Event: {event_type}\n"
        f"Score: {score:.1f}\n"
        f"{reason}\n"
        f"Book manually: {booking_url}\n"
        "(Nothing was reserved automatically.)"
    )
    return await tg.send_message(
        text,
        disable_preview=False,
        reply_markup={
            "inline_keyboard": [[{"text": "Book Now", "url": booking_url}]],
        },
    )


async def notify_system(subject: str, body: str) -> dict[str, Any]:
    tg = get_telegram()
    return await tg.send_message(f"{subject}\n\n{body[:3500]}")


async def notify_release_candidate(
    *,
    park: str,
    campsite: str,
    dates: str,
    expected_release: str,
    prepare_url: str,
    minutes_until: Optional[int] = None,
) -> dict[str, Any]:
    """Send a one-tap preparation warning for an authoritative release signal."""
    tg = get_telegram()
    lead = (
        f"Expected in about {minutes_until} minutes"
        if minutes_until is not None
        else "Prepare before the release window"
    )
    text = (
        "CANCELLATION FOUND\n"
        f"{park}\n"
        f"Site: {campsite}\n"
        f"Dates: {dates}\n"
        f"Expected release: {expected_release}\n"
        f"{lead}\n\n"
        "Open the official page and be ready to book manually."
    )
    return await tg.send_message(
        text,
        disable_preview=False,
        reply_markup={
            "inline_keyboard": [[{"text": "Prepare", "url": prepare_url}]],
        },
    )


async def notify_heartbeat(
    *,
    watcher_state: str,
    last_success: str,
    next_check: str,
    providers_needing_action: int,
) -> dict[str, Any]:
    """Daily dead-man signal for the unattended NAS process."""
    tg = get_telegram()
    return await tg.send_message(
        "Campsite Watch heartbeat\n"
        f"State: {watcher_state}\n"
        f"Last successful check: {last_success}\n"
        f"Next check: {next_check}\n"
        f"Action needed: {providers_needing_action}"
    )


async def notify_captcha_needed(
    *,
    park_label: str = "San Mateo Memorial Park (Itinio)",
    reason: str = "AWS WAF session expired or not configured",
    solve_url: str = "https://secure.itinio.com/sanmateo/memorial-park",
    screenshot: Optional[Path] = None,
) -> dict[str, Any]:
    """Prompt owner with a clickable link to open and solve CAPTCHA themselves."""
    tg = get_telegram()
    text = (
        "ACTION NEEDED — HUMAN VERIFICATION\n"
        f"{park_label}\n"
        f"Why: {reason}\n\n"
        "Open the private verification session, complete the check yourself, then tap Verify in the dashboard:\n"
        f"{solve_url}\n\n"
        "The monitor changes back to healthy only after a verification scan succeeds.\n\n"
        "Nothing is booked automatically."
    )
    result = await tg.send_message(
        text,
        disable_preview=False,
        reply_markup={
            "inline_keyboard": [[{"text": "Verify now", "url": solve_url}]],
        },
    )
    if screenshot and screenshot.exists():
        await tg.send_photo(screenshot, caption=f"Solve here: {solve_url}")
    return result


async def handle_bot_command(text: str, chat_id: str) -> str:
    """Process simple owner commands from Telegram."""
    tg = get_telegram()
    if str(chat_id) != str(tg.chat_id):
        return "Unauthorized chat."

    cmd = (text or "").strip().split()[0].lower()
    if cmd in {"/start", "/help"}:
        return (
            "Campsite Watch bot\n"
            "/status — health + automation ready?\n"
            "/scan — trigger full scan\n"
            "/solvesmc — show the human-verification instruction\n"
            "/captcha — human-verification status\n"
            "/automation — unattended readiness\n"
            "/test — test message\n"
            "Openings + DOWN/RECOVERED are pushed automatically. Never auto-books."
        )
    if cmd == "/test":
        await tg.send_message("Campsite Watch Telegram OK ✅", chat_id=chat_id)
        return "Test sent."
    if cmd == "/captcha":
        return (
            "CAPTCHA mode: human verification required.\n"
            "Open the official link from the Action Needed alert, complete the check yourself, "
            "then wait for the next permitted scan to verify the monitor."
        )
    if cmd == "/status":
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                s = get_settings()
                base = f"http://127.0.0.1:{s.api_port}"
                r = await client.get(f"{base}/api/health")
                data = r.json()
                auto = (await client.get(f"{base}/api/automation")).json()
            return (
                f"status={data.get('status')}\n"
                f"openings={data.get('openings_available')}\n"
                f"up={data.get('connections_up')} down={data.get('connections_down')} "
                f"manual={data.get('connections_manual')}\n"
                f"last_scan={data.get('last_scan_at')}\n"
                f"automation_ready={auto.get('ready')} mode={auto.get('mode')}\n"
                f"smc_auto={auto.get('unattended_san_mateo')}"
            )
        except Exception as exc:  # noqa: BLE001
            return f"status failed: {exc}"
    if cmd == "/automation":
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                s = get_settings()
                r = await client.get(f"http://127.0.0.1:{s.api_port}/api/automation")
                data = r.json()
            return (
                f"mode={data.get('mode')} ready={data.get('ready')}\n"
                f"blockers={data.get('blockers')}\n"
                f"warnings={data.get('warnings')}"
            )
        except Exception as exc:  # noqa: BLE001
            return f"automation status failed: {exc}"
    if cmd == "/scan":
        try:
            async with httpx.AsyncClient(timeout=600) as client:
                s = get_settings()
                r = await client.post(f"http://127.0.0.1:{s.api_port}/api/scan")
                data = r.json()
            return (
                f"scan {data.get('status')}: scanned={data.get('campgrounds_scanned')} "
                f"openings={data.get('openings_found')} alerts={data.get('alerts_sent')}"
            )
        except Exception as exc:  # noqa: BLE001
            return f"scan failed: {exc}"
    if cmd in {"/solvesmc", "/solve"}:
        return (
            "Human verification is required. Open the official San Mateo booking page from "
            "the Action Needed alert and complete the check in your own browser. The monitor "
            "will never attempt to solve it automatically."
        )
    return f"Unknown command: {cmd}. Try /help"


async def telegram_poll_loop(stop_event: asyncio.Event) -> None:
    """Long-poll Telegram for owner commands (optional background task)."""
    tg = get_telegram()
    if not tg.configured or not get_settings().telegram_poll_commands:
        logger.info("telegram command poll disabled or not configured")
        return
    offset: Optional[int] = None
    logger.info("telegram command poll starting")
    while not stop_event.is_set():
        try:
            data = await tg.get_updates(offset=offset, timeout=25)
            if not data.get("ok"):
                await asyncio.sleep(5)
                continue
            for upd in data.get("result") or []:
                offset = int(upd["update_id"]) + 1
                msg = upd.get("message") or upd.get("edited_message") or {}
                text = msg.get("text") or ""
                chat = msg.get("chat") or {}
                chat_id = str(chat.get("id") or "")
                if not text.startswith("/"):
                    continue
                reply = await handle_bot_command(text, chat_id)
                await tg.send_message(reply, chat_id=chat_id)
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001
            logger.exception("telegram poll error")
            await asyncio.sleep(5)
    logger.info("telegram command poll stopped")
