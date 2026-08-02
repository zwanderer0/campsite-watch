"""Durable, retryable Telegram notification delivery.

Enqueueing only records an intent and can participate in the caller's database
transaction.  The due processor is intended to run with its own short-lived
session; it commits each delivery result so a later worker can recover after a
process restart without suppressing an unsent notification.
"""
from __future__ import annotations

import inspect
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Protocol
from urllib.parse import urlparse

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from backend.app.models.schemas import NotificationOutbox


class TelegramSender(Protocol):
    async def send_message(self, text: str, **kwargs: Any) -> Mapping[str, Any]:
        """Return a Telegram Bot API-shaped response."""


@dataclass(frozen=True, slots=True)
class OutboxProcessResult:
    selected: int = 0
    sent: int = 0
    retried: int = 0
    failed: int = 0


def _db_time(value: datetime | None) -> datetime:
    """Normalize injected clocks to the schema's naive UTC convention."""

    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=None)
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def enqueue_notification(
    session: Session,
    *,
    idempotency_key: str,
    kind: str,
    payload: Mapping[str, Any],
    channel: str = "telegram",
    now: datetime | None = None,
) -> NotificationOutbox:
    """Insert one notification intent, returning the original row on duplicates.

    The function flushes but does not commit.  This lets an opening/release
    transition and its notification intent remain one atomic transaction.
    """

    key = idempotency_key.strip()
    normalized_channel = channel.strip().lower()
    normalized_kind = kind.strip()
    if not key:
        raise ValueError("idempotency_key is required")
    if not normalized_channel:
        raise ValueError("channel is required")
    if not normalized_kind:
        raise ValueError("kind is required")

    existing = session.exec(
        select(NotificationOutbox).where(
            NotificationOutbox.idempotency_key == key
        )
    ).first()
    if existing is not None:
        return existing

    timestamp = _db_time(now)
    row = NotificationOutbox(
        idempotency_key=key,
        channel=normalized_channel,
        kind=normalized_kind,
        payload=dict(payload),
        status="pending",
        attempts=0,
        next_attempt_at=timestamp,
        created_at=timestamp,
        updated_at=timestamp,
    )

    # The unique constraint remains the final authority if two producers race.
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        existing = session.exec(
            select(NotificationOutbox).where(
                NotificationOutbox.idempotency_key == key
            )
        ).first()
        if existing is None:
            raise
        return existing
    return row


def _valid_http_url(value: Any) -> str:
    candidate = str(value or "").strip()
    if not candidate:
        return ""
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return candidate


def telegram_message(
    row: NotificationOutbox,
) -> tuple[str, dict[str, Any]]:
    """Translate an outbox payload into Telegram text and send options."""

    payload = row.payload or {}
    direct_text = str(payload.get("text") or "").strip()
    if direct_text:
        text = direct_text
    else:
        title = str(payload.get("title") or payload.get("subject") or "").strip()
        body = str(payload.get("body") or payload.get("detail") or "").strip()
        text = "\n\n".join(part for part in (title, body) if part)
    if not text:
        text = row.kind.replace("_", " ").strip().upper() or "CAMPSITE WATCH"

    action_url = _valid_http_url(payload.get("action_url"))
    booking_url = _valid_http_url(payload.get("booking_url"))
    button_url = action_url or booking_url
    button_label = str(payload.get("action_label") or "").strip()
    if not button_label:
        button_label = "Open" if action_url else "Book Now"

    kwargs: dict[str, Any] = {
        "disable_preview": bool(payload.get("disable_preview", not button_url)),
    }
    if button_url:
        kwargs["reply_markup"] = {
            "inline_keyboard": [[{"text": button_label[:64], "url": button_url}]]
        }
    parse_mode = str(payload.get("parse_mode") or "").strip()
    if parse_mode:
        kwargs["parse_mode"] = parse_mode
    chat_id = str(payload.get("chat_id") or "").strip()
    if chat_id:
        kwargs["chat_id"] = chat_id
    return text[:4000], kwargs


