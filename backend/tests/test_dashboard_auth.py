"""Dashboard auth: locked when a password is set, unchanged when not."""
import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import get_settings
from backend.app.services.dashboard_auth import mint_token, verify_token


@pytest.fixture()
def client_factory(tmp_path, monkeypatch):
    def make(password: str = ""):
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/auth.db")
        monkeypatch.setenv("ALERT_LOG_PATH", str(tmp_path / "alerts.jsonl"))
        monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backups"))
        monkeypatch.setenv("MAINTENANCE_ENABLED", "false")
        monkeypatch.setenv("MACOS_NOTIFY", "false")
        monkeypatch.setenv("TELEGRAM_ENABLED", "false")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "")
        monkeypatch.setenv("OPENAI_DAILY_DIGEST", "false")
        monkeypatch.setenv("ENABLE_NETWORK_POLLING", "false")
        monkeypatch.setenv("PERMITTED_POLLING_PROVIDERS", "")
        monkeypatch.setenv("DASHBOARD_PASSWORD", password)
        get_settings.cache_clear()
        from backend.app.main import create_app

        return TestClient(create_app())

    yield make
    get_settings.cache_clear()


def test_no_password_keeps_everything_open(client_factory):
    with client_factory("") as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/").status_code == 200


def test_password_locks_api_and_ui_but_not_ping(client_factory):
    with client_factory("hunter2!") as client:
        assert client.get("/api/health").status_code == 401
        assert client.post("/api/scan").status_code == 401
        page = client.get("/")
        assert page.status_code == 401
        assert "Dashboard password" in page.text
        assert client.get("/api/ping").status_code == 200


def test_login_flow_sets_cookie_and_unlocks(client_factory):
    with client_factory("hunter2!") as client:
        wrong = client.post("/api/auth/login", data={"password": "nope"})
        assert wrong.status_code == 401
        assert "Wrong password" in wrong.text

        ok = client.post(
            "/api/auth/login",
            data={"password": "hunter2!"},
            follow_redirects=False,
        )
        assert ok.status_code == 303
        assert "cw_auth" in ok.cookies
        assert client.get("/api/health").status_code == 200
        assert client.get("/").status_code == 200


def test_token_expiry_and_password_rotation():
    token = mint_token("pw-one", days=1, now=1_000_000.0)
    assert verify_token(token, "pw-one", now=1_000_000.0 + 3600)
    # Expired token is rejected.
    assert not verify_token(token, "pw-one", now=1_000_000.0 + 2 * 86400)
    # Changing the password invalidates old cookies immediately.
    assert not verify_token(token, "pw-two", now=1_000_000.0 + 3600)
    assert not verify_token("garbage", "pw-one")


def test_login_lockout_after_repeated_failures(client_factory):
    from backend.app.services import dashboard_auth

    dashboard_auth.reset_login_throttle()
    try:
        with client_factory("hunter2!") as client:
            for _ in range(dashboard_auth.MAX_FAILURES - 1):
                assert (
                    client.post(
                        "/api/auth/login", data={"password": "wrong"}
                    ).status_code
                    == 401
                )
            # The attempt that trips the limit and every one after it are 429.
            assert (
                client.post(
                    "/api/auth/login", data={"password": "wrong"}
                ).status_code
                == 429
            )
            # Even the CORRECT password is refused while locked out.
            assert (
                client.post(
                    "/api/auth/login", data={"password": "hunter2!"}
                ).status_code
                == 429
            )
    finally:
        dashboard_auth.reset_login_throttle()


def test_successful_login_clears_failure_counter(client_factory):
    from backend.app.services import dashboard_auth

    dashboard_auth.reset_login_throttle()
    try:
        with client_factory("hunter2!") as client:
            client.post("/api/auth/login", data={"password": "wrong"})
            client.post("/api/auth/login", data={"password": "wrong"})
            ok = client.post(
                "/api/auth/login",
                data={"password": "hunter2!"},
                follow_redirects=False,
            )
            assert ok.status_code == 303
            assert dashboard_auth.login_locked_out() is False
    finally:
        dashboard_auth.reset_login_throttle()


def test_bookmarkable_key_link_logs_in_and_strips_the_key(client_factory):
    from backend.app.services import dashboard_auth

    dashboard_auth.reset_login_throttle()
    try:
        with client_factory("hunter2!") as client:
            # Wrong key still gets the login page, never a session.
            assert client.get("/?k=nope", follow_redirects=False).status_code == 401

            r = client.get("/?k=hunter2!", follow_redirects=False)
            assert r.status_code == 303
            # Redirects to the clean path so the key leaves the address bar.
            assert r.headers["location"] == "/"
            assert "cw_auth" in r.cookies
            # The minted cookie works for subsequent requests.
            assert client.get("/api/health").status_code == 200

        # Other query params survive the redirect (live-view links carry them).
        with client_factory("hunter2!") as client:
            r = client.get(
                "/vnc/vnc.html?k=hunter2!&autoconnect=1", follow_redirects=False
            )
            assert r.status_code == 303
            assert r.headers["location"] == "/vnc/vnc.html?autoconnect=1"
    finally:
        dashboard_auth.reset_login_throttle()


def test_key_link_redirect_preserves_slashes_in_values(client_factory):
    """noVNC needs path=vnc/websockify; percent-encoding the slash breaks it."""
    from backend.app.services import dashboard_auth

    dashboard_auth.reset_login_throttle()
    try:
        with client_factory("hunter2!") as client:
            r = client.get(
                "/vnc/vnc.html?k=hunter2!&path=vnc/websockify&autoconnect=1",
                follow_redirects=False,
            )
            assert r.status_code == 303
            assert "path=vnc/websockify" in r.headers["location"]
            assert "%2F" not in r.headers["location"]
    finally:
        dashboard_auth.reset_login_throttle()
