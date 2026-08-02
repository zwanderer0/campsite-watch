"""Deterministic delivery and retry tests for the notification outbox."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.models.schemas import NotificationOutbox
from backend.app.services.notification_outbox import (
    enqueue_notification,
    process_due_notifications,
    telegram_message,
)


class FakeTelegram:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def send_message(self, text: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((text, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/outbox.db")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


def enqueue(
    session: Session,
    *,
    key: str = "opening:portola:23:1",
    now: datetime,
    payload: dict[str, Any] | None = None,
) -> NotificationOutbox:
    row = enqueue_notification(
        session,
        idempotency_key=key,
        kind="site_open",
        payload=payload or {"text": "SITE OPEN"},
        now=now,
    )
    session.commit()
    session.refresh(row)
    return row


def test_enqueue_is_idempotent_and_keeps_original_payload(session: Session):
    now = datetime(2026, 7, 27, 15, 0)
    first = enqueue_notification(
        session,
        idempotency_key="same-event",
        kind="site_open",
        payload={"text": "original"},
        now=now,
    )
    second = enqueue_notification(
        session,
        idempotency_key="same-event",
        kind="site_open",
        payload={"text": "replacement must not overwrite"},
        now=now + timedelta(minutes=1),
    )
    session.commit()

    rows = list(session.exec(select(NotificationOutbox)).all())
    assert len(rows) == 1
    assert first is second
    assert rows[0].payload == {"text": "original"}
    assert rows[0].next_attempt_at == now


@pytest.mark.asyncio
async def test_success_records_receipt_and_sends_inline_action(session: Session):
    now = datetime(2026, 7, 27, 15, 0)
    row = enqueue(
        session,
        now=now,
        payload={
            "title": "CAPTCHA REQUIRED",
            "body": "Complete the private verification.",
            "action_url": "https://watcher.example/verify/abc",
            "action_label": "Verify now",
        },
    )
    sender = FakeTelegram({"ok": True, "result": {"message_id": 4321}})

    result = await process_due_notifications(
        session,
        sender=sender,
        now=now,
    )
    session.refresh(row)

    assert result.selected == 1
    assert result.sent == 1
    assert result.retried == 0
    assert sender.calls[0][0] == (
        "CAPTCHA REQUIRED\n\nComplete the private verification."
    )
    assert sender.calls[0][1]["reply_markup"] == {
        "inline_keyboard": [
            [
                {
                    "text": "Verify now",
                    "url": "https://watcher.example/verify/abc",
                }
            ]
        ]
    }
    assert row.status == "sent"
    assert row.attempts == 1
    assert row.sent_at == now
    assert row.next_attempt_at is None
    assert row.last_error is None
    assert row.receipt == "telegram:4321"


def test_booking_url_gets_default_book_now_button(session: Session):
    now = datetime(2026, 7, 27, 15, 0)
    row = enqueue(
        session,
        now=now,
        payload={
            "text": "SITE OPEN",
            "booking_url": "https://reserve.example/park/23",
        },
    )
    text, kwargs = telegram_message(row)
    assert text == "SITE OPEN"
    assert kwargs["reply_markup"]["inline_keyboard"][0][0] == {
        "text": "Book Now",
        "url": "https://reserve.example/park/23",
    }


@pytest.mark.asyncio
async def test_exponential_retry_then_later_success_recovers(session: Session):
    now = datetime(2026, 7, 27, 15, 0)
    row = enqueue(session, now=now)
    sender = FakeTelegram(
        {"ok": False, "description": "temporary outage"},
        {"ok": True, "result": {"message_id": 77}},
    )

    first = await process_due_notifications(
        session,
        sender=sender,
        now=now,
        base_delay_seconds=10,
    )
    session.refresh(row)
    assert first.retried == 1
    assert row.status == "pending"
    assert row.attempts == 1
    assert row.next_attempt_at == now + timedelta(seconds=10)
    assert row.last_error == "temporary outage"

    early = await process_due_notifications(
        session,
        sender=sender,
        now=now + timedelta(seconds=9),
        base_delay_seconds=10,
    )
    assert early.selected == 0
    assert len(sender.calls) == 1

    recovered = await process_due_notifications(
        session,
        sender=sender,
        now=now + timedelta(seconds=10),
        base_delay_seconds=10,
    )
    session.refresh(row)
    assert recovered.sent == 1
    assert row.status == "sent"
    assert row.attempts == 2
    assert row.sent_at == now + timedelta(seconds=10)
    assert row.last_error is None
    assert row.receipt == "telegram:77"


@pytest.mark.asyncio
async def test_telegram_429_retry_after_overrides_exponential_delay(
    session: Session,
):
    now = datetime(2026, 7, 27, 15, 0)
    row = enqueue(session, now=now)
    sender = FakeTelegram(
        {
            "ok": False,
            "http_status": 429,
            "description": "Too Many Requests",
            "parameters": {"retry_after": 17},
        }
    )

    result = await process_due_notifications(
        session,
        sender=sender,
        now=now,
        base_delay_seconds=3,
    )
    session.refresh(row)
    assert result.retried == 1
    assert row.next_attempt_at == now + timedelta(seconds=17)
    assert row.last_error == "Too Many Requests"


@pytest.mark.asyncio
async def test_max_attempts_moves_row_to_terminal_failed_state(session: Session):
    now = datetime(2026, 7, 27, 15, 0)
    row = enqueue(session, now=now)
    sender = FakeTelegram(
        RuntimeError("network down"),
        {"ok": False, "error": "still down"},
    )

    first = await process_due_notifications(
        session,
        sender=sender,
        now=now,
        max_attempts=2,
        base_delay_seconds=5,
    )
    assert first.retried == 1
    second = await process_due_notifications(
        session,
        sender=sender,
        now=now + timedelta(seconds=5),
        max_attempts=2,
        base_delay_seconds=5,
    )
    session.refresh(row)

    assert second.failed == 1
    assert row.status == "failed"
    assert row.attempts == 2
    assert row.next_attempt_at is None
    assert row.sent_at is None
    assert row.receipt is None
    assert row.last_error == "still down"

    no_more = await process_due_notifications(
        session,
        sender=FakeTelegram({"ok": True}),
        now=now + timedelta(hours=1),
        max_attempts=2,
    )
    assert no_more.selected == 0


@pytest.mark.asyncio
async def test_aware_now_is_stored_and_compared_as_naive_utc(session: Session):
    aware = datetime(2026, 7, 27, 8, 0, tzinfo=timezone(timedelta(hours=-7)))
    row = enqueue(session, now=aware)
    assert row.next_attempt_at == datetime(2026, 7, 27, 15, 0)

    sender = FakeTelegram({"ok": True, "receipt": "telegram:test-receipt"})
    result = await process_due_notifications(
        session,
        sender=sender,
        now=datetime(2026, 7, 27, 15, 0, tzinfo=timezone.utc),
    )
    session.refresh(row)
    assert result.sent == 1
    assert row.receipt == "telegram:test-receipt"
