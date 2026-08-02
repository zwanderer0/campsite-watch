"""Natural-language campsite search over *live inventory already in our DB*.

Token-efficient: we never dump full grids. We pass a compact ranked/soonest
snapshot + prefs + connection health. OpenAI only ranks/explains — it does not
book. Model default: gpt-4o-mini.
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Optional

import httpx
from sqlmodel import Session, col, select

from backend.app.core.config import get_settings
from backend.app.models.schemas import Campground, Preferences, ScanRun
from backend.app.services import activity_log
from backend.app.services.monitor import opening_to_out, top_openings

logger = logging.getLogger("campsite_watch.nl_chat")

SYSTEM = """You are Campsite Watch assistant for a Bay Area camper (Mountain View 94041).
You ONLY recommend from the LIVE inventory snapshot provided. Never invent sites.
Never book, hold, or add to cart — only suggest and give booking URLs from the data.
Prefer near-term dates, Saturday nights, redwoods/shade when asked, drive ≤ prefs max.
Be concise: top 3–7 options with park, site, dates, nights, drive min, rank, why, and Book link.
If inventory is empty for the query, say so and suggest filters/date flexibility.
If asked about system health, use the ops snippet. Units: minutes drive from Mountain View.
"""


def openai_configured() -> bool:
    s = get_settings()
    return bool((s.openai_api_key or "").strip())


def _compact_opening(o: dict[str, Any]) -> str:
    return (
        f"{o.get('campground_name')}|{o.get('campsite_name')}|{o.get('start_date')}→{o.get('end_date')}|"
        f"{o.get('nights')}n|drive={o.get('drive_minutes_from_94041')}m|"
        f"rank={round(float(o.get('rank_score') or 0))}|"
        f"access={o.get('access') or '?'}|"
        f"url={o.get('booking_url') or ''}"
    )


def build_inventory_context(session: Session, *, limit_soonest: int = 35, limit_rank: int = 20) -> str:
    """Compact text context for the model (keeps tokens low)."""
    prefs = session.get(Preferences, 1)
    lines: list[str] = []
    today = date.today().isoformat()
    lines.append(f"today={today} origin=Mountain View 94041")
    if prefs:
        lines.append(
            f"prefs: drive≤{prefs.max_drive_minutes}m adults={prefs.adults} tent={prefs.equipment} "
            f"1n/2n/3n={prefs.monitor_1_night}/{prefs.monitor_2_night}/{prefs.monitor_3_night} "
            f"group_ok={not prefs.exclude_group} redwoods={getattr(prefs,'prefer_redwoods',True)} "
            f"fire={prefs.prefer_fire_ring} sat={prefs.prefer_saturday_night}"
        )

    soonest = top_openings(session, limit=limit_soonest, sort="soonest")
    ranked = top_openings(session, limit=limit_rank, sort="rank")
    lines.append(f"OPENINGS_SOONEST ({len(soonest)}):")
    for op in soonest:
        lines.append(_compact_opening(opening_to_out(session, op)))
    lines.append(f"OPENINGS_RANKED ({len(ranked)}):")
    for op in ranked:
        lines.append(_compact_opening(opening_to_out(session, op)))

    cgs = session.exec(select(Campground).order_by(Campground.campground_name)).all()
    lines.append("PARKS:")
    for cg in cgs:
        lines.append(
            f"{cg.campground_name}|{cg.provider}|{cg.connection_state}|"
            f"scan={cg.last_scan_status}|drive={cg.drive_minutes_from_94041}m|"
            f"err={(cg.last_error or '')[:40]}"
        )

    snap = activity_log.snapshot(limit=12)
    lines.append(
        f"SCAN: in_progress={snap.get('scan_in_progress')} "
        f"last={snap.get('last_scan_finished_at')} status={snap.get('last_scan_status')}"
    )
    for row in snap.get("lines") or []:
        msg = str(row.get("message") or "")[:100]
        if msg:
            lines.append(f"log:{msg}")

    last = session.exec(select(ScanRun).order_by(col(ScanRun.started_at).desc()).limit(1)).first()
    if last:
        lines.append(
            f"last_scan_run: status={last.status} scanned={last.campgrounds_scanned} "
            f"openings={last.openings_found} alerts={last.alerts_sent} "
            f"errors={len(last.errors or [])}"
        )
    return "\n".join(lines)


async def chat(
    session: Session,
    message: str,
    *,
    history: Optional[list[dict[str, str]]] = None,
) -> dict[str, Any]:
    """Answer a natural-language query using compact live inventory context."""
    settings = get_settings()
    key = (settings.openai_api_key or "").strip()
    if not key:
        return {
            "ok": False,
            "error": "OPENAI_API_KEY not configured",
            "reply": "OpenAI is not configured. Add OPENAI_API_KEY to .env.",
        }

    message = (message or "").strip()
    if not message:
        return {"ok": False, "error": "empty_message", "reply": "Ask something about campsites."}

    context = build_inventory_context(session)
    # Bound context size (~4–6k chars is plenty for mini)
    if len(context) > 12000:
        context = context[:12000] + "\n…truncated"

    messages: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "system",
            "content": f"LIVE_INVENTORY_SNAPSHOT (authoritative):\n{context}",
        },
    ]
    # Keep short history only (token thrift)
    for turn in (history or [])[-4:]:
        role = turn.get("role") or "user"
        content = (turn.get("content") or "")[:800]
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": message[:1500]})

    model = settings.openai_model or "gpt-4o-mini"
    max_tokens = int(settings.openai_max_completion_tokens or 700)

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": messages,
                    "temperature": 0.3,
                    "max_tokens": max_tokens,
                },
            )
        data = resp.json()
        if resp.status_code != 200:
            err = data.get("error", {}).get("message") or data.get("error") or resp.text[:300]
            logger.warning("openai chat failed: %s", err)
            return {"ok": False, "error": str(err), "reply": f"OpenAI error: {err}"}

        choice = (data.get("choices") or [{}])[0]
        reply = (choice.get("message") or {}).get("content") or "(empty reply)"
        usage = data.get("usage") or {}
        return {
            "ok": True,
            "reply": reply.strip(),
            "model": model,
            "usage": {
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
            },
            "inventory_lines": context.count("\n") + 1,
            "generated_at": datetime.utcnow().isoformat() + "Z",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("nl chat failed")
        return {"ok": False, "error": str(exc), "reply": f"Chat failed: {exc}"}
