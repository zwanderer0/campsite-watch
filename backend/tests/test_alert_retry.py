from __future__ import annotations

from datetime import date

from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.core.config import get_settings
from backend.app.models.schemas import NotificationOutbox, Opening
from backend.app.services.alerting import deliver_alert


class _FailingTelegram:
    def send_message_sync(self, text: str, **kwargs):
        return {
            "ok": False,
            "http_status": 429,
            "description": "Too Many Requests",
            "retry_after": 12,
        }


def test_failed_telegram_delivery_is_queued_without_external_call(
    tmp_path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path}/retry.db")
    SQLModel.metadata.create_all(engine)
    settings = get_settings()
    original = {
        "alert_log_path": settings.alert_log_path,
        "macos_notify": settings.macos_notify,
        "smtp_host": settings.smtp_host,
        "telegram_enabled": settings.telegram_enabled,
        "telegram_bot_token": settings.telegram_bot_token,
        "telegram_chat_id": settings.telegram_chat_id,
    }
    settings.alert_log_path = str(tmp_path / "alerts.jsonl")
    settings.macos_notify = False
    settings.smtp_host = ""
    settings.telegram_enabled = True
    settings.telegram_bot_token = "test-token"
    settings.telegram_chat_id = "123"
    monkeypatch.setattr(
        "backend.app.services.telegram.get_telegram",
        lambda: _FailingTelegram(),
    )
    opening = Opening(
        fingerprint="provider|park|site|2026-08-07|2026-08-09",
        provider="test",
        campground_external_id="park",
        park_name="Park",
        campground_name="Camp",
        campsite_id="site",
        campsite_name="Site 23",
        start_date=date(2026, 8, 7),
        end_date=date(2026, 8, 9),
        nights=2,
        booking_url="https://example.test/book",
    )
    try:
        with Session(engine) as session:
            rows = deliver_alert(session, opening, "owner@example.test")
            assert any(row.channel == "telegram" and not row.success for row in rows)
            queued = session.exec(select(NotificationOutbox)).one()
            assert queued.status == "pending"
            assert queued.payload["action_label"] == "Book Now"
            assert queued.payload["action_url"] == "https://example.test/book"
    finally:
        for key, value in original.items():
            setattr(settings, key, value)
