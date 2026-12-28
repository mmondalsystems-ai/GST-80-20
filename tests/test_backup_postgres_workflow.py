"""End-to-end backup test in a disposable schema of the Neon preview database."""
import html
import os
import re
import tempfile
import uuid
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def main():
    base = make_url(os.environ["TEST_DATABASE_URL"])
    engine = create_engine(base)
    schema = "gst_backup_test_" + uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        os.environ.update(VERCEL="1", VAR_DIR=tempfile.mkdtemp(prefix="gst-pg-backup-"),
            DATABASE_URL=base.update_query_dict({"options": f"-csearch_path={schema}"}).render_as_string(hide_password=False),
            SECRET_KEY="test-key-for-postgres-workflow-1234567890", SESSION_HTTPS_ONLY="1",
            BOOTSTRAP_ADMIN_EMAIL="admin@preview-test.invalid", BOOTSTRAP_ADMIN_PASSWORD="PostgresTestPassword123")
        from fastapi.testclient import TestClient
        from sqlalchemy import select
        from app.main import app, initialize_database, _cloud_login_claim
        from app.db import SessionLocal, engine as app_engine
        from app.models import User, Run, BackupTransfer
        initialize_database()
        with SessionLocal() as db:
            for _ in range(8):
                assert _cloud_login_claim(db, 'throttle-test@example.invalid')
            assert _cloud_login_claim(db, 'throttle-test@example.invalid') is None
        with TestClient(app, base_url="https://testserver") as client:
            page = client.get("/login")
            csrf = html.unescape(re.search(r'name="csrf_token_value" value="([^"]+)"', page.text).group(1))
            assert client.post("/login", data={"email": os.environ["BOOTSTRAP_ADMIN_EMAIL"],
                "password": os.environ["BOOTSTRAP_ADMIN_PASSWORD"], "csrf_token_value": csrf},
                follow_redirects=False).status_code == 303
            with SessionLocal() as db:
                user = db.scalar(select(User))
                db.add(Run(label="Before", period_month="Jul-26", financial_year="2026-2027",
                           status="frozen", created_by_id=user.id)); db.commit()
            saved = client.post("/admin/backup/download", data={"csrf_token_value": csrf,
                "password": os.environ["BOOTSTRAP_ADMIN_PASSWORD"]})
            assert saved.status_code == 200
            with SessionLocal() as db:
                db.scalar(select(Run)).label = "After"; db.commit()
            token = client.post("/admin/backup/start", data={"csrf_token_value": csrf}).json()["token"]
            response = client.post("/admin/backup/chunk", data={"csrf_token_value": csrf, "token": token, "offset": 0},
                                   files={"chunk": ("chunk", saved.content)})
            assert response.status_code == 200
            result = client.post("/admin/backup/restore", data={"csrf_token_value": csrf, "token": token,
                "password": os.environ["BOOTSTRAP_ADMIN_PASSWORD"], "confirmation": "RESTORE"})
            assert result.status_code == 200, result.text
            with SessionLocal() as db:
                assert db.scalar(select(Run.label)) == "Before"
                assert db.scalar(select(BackupTransfer).where(BackupTransfer.kind == "recovery"))
                run_id = db.scalar(select(Run.id))
            page = client.get('/login')
            csrf = html.unescape(re.search(r'name="csrf_token_value" value="([^"]+)"', page.text).group(1))
            assert client.post('/login', data={'email': os.environ['BOOTSTRAP_ADMIN_EMAIL'],
                'password': os.environ['BOOTSTRAP_ADMIN_PASSWORD'], 'csrf_token_value': csrf},
                follow_redirects=False).status_code == 303
            deleted = client.post(f'/gst8020/runs/{run_id}/delete', data={'csrf_token_value': csrf,
                'reason': 'Preview safety check'}, follow_redirects=False)
            assert deleted.status_code == 303, deleted.text
            with SessionLocal() as db:
                assert db.get(Run, run_id).status == 'superseded'
                assert len(list(db.scalars(select(BackupTransfer).where(BackupTransfer.kind == 'recovery')))) == 2
        app_engine.dispose()
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
    print("PASS: Neon preview administrator backup, upload and restore")


if __name__ == "__main__":
    main()
