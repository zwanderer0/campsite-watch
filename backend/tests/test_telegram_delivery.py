from __future__ import annotations

import pytest
from types import SimpleNamespace

from backend.app.api import routes
from backend.app.core.config import get_settings
from backend.app.services import alerting, telegram


class _Response:
    def __init__(self, payload: dict, status_code: int) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return dict(self._payload)


class _AsyncClient:
    response = _Response({"ok": True, "result": {"message_id": 9}}, 200)
    last_payload: dict | None = None

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def post(self, url: str, *, json: dict):
        type(self).last_payload = json
        return type(self).response


@pytest.mark.asyncio
async def test_telegram_book_button_is_sent(monkeypatch):
    settings = get_settings()
    old = (
        settings.telegram_enabled,
        settings.telegram_bot_token,
        settings.telegram_chat_id,
    )
    settings.telegram_enabled = True
    settings.telegram_bot_token = "test-token"
    settings.telegram_chat_id = "123"
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _AsyncClient)
    try:
        client = telegram.TelegramClient()
        result = await client.send_message(
            "SITE OPEN",
            reply_markup={
                "inline_keyboard": [
                    [{"text": "Book Now", "url": "https://example.test/book"}]
                ]
            },
        )
        assert result["ok"] is True
        assert _AsyncClient.last_payload is not None
        button = _AsyncClient.last_payload["reply_markup"]["inline_keyboard"][0][0]
        assert button == {"text": "Book Now", "url": "https://example.test/book"}
    finally:
        (
            settings.telegram_enabled,
            settings.telegram_bot_token,
            settings.telegram_chat_id,
        ) = old


@pytest.mark.asyncio
async def test_telegram_429_exposes_retry_after(monkeypatch):
    settings = get_settings()
    old = (
        settings.telegram_enabled,
        settings.telegram_bot_token,
        settings.telegram_chat_id,
    )
    settings.telegram_enabled = True
    settings.telegram_bot_token = "test-token"
    settings.telegram_chat_id = "123"
    _AsyncClient.response = _Response(
        {
            "ok": False,
            "description": "Too Many Requests",
            "parameters": {"retry_after": 17},
        },
        429,
    )
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _AsyncClient)
    try:
        result = await telegram.TelegramClient().send_message("test")
        assert result["ok"] is False
        assert result["http_status"] == 429
        assert result["retry_after"] == 17
    finally:
        _AsyncClient.response = _Response(
            {"ok": True, "result": {"message_id": 9}}, 200
        )
        (
            settings.telegram_enabled,
            settings.telegram_bot_token,
            settings.telegram_chat_id,
        ) = old


@pytest.mark.asyncio
async def test_telegram_test_route_uses_single_delivery_path(monkeypatch):
    class _ConfiguredTelegram:
        configured = True

    delivered: list[dict] = []

    def fake_delivery(session, **kwargs):
        delivered.append(kwargs)
        return [
            SimpleNamespace(
                channel="file",
                success=True,
                receipt="file:test",
                error=None,
            ),
            SimpleNamespace(
                channel="telegram",
                success=True,
                receipt="telegram:10",
                error=None,
            ),
        ]

    monkeypatch.setattr(telegram, "get_telegram", lambda: _ConfiguredTelegram())
    monkeypatch.setattr(alerting, "deliver_system_alert", fake_delivery)

    response = await routes.telegram_test(session=object())

    assert len(delivered) == 1
    assert response["ok"] is True
    assert [row["channel"] for row in response["channels"]] == [
        "file",
        "telegram",
    ]
