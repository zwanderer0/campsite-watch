"""Owner-facing alert delivery. Never books — notify only."""
from __future__ import annotations

import asyncio
import json
import smtplib
import subprocess
import uuid
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Optional

from sqlmodel import Session, col, select

from backend.app.core.config import get_settings
from backend.app.models.schemas import Alert, AvailabilityEpisode, Opening


def format_alert_body(opening: Opening, detection_time: datetime) -> tuple[str, str]:
    attrs = opening.site_attributes or {}
    subject = (
        f"[Campsite Watch] SITE OPEN · {opening.park_name} / {opening.campground_name} "
        f"{opening.start_date}→{opening.end_date} ({opening.nights}n)"
    )
    lines = [
        "Campsite Watch — availability alert",
        "Owner completes every booking manually. Nothing was reserved.",
        "",
        f"Park:          {opening.park_name}",
        f"Campground:    {opening.campground_name}",
        f"Campsite:      {opening.campsite_name or opening.campsite_id}",
        f"Dates:         {opening.start_date} check-in → {opening.end_date} check-out",
        f"Nights:        {opening.nights}",
        f"Price:         {opening.price_total if opening.price_total is not None else 'n/a'}",
        f"Attributes:    {json.dumps(attrs, default=str)}",
        f"Detection:     {detection_time.isoformat()}Z",
        f"Event:         {opening.event_type}",
        f"Rank score:    {opening.rank_score:.1f}",
        f"Rank reason:   {opening.rank_reason}",
        f"Booking link:  {opening.booking_url}",
        f"Fingerprint:   {opening.fingerprint}",
        "",
        "This is not an automatic reservation.",
    ]
    return subject, "\n".join(lines)


def deliver_alert(
    session: Session,
    opening: Opening,
    recipient: str,
) -> list[Alert]:
    """Send via all configured channels; always write file receipt."""
    settings = get_settings()
    now = datetime.utcnow()
    subject, body = format_alert_body(opening, now)
    payload = {
        "park": opening.park_name,
        "campground": opening.campground_name,
        "campsite": opening.campsite_name or opening.campsite_id,
        "start": opening.start_date.isoformat(),
        "end": opening.end_date.isoformat(),
        "nights": opening.nights,
        "price": opening.price_total,
        "attributes": opening.site_attributes,
        "detection_time": now.isoformat() + "Z",
        "rank_score": opening.rank_score,
        "rank_reason": opening.rank_reason,
        "event_type": opening.event_type,
        "booking_url": opening.booking_url,
        "fingerprint": opening.fingerprint,
    }
    results: list[Alert] = []

    # 1) Always file JSONL (durable local receipt)
    receipt_id = str(uuid.uuid4())
    log_path = Path(settings.alert_log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "receipt_id": receipt_id,
        "ts": now.isoformat() + "Z",
        "recipient": recipient,
        "subject": subject,
        "body": body,
        "payload": payload,
    }
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    file_alert = Alert(
        opening_fingerprint=opening.fingerprint,
        channel="file",
        recipient=recipient,
        subject=subject,
        body=body,
        payload=payload,
        success=True,
        receipt=f"file:{log_path}:{receipt_id}",
    )
    session.add(file_alert)
    results.append(file_alert)

    # 2) macOS notification
    if settings.macos_notify:
        try:
            script = (
                f'display notification {json.dumps(subject[:180])} '
                f'with title "Campsite Watch" subtitle {json.dumps(opening.campground_name)}'
            )
            subprocess.run(
                ["osascript", "-e", script],
                check=False,
                capture_output=True,
                timeout=5,
            )
            mac = Alert(
                opening_fingerprint=opening.fingerprint,
                channel="macos",
                recipient=recipient,
                subject=subject,
                body=body,
                payload=payload,
                success=True,
                receipt=f"macos:{receipt_id}",
            )
            session.add(mac)
            results.append(mac)
        except Exception as exc:  # noqa: BLE001
            mac = Alert(
                opening_fingerprint=opening.fingerprint,
                channel="macos",
                recipient=recipient,
                subject=subject,
                body=body,
                payload=payload,
                success=False,
                error=str(exc),
                receipt=None,
            )
            session.add(mac)
            results.append(mac)

    # 3) SMTP if configured
    if settings.smtp_host and settings.smtp_user:
        try:
            msg = MIMEMultipart()
            msg["From"] = settings.smtp_from or settings.smtp_user
            msg["To"] = recipient
            msg["Subject"] = subject
            msg.attach(MIMEText(body, "plain"))
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
                if settings.smtp_use_tls:
                    smtp.starttls()
                if settings.smtp_password:
                    smtp.login(settings.smtp_user, settings.smtp_password)
                smtp.sendmail(msg["From"], [recipient], msg.as_string())
            mail = Alert(
                opening_fingerprint=opening.fingerprint,
                channel="smtp",
                recipient=recipient,
                subject=subject,
                body=body,
                payload=payload,
                success=True,
                receipt=f"smtp:{receipt_id}",
            )
            session.add(mail)
            results.append(mail)
        except Exception as exc:  # noqa: BLE001
            mail = Alert(
                opening_fingerprint=opening.fingerprint,
                channel="smtp",
                recipient=recipient,
                subject=subject,
                body=body,
                payload=payload,
                success=False,
                error=str(exc),
                receipt=None,
            )
            session.add(mail)
            results.append(mail)

    # 4) Telegram
    results.extend(
        _telegram_channel(
            session,
            fingerprint=opening.fingerprint,
            recipient=recipient,
            subject=subject,
            body=body,
            payload=payload,
            receipt_id=receipt_id,
        )
    )

    session.commit()
    for a in results:
        session.refresh(a)
    return results


