"""Administrator-managed Drive configuration and per-user search entitlement."""
import html
import os
import re
import tempfile

TEST_VAR = tempfile.mkdtemp(prefix="gst8020-drive-admin-")
os.environ["VAR_DIR"] = TEST_VAR
os.environ["BOOTSTRAP_ADMIN_EMAIL"] = "admin@drive.test"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "DriveAdminPassword1"
for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_OAUTH_REDIRECT_URI",
            "GOOGLE_DRIVE_ROOT_FOLDER_ID"):
    os.environ.pop(key, None)

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.db import SessionLocal
from app.models import User, Setting, GoogleDriveCredential
from app.secrets_store import get_secret, GOOGLE_DRIVE_CLIENT_SECRET
from app import google_drive as drive


def _csrf(page):
    return html.unescape(re.search(
        r'name="csrf_token_value" value="([^"]+)"', page.text).group(1))


def main():
    with TestClient(app) as client:
        token = _csrf(client.get("/login"))
        response = client.post("/login", data={
            "email": "admin@drive.test", "password": "DriveAdminPassword1",
            "csrf_token_value": token, "next": "/admin/google-drive",
        }, follow_redirects=False)
        assert response.status_code == 303

        page = client.get("/admin/google-drive")
        assert page.status_code == 200
        assert "Google Drive controls" in page.text and "User search entitlement" in page.text
        token = _csrf(page)
        saved = client.post("/admin/google-drive/settings", data={
            "csrf_token_value": token,
            "client_id": "1234567890-example.apps.googleusercontent.com",
            "client_secret": "client-secret-for-regression-only",
            "redirect_uri": "https://gst.example.test/gst8020/drive/callback",
            "root_folder_id": "1ia6gX3dnL7nqw_yFF2RSq101bHRhUoOq",
        }, follow_redirects=False)
        assert saved.status_code == 303

        with SessionLocal() as db:
            cfg = drive.configuration(db)
            assert cfg["configured"] is True
            assert cfg["root_folder_id"] == "1ia6gX3dnL7nqw_yFF2RSq101bHRhUoOq"
            assert get_secret(db, GOOGLE_DRIVE_CLIENT_SECRET) == "client-secret-for-regression-only"
            admin = db.scalar(select(User).where(User.email == "admin@drive.test"))
            viewer = User(email="viewer@drive.test", name="Viewer", password_hash="x",
                          role="viewer", drive_search_enabled=True)
            db.add(viewer); db.flush()
            db.add(GoogleDriveCredential(user_id=viewer.id, encrypted_access_token="test"))
            db.commit()
            viewer_id = viewer.id

        controls = client.get("/admin/google-drive")
        token = _csrf(controls)
        disabled = client.post(f"/admin/google-drive/users/{viewer_id}", data={
            "csrf_token_value": token,
        }, follow_redirects=False)
        assert disabled.status_code == 303
        with SessionLocal() as db:
            viewer = db.get(User, viewer_id)
            assert viewer.drive_search_enabled is False
            assert db.get(GoogleDriveCredential, viewer_id) is None

    print("PASS: admin Drive configuration is encrypted and user search access is explicit")


if __name__ == "__main__":
    main()
