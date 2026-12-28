"""Company isolation, consolidated reporting and per-user Drive link workflow."""
import datetime as dt
import html
import importlib
import io
import os
import re
import tempfile

import openpyxl

TEST_VAR = tempfile.mkdtemp(prefix="gst8020-company-drive-")
os.environ["VAR_DIR"] = TEST_VAR
os.environ["BOOTSTRAP_ADMIN_EMAIL"] = "admin@test.local"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "CompanyDrivePassword1"

from fastapi.testclient import TestClient
from sqlalchemy import select, func

from app.main import app
from app.db import SessionLocal
from app.models import Run, RunRow, GoogleDriveCredential, InvoiceLink


def _login(client):
    page = client.get("/login")
    csrf = html.unescape(re.search(
        r'name="csrf_token_value" value="([^"]+)"', page.text).group(1))
    response = client.post("/login", data={
        "email": "admin@test.local", "password": "CompanyDrivePassword1",
        "csrf_token_value": csrf, "next": "/",
    }, follow_redirects=False)
    assert response.status_code == 303
    return csrf


def _row(run_id, voucher, bill, status, amount, ledger=""):
    return RunRow(
        run_id=run_id, voucher_id=voucher, head="WIP", year="2026-2027",
        month="Aug-26", voucher_type="JRNL", voucher_no=voucher,
        bill_no=bill, project="Project A", eligibility="Eligible",
        gst_status=status, closing=amount, ledger=ledger,
    )


