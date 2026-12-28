"""Guarded application purge and guide grounding regression."""
import datetime as dt
import html
import os
from pathlib import Path
import re
import tempfile

scratch = Path(__file__).resolve().parent / ".tmp"
scratch.mkdir(exist_ok=True)
os.environ["VAR_DIR"] = tempfile.mkdtemp(prefix="gst8020-purge-", dir=scratch)
os.environ["BOOTSTRAP_ADMIN_EMAIL"] = "admin@purge.test"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "PurgeAdminPassword1"

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.main import app
from app.db import SessionLocal
from app.models import (AuditLog, Creditor, GoogleDriveCredential, InvoiceLink,
                        Run, RunRow, Setting, User)
from app.ai_service import guide_context


def csrf(page):
    return html.unescape(re.search(
        r'name="csrf_token_value" value="([^"]+)"', page.text).group(1))


def main():
    guide, references = guide_context("How do I freeze a completed month?")
    assert guide and any("Freeze" in item["title"] for item in guide["sections"])
    assert any(ref.startswith("user_guide:") for ref in references)

    with TestClient(app) as client:
        token = csrf(client.get("/login"))
        signed_in = client.post("/login", data={
            "email": "admin@purge.test", "password": "PurgeAdminPassword1",
            "csrf_token_value": token,
        }, follow_redirects=False)
        assert signed_in.status_code == 303
        guide_page = client.get("/help")
        assert guide_page.status_code == 200
        assert "GST 80:20 user guide" in guide_page.text
        assert "Google Drive invoice search" in guide_page.text

        with SessionLocal() as db:
            admin = db.scalar(select(User).where(User.email == "admin@purge.test"))
            run = Run(company_name="Oswal", label="Purge regression", period_month="Aug-26",
                      period_start=dt.date(2026, 8, 1), financial_year="2026-2027",
                      status="draft", created_by_id=admin.id)
            db.add(run); db.flush()
            db.add(RunRow(run_id=run.id, voucher_id="V-1", head="Expense",
                          year="2026-2027", month="Aug-26", voucher_type="JV",
                          voucher_no="JV-1", eligibility="Eligible",
                          gst_status="Registered"))
            db.add(Creditor(company_name="Oswal", name_key="OSWAL|VENDOR",
                            account_name="Vendor", gstin="27ABCDE1234F1Z5"))
            db.add(InvoiceLink(run_id=run.id, user_id=admin.id, bill_no="B-1",
                               drive_file_id="drive-file-1", file_name="B-1.pdf"))
            db.add(Setting(key="purge_test_setting", value="retained"))
            db.add(GoogleDriveCredential(user_id=admin.id,
                                         encrypted_access_token="retained-test-token"))
            db.commit()
            run_id = run.id

        purge_page = client.get("/admin/purge")
        assert purge_page.status_code == 200 and "Purge application data" in purge_page.text
        token = csrf(purge_page)
        rejected = client.post("/admin/purge", data={
            "csrf_token_value": token, "confirmation": "PURGE ALL DATA",
            "password": "incorrect-password",
        }, follow_redirects=False)
        assert rejected.status_code == 303
        with SessionLocal() as db:
            assert db.get(Run, run_id) is not None

        accepted = client.post("/admin/purge", data={
            "csrf_token_value": token, "confirmation": "PURGE ALL DATA",
            "password": "PurgeAdminPassword1",
        }, follow_redirects=False)
        assert accepted.status_code == 303
        with SessionLocal() as db:
            assert (db.scalar(select(func.count()).select_from(Run)) or 0) == 0
            assert (db.scalar(select(func.count()).select_from(RunRow)) or 0) == 0
            assert (db.scalar(select(func.count()).select_from(Creditor)) or 0) == 0
            assert (db.scalar(select(func.count()).select_from(InvoiceLink)) or 0) == 0
            assert db.get(Setting, "purge_test_setting") is not None
            admin = db.scalar(select(User).where(User.email == "admin@purge.test"))
            assert db.get(GoogleDriveCredential, admin.id) is not None
            entry = db.scalar(select(AuditLog).where(
                AuditLog.action == "purge_application_history"))
            assert entry is not None and '"runs": 1' in entry.before
            assert '"label": "Purge regression"' in entry.before

    print("PASS: purge is guarded and audited; guide is rendered and chatbot-retrievable")


if __name__ == "__main__":
    main()
