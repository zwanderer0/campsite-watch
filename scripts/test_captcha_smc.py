#!/usr/bin/env python3
"""Print the San Mateo human-verification handoff; makes no network requests."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.core.config import get_settings


def main() -> int:
    settings = get_settings()
    print("San Mateo monitoring mode: human verification required")
    print("Automated solver configured:", False)
    print("Network polling allowed:", False)
    print("Official page: https://secure.itinio.com/sanmateo/memorial-park")
    print(
        "Complete any challenge yourself in your browser. The dashboard/Telegram records "
        "the handoff; this project does not automate a solve or poll past the gate."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