def _telegram_channel(
    session: Session,
    *,
    fingerprint: str,
    recipient: str,
    subject: str,
    body: str,
    payload: dict[str, Any],
    receipt_id: str,
) -> list[Alert]:
    settings = get_settings()
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return []
    if settings.telegram_enabled is False:
        return []
    try:
        from concurrent.futures import ThreadPoolExecutor

        from backend.app.services.telegram import get_telegram

        tg = get_telegram()
        text = f"{subject}\n\n{body}"[:4000]
        booking_url = str(payload.get("booking_url") or "")
        reply_markup = None
        if booking_url.startswith(("https://", "http://")):
            reply_markup = {
                "inline_keyboard": [[{"text": "Book Now", "url": booking_url}]],
            }
        # NEVER schedule a coroutine on the running loop and then block waiting
        # for it (deadlock → 30s timeout per alert, freezes UI). Always use
        # the sync HTTP client on a worker thread.
        with ThreadPoolExecutor(max_workers=1) as pool:
            data = pool.submit(
                tg.send_message_sync,
                text,
                disable_preview=False,
                reply_markup=reply_markup,
            ).result(timeout=15)
        ok = bool(data.get("ok"))
        mid = None
        if ok and isinstance(data.get("result"), dict):
            mid = data["result"].get("message_id")
        row = Alert(
            opening_fingerprint=fingerprint,
            channel="telegram",
            recipient=str(settings.telegram_chat_id),
            subject=subject,
            body=body,
            payload={
                **payload,
                "telegram_response_ok": ok,
                "telegram_http_status": data.get("http_status"),
                "telegram_retry_after": data.get("retry_after"),
            },
            success=ok,
            error=None if ok else str(data.get("description") or data.get("error") or data),
            receipt=f"telegram:{mid or receipt_id}" if ok else None,
        )
        session.add(row)
        if not ok:
            _enqueue_telegram_retry(
                session,
                fingerprint=fingerprint,
                subject=subject,
                body=body,
                payload=payload,
            )
        return [row]
    except Exception as exc:  # noqa: BLE001
        row = Alert(
            opening_fingerprint=fingerprint,
            channel="telegram",
            recipient=str(settings.telegram_chat_id or recipient),
            subject=subject,
            body=body,
            payload=payload,
            success=False,
            error=str(exc),
        )
        session.add(row)
        _enqueue_telegram_retry(
            session,
            fingerprint=fingerprint,
            subject=subject,
            body=body,
            payload=payload,
        )
        return [row]


def _enqueue_telegram_retry(
    session: Session,
    *,
    fingerprint: str,
    subject: str,
    body: str,
    payload: dict[str, Any],
) -> None:
    """Persist a retry intent so one transient Telegram failure is not final."""
    try:
        from backend.app.services.notification_outbox import enqueue_notification

        episode = session.exec(
            select(AvailabilityEpisode)
            .where(AvailabilityEpisode.opening_fingerprint == fingerprint)
            .order_by(col(AvailabilityEpisode.episode_number).desc())
        ).first()
        episode_key = (
            f"episode:{episode.episode_number}"
            if episode
            else str(payload.get("kind") or payload.get("event_type") or "system")
        )
        action_url = str(
            payload.get("action_url") or payload.get("booking_url") or ""
        )
        enqueue_notification(
            session,
            idempotency_key=f"telegram:{fingerprint}:{episode_key}",
            channel="telegram",
            kind=str(payload.get("kind") or "site_open"),
            payload={
                "title": subject,
                "body": body,
                "action_url": action_url,
                "action_label": (
                    "Book Now" if payload.get("booking_url") else "Open"
                ),
                "disable_preview": False,
            },
        )
    except Exception:  # noqa: BLE001
        # The primary Alert row still records the failure. Avoid masking it if
        # a schema upgrade has not completed yet.
        return


