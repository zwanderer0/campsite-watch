#!/usr/bin/env python3
"""One-shot monitor scan (no long-running server)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.db.session import init_db, session_scope
from backend.app.services.scan_coordinator import run_coordinated_scan


async def main() -> None:
    init_db()
    provider = sys.argv[1] if len(sys.argv) > 1 else None
    with session_scope() as session:
        run = await run_coordinated_scan(session, only_provider=provider, force=True)
        if run is None:
            raise SystemExit("A scan is already running in this process; try again shortly.")
        print(
            json.dumps(
                {
                    "status": run.status,
                    "scanned": run.campgrounds_scanned,
                    "openings": run.openings_found,
                    "alerts": run.alerts_sent,
                    "errors": run.errors,
                    "notes": run.notes,
                },
                indent=2,
                default=str,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
