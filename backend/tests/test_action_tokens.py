from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.app.services.action_tokens import (
    ActionTokenError,
    issue_action_token,
    verify_action_token,
)


def test_action_token_round_trip_and_scope():
    now = datetime(2026, 7, 28, 8, tzinfo=timezone.utc)
    token = issue_action_token("action-1", secret=b"x" * 48, now=now)
    payload = verify_action_token(
        token,
        expected_action_id="action-1",
        secret=b"x" * 48,
        now=now + timedelta(minutes=1),
    )
    assert payload["action_id"] == "action-1"
    with pytest.raises(ActionTokenError, match="mismatch"):
        verify_action_token(
            token,
            expected_action_id="action-2",
            secret=b"x" * 48,
            now=now,
        )


def test_action_token_rejects_tampering_and_expiry():
    now = datetime(2026, 7, 28, 8, tzinfo=timezone.utc)
    token = issue_action_token(
        "action-1",
        secret=b"x" * 48,
        now=now,
        ttl=timedelta(seconds=30),
    )
    body, signature = token.split(".", 1)
    with pytest.raises(ActionTokenError, match="signature"):
        verify_action_token(
            f"{body[:-1]}A.{signature}",
            secret=b"x" * 48,
            now=now,
        )
    with pytest.raises(ActionTokenError, match="expired"):
        verify_action_token(
            token,
            secret=b"x" * 48,
            now=now + timedelta(seconds=31),
        )
