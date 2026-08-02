#!/usr/bin/env python3
"""Operator commands for storage maintenance.

Usage:
  db_maintenance.py status            # disk / db-size / retention summary
  db_maintenance.py prune             # run one full maintenance pass now
  db_maintenance.py backup            # write today's consistent snapshot
  db_maintenance.py restore <file>    # restore snapshot (stop the API first)

`restore` verifies the snapshot with PRAGMA quick_check, keeps the previous
database at campsite_watch.db.pre-restore, and never touches `.env` or
browser sessions.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else "status"
    from backend.app.db.session import engine
    from backend.app.services import maintenance

    if command == "status":
        print(json.dumps(maintenance.disk_status(), indent=2))
        return 0
    if command == "prune":
        summary = maintenance.run_maintenance(engine)
        print(json.dumps(summary, indent=2, default=str))
        return 0
    if command == "backup":
        path = maintenance.backup_database(engine)
        print(f"backup: {path or 'already exists for today / not applicable'}")
        return 0
    if command == "restore":
        if len(sys.argv) < 3:
            print("usage: db_maintenance.py restore <backup-file>")
            return 2
        restored = maintenance.restore_database(Path(sys.argv[2]))
        print(f"restored over {restored}; previous kept at {restored}.pre-restore")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