def send_test_alert(session: Session, recipient: str) -> list[Alert]:
    """Confirmed test receipt for owner-facing channel setup."""
    now = datetime.utcnow()
    dummy = Opening(
        fingerprint=f"test|{now.isoformat()}",
        provider="system",
        campground_external_id="test",
        park_name="Campsite Watch",
        campground_name="Test Channel",
        campsite_id="test-0",
        campsite_name="Smoke test site",
        start_date=now.date(),
        end_date=now.date(),
        nights=0,
        price_total=0,
        site_attributes={"test": True, "not_inventory": True},
        booking_url="https://gooutsideandplay.org/",
        rank_score=0,
        rank_reason="test receipt — not a real opening",
        event_type="test",
        is_available=False,
        alerted=True,
        alerted_at=now,
        live_verified=False,
        data_source="system_test_only",
    )
    # Do not persist dummy opening as real inventory
    return deliver_alert(session, dummy, recipient)


def deliver_system_alert(
    session: Session,
    *,
    recipient: str,
    subject: str,
    body: str,
    kind: str,
    payload: Optional[dict[str, Any]] = None,
) -> list[Alert]:
    """Operational alerts (connection down/recovered). Not inventory openings."""
    settings = get_settings()
    now = datetime.utcnow()
    receipt_id = str(uuid.uuid4())
    payload = payload or {}
    payload = {**payload, "kind": kind, "not_inventory": True}
    log_path = Path(settings.alert_log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "receipt_id": receipt_id,
        "ts": now.isoformat() + "Z",
        "recipient": recipient,
        "subject": subject,
        "body": body,
        "payload": payload,
    }
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")

    results: list[Alert] = []
    file_alert = Alert(
        opening_fingerprint=f"system|{kind}|{receipt_id}",
        channel="file",
        recipient=recipient,
        subject=subject,
        body=body,
        payload=payload,
        success=True,
        receipt=f"file:{log_path}:{receipt_id}",
    )
    session.add(file_alert)
    results.append(file_alert)

    if settings.macos_notify:
        try:
            script = (
                f'display notification {json.dumps(subject[:180])} '
                f'with title "Campsite Watch" subtitle {json.dumps(kind)}'
            )
            subprocess.run(
                ["osascript", "-e", script],
                check=False,
                capture_output=True,
                timeout=5,
            )
            mac = Alert(
                opening_fingerprint=f"system|{kind}|{receipt_id}",
                channel="macos",
                recipient=recipient,
                subject=subject,
                body=body,
                payload=payload,
                success=True,
                receipt=f"macos:{receipt_id}",
            )
            session.add(mac)
            results.append(mac)
        except Exception as exc:  # noqa: BLE001
            mac = Alert(
                opening_fingerprint=f"system|{kind}|{receipt_id}",
                channel="macos",
                recipient=recipient,
                subject=subject,
                body=body,
                payload=payload,
                success=False,
                error=str(exc),
            )
            session.add(mac)
            results.append(mac)

    if settings.smtp_host and settings.smtp_user:
        try:
            msg = MIMEMultipart()
            msg["From"] = settings.smtp_from or settings.smtp_user
            msg["To"] = recipient
            msg["Subject"] = subject
            msg.attach(MIMEText(body, "plain"))
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
                if settings.smtp_use_tls:
                    smtp.starttls()
                if settings.smtp_password:
                    smtp.login(settings.smtp_user, settings.smtp_password)
                smtp.sendmail(msg["From"], [recipient], msg.as_string())
            mail = Alert(
                opening_fingerprint=f"system|{kind}|{receipt_id}",
                channel="smtp",
                recipient=recipient,
                subject=subject,
                body=body,
                payload=payload,
                success=True,
                receipt=f"smtp:{receipt_id}",
            )
            session.add(mail)
            results.append(mail)
        except Exception as exc:  # noqa: BLE001
            mail = Alert(
                opening_fingerprint=f"system|{kind}|{receipt_id}",
                channel="smtp",
                recipient=recipient,
                subject=subject,
                body=body,
                payload=payload,
                success=False,
                error=str(exc),
            )
            session.add(mail)
            results.append(mail)

    results.extend(
        _telegram_channel(
            session,
            fingerprint=f"system|{kind}|{receipt_id}",
            recipient=recipient,
            subject=subject,
            body=body,
            payload=payload,
            receipt_id=receipt_id,
        )
    )

    session.commit()
    for a in results:
        session.refresh(a)
    return results
