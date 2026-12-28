"""Exercise administrator backup, chunk upload, restore, and recovery point."""
import html
import base64
import os
import re
import tempfile

os.environ["VAR_DIR"] = tempfile.mkdtemp(prefix="gst-backup-workflow-")
os.environ["BOOTSTRAP_ADMIN_EMAIL"] = "admin@backup.test"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "BackupTestPassword123"

from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app.db import SessionLocal
from app.models import BackupTransfer, Run, User


def csrf(page):
    return html.unescape(re.search(r'name="csrf_token_value" value="([^"]+)"', page).group(1))


def main():
    with TestClient(app) as client:
        assert client.get("/admin/backup", follow_redirects=False).status_code == 303
        token = csrf(client.get("/login").text)
        assert client.post("/login", data={"email": "admin@backup.test", "password": "BackupTestPassword123",
            "csrf_token_value": token}, follow_redirects=False).status_code == 303
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == "admin@backup.test"))
            db.add(Run(label="Snapshot", company_name="Test", period_month="Jul-26",
                financial_year="2026-2027", status="frozen", created_by_id=user.id,
                notes=base64.b64encode(os.urandom(5_000_000)).decode())); db.commit()
        assert client.get("/admin/backup").status_code == 200
        assert client.post("/admin/backup/download", data={"csrf_token_value": token, "password": "bad"}).status_code == 403
        backup = client.post("/admin/backup/download", data={"csrf_token_value": token,
            "password": "BackupTestPassword123"})
        assert backup.status_code == 200 and backup.content.startswith(b"GST8020-BACKUP-1")
        assert len(backup.content) > 4_500_000  # larger than a Vercel request
        with SessionLocal() as db:
            db.scalar(select(Run)).label = "Changed"; db.commit()
        bad = client.post("/admin/backup/start", data={"csrf_token_value": token}).json()["token"]
        assert client.post("/admin/backup/chunk", data={"csrf_token_value": token, "token": bad, "offset": 0},
            files={"chunk": ("chunk", b"not a backup")}).status_code == 200
        assert client.post("/admin/backup/restore", data={"csrf_token_value": token, "token": bad,
            "password": "BackupTestPassword123", "confirmation": "RESTORE"}).status_code == 400
        with SessionLocal() as db:
            assert db.scalar(select(Run.label)) == "Changed"
        upload = client.post("/admin/backup/start", data={"csrf_token_value": token}).json()["token"]
        assert client.post("/admin/backup/chunk", data={"csrf_token_value": token, "token": upload, "offset": "1"},
            files={"chunk": ("chunk", backup.content)}).status_code == 400
        for offset in range(0, len(backup.content), 1_048_576):
            content = backup.content[offset:offset + 1_048_576]
            assert client.post("/admin/backup/chunk", data={"csrf_token_value": token, "token": upload, "offset": offset},
                files={"chunk": ("chunk", content)}).status_code == 200
        assert client.post("/admin/backup/restore", data={"csrf_token_value": token, "token": upload,
            "password": "BackupTestPassword123", "confirmation": "RESTORE"}).status_code == 200
        with SessionLocal() as db:
            assert db.scalar(select(Run.label)) == "Snapshot"
            recovery = db.scalar(select(BackupTransfer).where(BackupTransfer.kind == "recovery"))
            assert recovery and recovery.content
        assert client.get("/admin/backup", follow_redirects=False).status_code == 303
        token = csrf(client.get("/login").text)
        assert client.post("/login", data={"email": "admin@backup.test", "password": "BackupTestPassword123",
            "csrf_token_value": token}, follow_redirects=False).status_code == 303
        saved = client.post(f"/admin/backup/recovery/{recovery.token}", data={"csrf_token_value": token,
            "password": "BackupTestPassword123"})
        assert saved.status_code == 200 and saved.content.startswith(b"GST8020-BACKUP-1")
    print("PASS: admin download, chunk upload, restore and pre-restore recovery")


if __name__ == "__main__":
    main()
