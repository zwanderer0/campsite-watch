from __future__ import annotations

import pytest

from backend.app.core.config import get_settings
from backend.app.services import daily_digest


@pytest.mark.asyncio
async def test_llm_polish_respects_disabled_flag_even_with_key(monkeypatch):
    settings = get_settings()
    original_flag = settings.openai_daily_digest
    original_key = settings.openai_api_key
    settings.openai_daily_digest = False
    settings.openai_api_key = "configured-but-must-not-be-used"

    class NoNetworkClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("disabled digest must not create an HTTP client")

    monkeypatch.setattr(daily_digest.httpx, "AsyncClient", NoNetworkClient)
    try:
        assert await daily_digest._llm_polish("plain report") == "plain report"
    finally:
        settings.openai_daily_digest = original_flag
        settings.openai_api_key = original_key
