"""Human-verification-only compatibility shim.

Older callers import ``get_solver`` and the result type.  The application no
longer contains network integrations for CAPTCHA-solving services: every
challenge is handed to the owner in a monitor-owned browser session.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class CaptchaSolveResult:
    ok: bool = False
    provider: str = "human_handoff"
    captcha_type: str = ""
    token: str = ""
    cookies: dict[str, str] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = (
        "automated CAPTCHA solving is disabled; complete human verification "
        "in the monitor-owned browser session"
    )
    cost_note: str = ""


class CaptchaSolver:
    """Non-solving object retained so legacy imports fail safely."""

    provider = "human_handoff"

    @property
    def configured(self) -> bool:
        return False

    async def solve_aws_waf(self, **_: Any) -> CaptchaSolveResult:
        return CaptchaSolveResult(captcha_type="aws_waf")

    async def solve_recaptcha_v2(self, **_: Any) -> CaptchaSolveResult:
        return CaptchaSolveResult(captcha_type="recaptcha_v2")

    async def solve_hcaptcha(self, **_: Any) -> CaptchaSolveResult:
        return CaptchaSolveResult(captcha_type="hcaptcha")


def get_solver() -> CaptchaSolver:
    return CaptchaSolver()
