from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.models.schemas import Alert
from backend.app.services.alerting import send_test_alert


def test_test_alert_writes_receipt(tmp_path, monkeypatch):
    db = tmp_path / "a.db"
    log = tmp_path / "alerts.jsonl"
    engine = create_engine(f"sqlite:///{db}")
    SQLModel.metadata.create_all(engine)

    from backend.app.core import config

    monkeypatch.setenv("MACOS_NOTIFY", "false")
    settings = config.get_settings()
    original = {
        "alert_log_path": settings.alert_log_path,
        "macos_notify": settings.macos_notify,
        "smtp_host": settings.smtp_host,
        "telegram_enabled": settings.telegram_enabled,
    }
    object.__setattr__(settings, "alert_log_path", str(log))
    object.__setattr__(settings, "macos_notify", False)
    object.__setattr__(settings, "smtp_host", "")
    object.__setattr__(settings, "telegram_enabled", False)

    try:
        with Session(engine) as session:
            results = send_test_alert(session, "owner@example.com")
            assert any(r.success and r.channel == "file" for r in results)
            rows = session.exec(select(Alert)).all()
            assert len(rows) >= 1
            assert all(row.channel != "telegram" for row in rows)
    finally:
        for name, value in original.items():
            object.__setattr__(settings, name, value)
    assert log.exists()
    assert "Campsite Watch" in log.read_text()