def main():
    drive_router = importlib.import_module("app.routers.drive")
    original_configured = drive_router.drive.configured
    original_list = drive_router.drive.list_hierarchy
    original_preview = drive_router.drive.preview_file
    try:
        with TestClient(app) as client:
            csrf = _login(client)
            with SessionLocal() as db:
                run_a = Run(company_name="Company A", label="A August",
                            period_month="Aug-26", period_start=dt.date(2026, 8, 1),
                            financial_year="2026-2027", status="frozen", created_by_id=1)
                run_b = Run(company_name="Company B", label="B August",
                            period_month="Aug-26", period_start=dt.date(2026, 8, 1),
                            financial_year="2026-2027", status="frozen", created_by_id=1)
                db.add_all([run_a, run_b])
                db.flush()
                db.add_all([
                    _row(run_a.id, "A-1", "INV-42", "Registered", 80,
                         "Example Supplier"),
                    _row(run_a.id, "A-2", "A-OTHER", "Unregistered", 20),
                    _row(run_a.id, "A-3", "CASH-1", "Unregistered", 0,
                         "Cash in Hand"),
                    _row(run_b.id, "B-1", "B-OTHER", "Registered", 30),
                    _row(run_b.id, "B-2", "B-LAST", "Unregistered", 70),
                    GoogleDriveCredential(user_id=1, encrypted_access_token="test"),
                ])
                db.commit()
                run_a_id = run_a.id

            period = client.get(
                "/gst8020/period?fy=2026-2027&start=2026-08&end=2026-08")
            assert period.status_code == 200
            assert "Company A" in period.text and "Company B" in period.text
            assert "55.0%" in period.text

            exported = client.get(
                "/gst8020/period/export.xlsx?fy=2026-2027&start=2026-08&end=2026-08")
            assert exported.status_code == 200
            workbook = openpyxl.load_workbook(io.BytesIO(exported.content), data_only=False)
            month_rows = list(workbook["Month by Month"].iter_rows(values_only=True))
            assert month_rows[0][:4] == ("Month", "Company", "Label", "Status")
            values = {row[1]: (row[4], row[5], row[6]) for row in month_rows[1:]}
            assert values == {"Company A": (100, 80, 20), "Company B": (100, 30, 70)}
            company_rows = list(workbook["By Company"].iter_rows(values_only=True))
            assert {row[0] for row in company_rows[1:]} == {"Company A", "Company B"}
            workbook.close()

            drive_router.drive.configured = lambda *_args, **_kwargs: True
            drive_router.drive.list_hierarchy = lambda db, credential, **kwargs: [
                {"id": "file-1", "name": "INV-42.pdf", "mimeType": "application/pdf",
                 "webViewLink": "https://drive.google.com/file/d/file-1/view"},
                {"id": "file-2", "name": "copy_INV42_scan.pdf", "mimeType": "application/pdf",
                 "webViewLink": "https://drive.google.com/file/d/file-2/view"},
                {"id": "file-3", "name": "unrelated.pdf", "mimeType": "application/pdf"},
                {"id": "file-4", "name": "Example Supplier INV-42.pdf",
                 "mimeType": "application/pdf",
                 "webViewLink": "https://drive.google.com/file/d/file-4/view"},
                {"id": "file-5", "name": "Copy Example Supplier INV42.pdf",
                 "mimeType": "application/pdf",
                 "webViewLink": "https://drive.google.com/file/d/file-5/view"},
            ]
            scanned = client.post(f"/gst8020/drive/runs/{run_a_id}/invoices/search",
                                  data={"csrf_token_value": csrf}, follow_redirects=False)
            assert scanned.status_code == 303
            manual = client.post(f"/gst8020/drive/runs/{run_a_id}/invoices/manual",
                data={"csrf_token_value": csrf, "bill_no": "A-OTHER",
                      "web_view_link": "https://drive.google.com/file/d/manual-1/view",
                      "file_name": "Manually located A-OTHER.pdf"},
                follow_redirects=False)
            assert manual.status_code == 303
            cash_manual = client.post(f"/gst8020/drive/runs/{run_a_id}/invoices/manual",
                data={"csrf_token_value": csrf, "bill_no": "CASH-1",
                      "web_view_link": "https://drive.google.com/file/d/cash/view"},
                follow_redirects=False)
            assert cash_manual.status_code == 400
            with SessionLocal() as db:
                links = list(db.scalars(select(InvoiceLink).where(
                    InvoiceLink.run_id == run_a_id).order_by(InvoiceLink.id)))
                assert len(links) == 5
                assert sum(link.is_manual for link in links) == 1
                assert not any(link.bill_no == "CASH-1" for link in links)
                remove_id = links[0].id
                legacy_cash = InvoiceLink(run_id=run_a_id, user_id=1, bill_no="CASH-1",
                    drive_file_id="old-cash", file_name="legacy-cash.pdf",
                    web_view_link="https://drive.google.com/file/d/cash/view")
                db.add(legacy_cash)
                db.commit()
                cash_link_id = legacy_cash.id
            page = client.get(f"/gst8020/drive/runs/{run_a_id}/invoices")
            assert 'id="invoice-filter"' in page.text
            assert 'id="invoice-status"' in page.text
            assert 'data-invoice-status="linked"' in page.text
            assert 'data-invoice-status="missing"' not in page.text  # both non-cash bills have links
            assert "legacy-cash.pdf" not in page.text
            assert "(2/2)" in client.get("/gst8020").text
            with SessionLocal() as db:
                db.delete(db.get(InvoiceLink, cash_link_id))
                db.commit()
            # Supporting evidence ranks candidates, but every qualifying match
            # remains visible until a user removes its portal link.
            assert "Example Supplier INV-42.pdf" in page.text
            assert "Copy Example Supplier INV42.pdf" in page.text
            assert ">INV-42.pdf<" in page.text and "copy_INV42_scan.pdf" in page.text
            assert "80:20 calculation details" in page.text
            assert "View all 80:20 sheet fields" in page.text
            assert "A-1" in page.text and "Project A" in page.text
            assert "Registered" in page.text and "80.00" in page.text
            assert "Manually located A-OTHER.pdf" in page.text
            assert "1 cash bill excluded" in page.text
            assert f'/gst8020/drive/links/{remove_id}/preview' in page.text

            drive_router.drive.preview_file = lambda db, credential, file_id, mime_type: b"%PDF-preview"
            preview = client.get(f"/gst8020/drive/links/{remove_id}/preview")
            assert preview.status_code == 200 and preview.content == b"%PDF-preview"
            assert preview.headers["content-type"].startswith("application/pdf")
            assert preview.headers["x-frame-options"] == "SAMEORIGIN"
            assert preview.headers["content-security-policy"] == "frame-ancestors 'self'"
            assert "sandbox" not in page.text

            review_page = client.get(f"/gst8020/runs/{run_a_id}/review")
            assert review_page.status_code == 200
            assert "Review calculation" in review_page.text
            assert "Example Supplier INV-42.pdf" in review_page.text
            dashboard = client.get("/gst8020")
            assert "80:20 process health" in dashboard.text
            assert "Company A" in dashboard.text and "Company B" in dashboard.text
            scoped = client.get("/gst8020", params={"assessment_year": "2027-2028",
                                "company": "Company A", "project": "All projects",
                                "calculation": run_a_id})
            assert scoped.status_code == 200
            assert "A August" in scoped.text and "B August" not in scoped.text
            assert "2027-2028 → Company B</strong>" not in scoped.text
            assert "Manually located A-OTHER.pdf" in client.get(
                f"/gst8020/drive/runs/{run_a_id}/invoices").text

            removed = client.post(f"/gst8020/drive/links/{remove_id}/remove",
                                  data={"csrf_token_value": csrf,
                                        "return_to": f"/gst8020/runs/{run_a_id}/review"},
                                  follow_redirects=False)
            assert removed.status_code == 303
            assert removed.headers["location"] == f"/gst8020/runs/{run_a_id}/review"
            client.post(f"/gst8020/drive/runs/{run_a_id}/invoices/search",
                        data={"csrf_token_value": csrf}, follow_redirects=False)
            with SessionLocal() as db:
                assert db.scalar(select(func.count(InvoiceLink.id)).where(
                    InvoiceLink.run_id == run_a_id)) == 5
                assert db.scalar(select(func.count(InvoiceLink.id)).where(
                    InvoiceLink.run_id == run_a_id,
                    InvoiceLink.removed.is_(False))) == 4
    finally:
        drive_router.drive.configured = original_configured
        drive_router.drive.list_hierarchy = original_list
        drive_router.drive.preview_file = original_preview
    print("PASS: company isolation, cash exclusion, duplicate Drive matches and manual links")


if __name__ == "__main__":
    main()
