"""Once-daily ops + inventory summary → Telegram (cheap, compact).

Uses gpt-4o-mini only when OpenAI is configured; otherwise sends a plain
template summary (zero LLM tokens).
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from sqlmodel import Session, col, select

from backend.app.core.config import get_settings
from backend.app.models.schemas import Alert, Campground, Opening, ScanRun
from backend.app.services import activity_log
from backend.app.services.telegram import get_telegram

logger = logging.getLogger("campsite_watch.daily_digest")


def _plain_digest(session: Session) -> str:
    today = date.today()
    since = datetime.utcnow() - timedelta(hours=26)

    cgs = list(session.exec(select(Campground)).all())
    by_state = Counter((c.connection_state or "unknown") for c in cgs)
    openings = list(
        session.exec(
            select(Opening)
            .where(Opening.is_available == True)  # noqa: E712
            .where(Opening.dismissed == False)  # noqa: E712
        ).all()
    )
    by_park = Counter(o.campground_name for o in openings)
    soon = sorted(openings, key=lambda o: (o.start_date, -(o.rank_score or 0)))[:8]

    scans = list(
        session.exec(
            select(ScanRun)
            .where(ScanRun.started_at >= since)
            .order_by(col(ScanRun.started_at).desc())
            .limit(20)
        ).all()
    )
    alerts_n = len(
        list(
            session.exec(
                select(Alert).where(Alert.created_at >= since).limit(500)
            ).all()
        )
    )

    snap = activity_log.snapshot(limit=30)
    err_logs = [
        str(r.get("message") or "")[:90]
        for r in (snap.get("lines") or [])
        if r.get("level") in {"error", "warn"}
    ][-8:]

    lines = [
        f"🏕️ Campsite Watch daily · {today.isoformat()}",
        f"Parks: {dict(by_state)}",
        f"Open stays matching filters: {len(openings)} across {len(by_park)} parks",
        f"Scans (26h): {len(scans)} · alerts logged: {alerts_n}",
        f"Last scan: {snap.get('last_scan_status')} @ {snap.get('last_scan_finished_at')}",
        "",
        "Top parks by open stays:",
    ]
    for name, n in by_park.most_common(8):
        lines.append(f"  · {name}: {n}")
    lines.append("")
    lines.append("Soonest options:")
    if not soon:
        lines.append("  (none right now)")
    for o in soon:
        lines.append(
            f"  · {o.start_date} {o.campground_name} {o.campsite_name} "
            f"{o.nights}n rank={round(o.rank_score or 0)}"
        )
    if err_logs:
        lines.append("")
        lines.append("Recent warnings/errors:")
        for e in err_logs:
            lines.append(f"  ! {e}")
    lines.append("")
    lines.append("Nothing was booked. Open dashboard for details.")
    return "\n".join(lines)


async def _llm_polish(plain: str) -> str:
    """Optional short rewrite — small max_tokens."""
    s = get_settings()
    if not s.openai_daily_digest:
        return plain
    key = (s.openai_api_key or "").strip()
    if not key:
        return plain
    try:
        async with httpx.AsyncClient(timeout=45) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": s.openai_model or "gpt-4o-mini",
                    "temperature": 0.2,
                    "max_tokens": 450,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "Rewrite this campsite monitor daily report for Telegram. "
                                "Keep all numbers and park names. Max ~25 short lines. "
                                "No booking. No fluff. Use plain text."
                            ),
                        },
                        {"role": "user", "content": plain[:6000]},
                    ],
                },
            )
        data = resp.json()
        if resp.status_code != 200:
            logger.warning("digest llm failed: %s", data)
            return plain
        text = (
            (data.get("choices") or [{}])[0].get("message") or {}
        ).get("content")
        return (text or plain).strip()
    except Exception:  # noqa: BLE001
        logger.exception("digest llm exception")
        return plain


async def run_daily_digest(session: Session) -> dict[str, Any]:
    plain = _plain_digest(session)
    text = await _llm_polish(plain)
    tg = get_telegram()
    sent = {"ok": False}
    if tg.configured:
        sent = await tg.send_message(text[:3900])
    else:
        sent = {"ok": False, "error": "telegram_not_configured"}

    # Always log to activity
    activity_log.append(
        f"daily digest sent ok={sent.get('ok')} chars={len(text)}",
        level="info" if sent.get("ok") else "warn",
    )
    # Persist last digest
    try:
        from backend.app.core.config import DATA_DIR

        path = DATA_DIR / "daily_digest_last.txt"
        path.write_text(text, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    return {
        "ok": bool(sent.get("ok")),
        "telegram": sent,
        "chars": len(text),
        "preview": text[:400],
    }