def _retry_after_seconds(response: Mapping[str, Any]) -> float | None:
    value = response.get("retry_after")
    parameters = response.get("parameters")
    if value is None and isinstance(parameters, Mapping):
        value = parameters.get("retry_after")
    if value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds):
        return None
    return max(0.0, seconds)


def _error_text(response: Mapping[str, Any]) -> str:
    for key in ("description", "error"):
        value = response.get(key)
        if value:
            return str(value)[:2000]
    status = response.get("http_status")
    if status:
        return f"Telegram HTTP {status}"
    return str(dict(response))[:2000]


def _success_receipt(
    row: NotificationOutbox,
    response: Mapping[str, Any],
) -> str:
    explicit = str(response.get("receipt") or "").strip()
    if explicit:
        return explicit
    result = response.get("result")
    if isinstance(result, Mapping) and result.get("message_id") is not None:
        return f"telegram:{result['message_id']}"
    return f"telegram:accepted:{row.id or row.idempotency_key}"


async def _send(
    sender: TelegramSender,
    text: str,
    kwargs: dict[str, Any],
) -> Mapping[str, Any]:
    response = sender.send_message(text, **kwargs)
    if inspect.isawaitable(response):
        response = await response
    if not isinstance(response, Mapping):
        return {
            "ok": False,
            "error": f"invalid Telegram response type: {type(response).__name__}",
        }
    return response


async def process_due_notifications(
    session: Session,
    *,
    sender: TelegramSender | None = None,
    now: datetime | None = None,
    limit: int = 50,
    max_attempts: int = 5,
    base_delay_seconds: float = 30.0,
    max_delay_seconds: float = 3600.0,
) -> OutboxProcessResult:
    """Deliver due Telegram rows and persist each success or retry decision."""

    if limit < 1:
        raise ValueError("limit must be at least 1")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    if base_delay_seconds <= 0:
        raise ValueError("base_delay_seconds must be positive")
    if max_delay_seconds <= 0:
        raise ValueError("max_delay_seconds must be positive")

    if sender is None:
        from backend.app.services.telegram import TelegramClient

        sender = TelegramClient()

    timestamp = _db_time(now)
    due = list(
        session.exec(
            select(NotificationOutbox)
            .where(NotificationOutbox.channel == "telegram")
            .where(NotificationOutbox.status == "pending")
            .where(
                or_(
                    NotificationOutbox.next_attempt_at.is_(None),
                    NotificationOutbox.next_attempt_at <= timestamp,
                )
            )
            .order_by(
                NotificationOutbox.next_attempt_at,
                NotificationOutbox.created_at,
                NotificationOutbox.id,
            )
            .limit(limit)
        ).all()
    )

    sent = 0
    retried = 0
    failed = 0
    for row in due:
        text, kwargs = telegram_message(row)
        try:
            response = await _send(sender, text, kwargs)
        except Exception as exc:  # noqa: BLE001
            response = {"ok": False, "error": str(exc)}

        row.attempts += 1
        row.updated_at = timestamp
        if bool(response.get("ok")):
            row.status = "sent"
            row.sent_at = timestamp
            row.next_attempt_at = None
            row.last_error = None
            row.receipt = _success_receipt(row, response)
            sent += 1
        else:
            row.last_error = _error_text(response)
            row.receipt = None
            if row.attempts >= max_attempts:
                row.status = "failed"
                row.next_attempt_at = None
                failed += 1
            else:
                retry_after = _retry_after_seconds(response)
                if retry_after is None:
                    exponent = min(row.attempts - 1, 30)
                    retry_after = min(
                        max_delay_seconds,
                        base_delay_seconds * (2**exponent),
                    )
                row.status = "pending"
                row.next_attempt_at = timestamp + timedelta(seconds=retry_after)
                retried += 1

        session.add(row)
        session.commit()
        session.refresh(row)

    return OutboxProcessResult(
        selected=len(due),
        sent=sent,
        retried=retried,
        failed=failed,
    )
