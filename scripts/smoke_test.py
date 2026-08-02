#!/usr/bin/env python3
"""Safe end-to-end dashboard preflight.

This deliberately uses a temporary SQLite database and disables all outbound
provider, Telegram, email, and desktop-notification calls.  It verifies the
same API/UI contract used on the NAS without turning a test into a reservation
portal poll or a real phone alert.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="campsite-watch-smoke-") as tmp:
        temp = Path(tmp)
        os.environ.update(
            {
                "DATABASE_URL": f"sqlite:///{temp / 'smoke.db'}",
                "ALERT_LOG_PATH": str(temp / "alerts.jsonl"),
                "MACOS_NOTIFY": "false",
                "TELEGRAM_ENABLED": "false",
                "TELEGRAM_BOT_TOKEN": "",
                "TELEGRAM_CHAT_ID": "",
                "OPENAI_DAILY_DIGEST": "false",
                "ENABLE_NETWORK_POLLING": "false",
                "PERMITTED_POLLING_PROVIDERS": "",
                # Maintenance must never touch the real data dir from a
                # smoke run: no backups of the temp DB, no log rotation.
                "MAINTENANCE_ENABLED": "false",
                "BACKUP_DIR": str(temp / "backups"),
            }
        )

        # Imports happen after the isolated environment is established.
        from fastapi.testclient import TestClient

        from backend.app.core.config import get_settings

        get_settings.cache_clear()
        from backend.app.main import create_app

        app = create_app()
        with TestClient(app) as client:
            health = client.get("/api/health")
            assert health.status_code == 200, health.text
            assert health.json()["db_ok"] is True

            command = client.get("/api/command-center")
            assert command.status_code == 200, command.text
            command_data = command.json()
            assert set(command_data) == {
                "watcher",
                "primary_opening",
                "other_match_count",
                "release_candidate",
                "actions",
                "action_count",
                "private_checks",
                "private_check_count",
                "human_action",
            }
            assert command_data["watcher"]["state"] == "dashboard_only"
            assert command_data["primary_opening"] is None
            assert isinstance(command_data["actions"], list)
            assert command_data["action_count"] == len(command_data["actions"])
            assert isinstance(command_data["private_checks"], list)
            assert command_data["private_check_count"] == len(
                command_data["private_checks"]
            )

            inventory = client.get("/api/inventory/by-park")
            assert inventory.status_code == 200, inventory.text
            assert len(inventory.json()) >= 20

            # With network polling off, Scan now must be a truthful no-op.
            scan = client.post("/api/scan")
            assert scan.status_code == 200, scan.text
            assert scan.json()["status"] == "skipped", scan.json()

            alert = client.post("/api/alerts/test")
            assert alert.status_code == 200, alert.text
            channels = alert.json()["channels"]
            assert any(row["channel"] == "file" and row["success"] for row in channels)
            assert all(row["channel"] not in {"telegram", "macos", "smtp"} for row in channels)

            automation = client.get("/api/automation")
            assert automation.status_code == 200, automation.text

        assert (temp / "alerts.jsonl").exists()
    print("SAFE SMOKE TEST PASSED — temporary DB, no provider polling, no real alerts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
