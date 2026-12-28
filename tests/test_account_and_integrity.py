"""Account self-service, read-only roles and SQLite integrity controls."""
import datetime as dt
import html
import os
from pathlib import Path
import re
import tempfile

scratch = Path(__file__).resolve().parent / ".tmp"
scratch.mkdir(exist_ok=True)
os.environ["VAR_DIR"] = tempfile.mkdtemp(prefix="gst8020-account-", dir=scratch)
os.environ["BOOTSTRAP_ADMIN_EMAIL"] = "admin@account.test"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "InitialPassword123"

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.auth import hash_password, safe_internal_path
from app.db import engine, SessionLocal
from app.models import User, Run


def csrf(page: str) -> str:
    return html.unescape(re.search(
        r'name="csrf_token_value" value="([^"]+)"', page).group(1))


def login(client, email, password):
    token = csrf(client.get("/login").text)
    return client.post("/login", data={"email": email, "password": password,
        "csrf_token_value": token}, follow_redirects=False), token


def main():
    assert safe_internal_path("https://evil.test", "/safe") == "/safe"
    assert safe_internal_path("//evil.test", "/safe") == "/safe"
    assert safe_internal_path("/gst8020", "/safe") == "/gst8020"
    with TestClient(app) as client:
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1

        signed_in, token = login(client, "admin@account.test", "InitialPassword123")
        assert signed_in.status_code == 303
        page = client.get("/account/password")
        assert page.status_code == 200 and "Change password" in page.text
        changed = client.post("/account/password", data={
            "current_password": "InitialPassword123",
            "new_password": "ReplacementPassword456",
            "confirm_password": "ReplacementPassword456",
            "csrf_token_value": token,
        }, follow_redirects=False)
        assert changed.status_code == 303
        assert client.post("/logout", data={"csrf_token_value": token},
                           follow_redirects=False).status_code == 303
        old_login, _ = login(client, "admin@account.test", "InitialPassword123")
        assert old_login.status_code == 401
        new_login, token = login(client, "admin@account.test", "ReplacementPassword456")
        assert new_login.status_code == 303

        with SessionLocal() as db:
            admin = db.query(User).filter_by(email="admin@account.test").one()
            viewer = User(name="Viewer", email="viewer@account.test",
                          password_hash=hash_password("ViewerPassword123"), role="viewer")
            db.add(viewer); db.flush()
            run = Run(company_name="Oswal", label="Viewer guard", period_month="Aug-26",
                      period_start=dt.date(2026, 8, 1), financial_year="2026-2027",
                      status="draft", created_by_id=admin.id)
            db.add(run); db.commit(); run_id = run.id
        assert client.post("/logout", data={"csrf_token_value": token},
                           follow_redirects=False).status_code == 303
        viewer_login, viewer_token = login(client, "viewer@account.test", "ViewerPassword123")
        assert viewer_login.status_code == 303
        detail = client.get(f"/gst8020/runs/{run_id}")
        assert "Freeze Aug-26" not in detail.text
        denied = client.post(f"/gst8020/runs/{run_id}/freeze",
                             data={"csrf_token_value": viewer_token})
        assert denied.status_code == 403
    print("PASS: password self-service, safe redirects, viewer guard and SQLite constraints")


if __name__ == "__main__":
    main()
