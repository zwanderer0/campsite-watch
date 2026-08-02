"""Ring-buffer activity log for the dashboard terminal."""
from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from backend.app.core.config import DATA_DIR

_LOCK = threading.Lock()
_LINES: deque[dict[str, Any]] = deque(maxlen=500)
_STATE: dict[str, Any] = {
    "scan_in_progress": False,
    "current_park": None,
    "current_index": 0,
    "current_total": 0,
    "active_parks": [],  # multi-provider parallel
    "last_heartbeat_at": None,
    "last_scan_finished_at": None,
    "last_scan_status": None,
    "mode": None,  # e.g. "parallel_by_provider"
}
_LOG_PATH = DATA_DIR / "activity.jsonl"


def _ts() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def append(
    message: str,
    *,
    level: str = "info",
    park: Optional[str] = None,
    provider: Optional[str] = None,
) -> None:
    row = {
        "ts": _ts(),
        "level": level,
        "message": message,
        "park": park,
        "provider": provider,
    }
    with _LOCK:
        _LINES.append(row)
        _STATE["last_heartbeat_at"] = row["ts"]
        try:
            _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with _LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        except Exception:
            pass


def heartbeat(message: str, *, park: Optional[str] = None, provider: Optional[str] = None) -> None:
    """Progress ping so UI knows a long park (Portola multi-grid) is still alive."""
    append(f"  … {message}", level="info", park=park, provider=provider)


def set_scan_progress(
    *,
    in_progress: bool,
    park: Optional[str] = None,
    index: int = 0,
    total: int = 0,
    status: Optional[str] = None,
    mode: Optional[str] = None,
    active_parks: Optional[list[str]] = None,
) -> None:
    with _LOCK:
        _STATE["scan_in_progress"] = in_progress
        _STATE["current_park"] = park
        _STATE["current_index"] = index
        _STATE["current_total"] = total
        if mode is not None:
            _STATE["mode"] = mode
        if active_parks is not None:
            _STATE["active_parks"] = list(active_parks)
        if in_progress:
            _STATE["last_heartbeat_at"] = _ts()
        if not in_progress:
            _STATE["last_scan_finished_at"] = _ts()
            _STATE["active_parks"] = []
            _STATE["current_park"] = None
            if status:
                _STATE["last_scan_status"] = status


def mark_park_active(park: str) -> None:
    with _LOCK:
        active = list(_STATE.get("active_parks") or [])
        if park not in active:
            active.append(park)
        _STATE["active_parks"] = active
        _STATE["current_park"] = park
        _STATE["last_heartbeat_at"] = _ts()


def mark_park_done(park: str, *, index: Optional[int] = None) -> None:
    with _LOCK:
        active = [p for p in (_STATE.get("active_parks") or []) if p != park]
        _STATE["active_parks"] = active
        _STATE["current_park"] = active[-1] if active else park
        if index is not None:
            _STATE["current_index"] = index
        _STATE["last_heartbeat_at"] = _ts()


def snapshot(limit: int = 100) -> dict[str, Any]:
    with _LOCK:
        lines = list(_LINES)[-limit:]
        state = dict(_STATE)
        active = list(state.get("active_parks") or [])
    return {
        "scan_in_progress": state["scan_in_progress"],
        "current_park": state["current_park"],
        "current_index": state["current_index"],
        "current_total": state["current_total"],
        "active_parks": active,
        "last_heartbeat_at": state.get("last_heartbeat_at"),
        "last_scan_finished_at": state["last_scan_finished_at"],
        "last_scan_status": state["last_scan_status"],
        "mode": state.get("mode"),
        "lines": lines,
    }
