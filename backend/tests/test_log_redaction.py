from __future__ import annotations

import logging

from backend.app.main import _SecretRedactionFilter


def test_log_filter_redacts_telegram_url_and_bearer_secret():
    record = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=(
            "GET https://api.telegram.org/"
            "bot123456789:fake_TOKEN-value/getUpdates "
            "Authorization: Bearer fake-api-secret"
        ),
        args=(),
        exc_info=None,
    )

    assert _SecretRedactionFilter().filter(record) is True
    rendered = record.getMessage()
    assert "fake_TOKEN-value" not in rendered
    assert "fake-api-secret" not in rendered
    assert "bot<redacted>/getUpdates" in rendered
    assert "Bearer <redacted>" in rendered
