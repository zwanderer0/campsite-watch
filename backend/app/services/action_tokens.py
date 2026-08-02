"""Short-lived signed tokens for private human-action links."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from backend.app.core.config import DATA_DIR

_SECRET_PATH = DATA_DIR / "browser_sessions" / ".human_action_secret"


class ActionTokenError(ValueError):
    pass


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + padding)
    except Exception as exc:  # noqa: BLE001
        raise ActionTokenError("invalid token encoding") from exc


def _utc(value: Optional[datetime] = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def get_or_create_action_secret(path: Optional[Path] = None) -> bytes:
    """Load a stable local secret without placing it in source or API output."""
    target = path or _SECRET_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        value = target.read_bytes().strip()
        if len(value) >= 32:
            return value
    value = secrets.token_bytes(48)
    target.write_bytes(value)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return value


def issue_action_token(
    action_id: str,
    *,
    secret: Optional[bytes] = None,
    now: Optional[datetime] = None,
    ttl: timedelta = timedelta(minutes=15),
) -> str:
    if not action_id:
        raise ValueError("action_id is required")
    if ttl <= timedelta(0):
        raise ValueError("ttl must be positive")
    issued = _utc(now)
    payload = {
        "action_id": action_id,
        "iat": int(issued.timestamp()),
        "exp": int((issued + ttl).timestamp()),
        "nonce": secrets.token_urlsafe(9),
    }
    body = _b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    key = secret or get_or_create_action_secret()
    signature = _b64encode(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{signature}"


def verify_action_token(
    token: str,
    *,
    expected_action_id: Optional[str] = None,
    secret: Optional[bytes] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    try:
        body, supplied = token.split(".", 1)
    except ValueError as exc:
        raise ActionTokenError("invalid token format") from exc
    key = secret or get_or_create_action_secret()
    expected = _b64encode(
        hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(expected, supplied):
        raise ActionTokenError("invalid token signature")
    try:
        payload = json.loads(_b64decode(body))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ActionTokenError("invalid token payload") from exc
    action_id = str(payload.get("action_id") or "")
    if not action_id:
        raise ActionTokenError("token has no action id")
    if expected_action_id and not hmac.compare_digest(
        action_id, expected_action_id
    ):
        raise ActionTokenError("token action mismatch")
    current = int(_utc(now).timestamp())
    if current > int(payload.get("exp") or 0):
        raise ActionTokenError("token expired")
    if int(payload.get("iat") or 0) > current + 60:
        raise ActionTokenError("token issued in the future")
    return payload
