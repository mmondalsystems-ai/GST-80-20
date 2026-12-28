"""User-scoped Google Drive connection and Bill_No invoice linking."""
import datetime as dt
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session

from ..auth import require_user, require_editor, require_csrf, audit
from ..db import get_db
from ..models import (User, Run, RunRow, GoogleDriveCredential, InvoiceLink)
from ..templating import templates
from ..catalogue import SOLUTIONS
from .. import google_drive as drive
from ..invoice_rules import invoice_required

router = APIRouter(prefix="/gst8020/drive", tags=["google-drive"])


def _redirect_uri(request: Request, db: Session) -> str:
    return drive.configuration(db)["redirect_uri"] or str(request.url_for("drive_callback"))


def _require_drive_entitlement(user: User) -> None:
    if not user.drive_search_enabled:
        raise HTTPException(
            403, "Google Drive search is not enabled for your account. Ask an administrator for access.")


def _ctx(request, user, **kw):
    base = {"user": user, "solutions": SOLUTIONS, "module": "gst8020", "nav": "drive"}
    base.update(kw)
    return base


def _date_tokens(value):
    if not value:
        return ()
    return (
        value.strftime("%d%m%Y"), value.strftime("%Y%m%d"),
        value.strftime("%d%m%y"), value.strftime("%d%b%Y"),
    )


def _run_bill_evidence(db: Session, run_id: int) -> dict:
    """Collect deterministic filename evidence from the canonical 80:20 rows."""
    evidence = {}
    rows = db.scalars(select(RunRow).where(
        RunRow.run_id == run_id, RunRow.bill_no != ""))
    for row in rows:
        if not invoice_required(row):
            continue
        item = evidence.setdefault(row.bill_no, {
            "parties": set(), "voucher_nos": set(), "projects": set(),
            "gstins": set(), "dates": set(),
        })
        item["parties"].update(filter(None, (
            row.ledger, row.ledger_raw, row.account_name)))
        item["voucher_nos"].update(filter(None, (row.voucher_no,)))
        item["projects"].update(filter(None, (row.project,)))
        item["gstins"].update(filter(None, (row.gstin,)))
        item["dates"].update(_date_tokens(row.bill_date))
        item["dates"].update(_date_tokens(row.voucher_date))
    return evidence


def _match(item: dict, bill: str, evidence: dict):
    values = evidence.get(bill, {})
    return drive.match_details(
        bill, str(item.get("name") or ""), tuple(values.get("parties", ())),
        voucher_nos=tuple(values.get("voucher_nos", ())),
        projects=tuple(values.get("projects", ())),
        gstins=tuple(values.get("gstins", ())),
        dates=tuple(values.get("dates", ())),
        drive_path=str(item.get("drivePath") or ""),
    )


@router.get("", response_class=HTMLResponse)
def drive_home(request: Request, user: User = Depends(require_user),
               db: Session = Depends(get_db)):
    credential = db.get(GoogleDriveCredential, user.id)
    runs = list(db.scalars(select(Run).where(Run.status != "superseded")
                           .order_by(Run.created_at.desc()).limit(36)))
    linked = db.scalar(select(func.count(InvoiceLink.id)).where(
        InvoiceLink.user_id == user.id, InvoiceLink.removed.is_(False))) or 0
    drive_config = drive.configuration(db)
    return templates.TemplateResponse(request, "gst/drive.html", _ctx(
        request, user, configured=drive_config["configured"], credential=credential, runs=runs,
        linked=linked, root_folder=drive_config["root_folder_id"],
        drive_enabled=user.drive_search_enabled,
        flash=request.session.pop("flash", None)))


@router.get("/connect")
def connect_drive(request: Request, user: User = Depends(require_user),
                  db: Session = Depends(get_db)):
    _require_drive_entitlement(user)
    state = secrets.token_urlsafe(32)
    request.session["google_oauth_state"] = state
    return RedirectResponse(
        drive.authorization_url(db, _redirect_uri(request, db), state), status_code=303)


@router.get("/callback", name="drive_callback")
def drive_callback(request: Request, code: str = "", state: str = "", error: str = "",
                   user: User = Depends(require_user), db: Session = Depends(get_db)):
    _require_drive_entitlement(user)
    expected = request.session.pop("google_oauth_state", "")
    if not expected or not secrets.compare_digest(expected, state):
        raise HTTPException(403, "Google authorisation state did not match. Start the connection again.")
    if error:
        raise HTTPException(400, f"Google Drive authorisation was not completed: {error}")
    credential = drive.save_grant(
        db, user.id, drive.exchange_code(db, code, _redirect_uri(request, db)))
    audit(db, user, "connect_google_drive", "google_drive_credential", user.id,
          detail=f"User-authorised Drive access for {credential.google_email or user.email}; token omitted")
    db.commit()
    request.session["flash"] = "Your Google Drive account is connected with read-only access."
    return RedirectResponse("/gst8020/drive", status_code=303)


@router.post("/disconnect", dependencies=[Depends(require_csrf)])
def disconnect_drive(request: Request, user: User = Depends(require_user),
                     db: Session = Depends(get_db)):
    credential = db.get(GoogleDriveCredential, user.id)
    if credential:
        db.delete(credential)
    audit(db, user, "disconnect_google_drive", "google_drive_credential", user.id,
          detail="Encrypted user OAuth tokens removed; saved invoice links retained")
    db.commit()
    request.session["flash"] = "Google Drive disconnected. Existing links were retained."
    return RedirectResponse("/gst8020/drive", status_code=303)


@router.get("/runs/{run_id}/invoices", response_class=HTMLResponse)
def invoice_links(request: Request, run_id: int, user: User = Depends(require_user),
                  db: Session = Depends(get_db)):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "That calculation does not exist.")
    all_bill_rows = list(db.scalars(select(RunRow).where(
        RunRow.run_id == run_id, RunRow.bill_no != "").order_by(
            RunRow.bill_no, RunRow.id)))
    required_bills = {row.bill_no for row in all_bill_rows if invoice_required(row)}
    calculation_rows = [row for row in all_bill_rows if row.bill_no in required_bills]
    cash_exempt_bills = len({row.bill_no for row in all_bill_rows} - required_bills)
    bills = list(dict.fromkeys(row.bill_no for row in calculation_rows))
    links = list(db.scalars(select(InvoiceLink).where(
        InvoiceLink.run_id == run_id,
        or_(InvoiceLink.user_id == user.id, InvoiceLink.is_manual.is_(True)),
        InvoiceLink.removed.is_(False)).order_by(InvoiceLink.bill_no, InvoiceLink.file_name)))
    grouped = {bill: [] for bill in bills}
    bill_rows = {bill: [] for bill in bills}
    evidence = _run_bill_evidence(db, run_id)
    for row in calculation_rows:
        bill_rows[row.bill_no].append(row)
    for item in links:
        if item.bill_no not in required_bills:
            continue
        matched, score, reason = _match(
            {"name": item.file_name}, item.bill_no, evidence)
        item.match_score = score
        item.match_reason = reason if matched else "Previously linked; review manually"
        grouped.setdefault(item.bill_no, []).append(item)
    for bill, items in grouped.items():
        # Ranking guides review; it must never silently discard a qualifying
        # Drive file.  Exact ties and weaker candidates all remain visible until
        # the user explicitly removes the portal link.
        grouped[bill] = sorted(items, key=lambda item: (-item.match_score,
                                                         item.file_name.lower()))
    return templates.TemplateResponse(request, "gst/invoices.html", _ctx(
        request, user, run=run, grouped=grouped, bill_rows=bill_rows,
        cash_exempt_bills=cash_exempt_bills,
        credential=db.get(GoogleDriveCredential, user.id), configured=drive.configured(db),
        drive_enabled=user.drive_search_enabled,
        flash=request.session.pop("flash", None)))


@router.post("/runs/{run_id}/invoices/search", dependencies=[Depends(require_csrf)])
def search_invoices(request: Request, run_id: int, user: User = Depends(require_editor),
                    db: Session = Depends(get_db)):
    _require_drive_entitlement(user)
    run = db.get(Run, run_id)
    credential = db.get(GoogleDriveCredential, user.id)
    if not run:
        raise HTTPException(404, "That calculation does not exist.")
    if not drive.configured(db):
        raise HTTPException(409, "Google Drive integration is not configured by an administrator.")
    if not credential:
        raise HTTPException(409, "Connect your Google Drive account before searching invoices.")
    evidence = _run_bill_evidence(db, run_id)
    bills = list(evidence)
    try:
        files = drive.list_hierarchy(db, credential, financial_year=run.financial_year)
    except HTTPException as exc:
        db.rollback()
        request.session["flash"] = str(exc.detail)
        return RedirectResponse(
            f"/gst8020/drive/runs/{run_id}/invoices", status_code=303)
    added = matches = approximate = 0
    for bill in bills:
        candidates = []
        for item in files:
            matched, score, reason = _match(item, bill, evidence)
            if not matched:
                continue
            matches += 1
            if "Approximate" in reason:
                approximate += 1
            candidates.append((score, item))

        # All qualifying candidates are retained.  The score controls display
        # order only; the user decides which portal links are unwanted.
        candidates.sort(key=lambda candidate: candidate[0], reverse=True)
        for score, item in candidates:
            existing = db.scalar(select(InvoiceLink).where(
                InvoiceLink.run_id == run_id, InvoiceLink.user_id == user.id,
                InvoiceLink.bill_no == bill,
                InvoiceLink.drive_file_id == str(item.get("id") or "")))
            if existing:
                # A user's explicit removal is respected on later rescans.
                continue
            db.add(InvoiceLink(
                run_id=run_id, user_id=user.id, bill_no=bill,
                drive_file_id=str(item.get("id") or "")[:200],
                file_name=str(item.get("name") or "")[:500],
                mime_type=str(item.get("mimeType") or "")[:160],
                web_view_link=str(item.get("webViewLink") or ""),
                modified_time=str(item.get("modifiedTime") or "")[:60]))
            added += 1
    audit(db, user, "scan_drive_invoices", "run", run_id,
          after={"bills": len(bills), "files_scanned": len(files), "matches": matches,
                 "financial_year_filter": run.financial_year,
                 "approximate_matches": approximate, "new_links": added},
          detail="Read-only scan of configured Drive hierarchy")
    db.commit()
    request.session["flash"] = (
        f"Drive scan completed: {matches} review candidate(s), {added} new link(s); "
        f"{approximate} approximate candidate(s) require human review."
    )
    return RedirectResponse(f"/gst8020/drive/runs/{run_id}/invoices", status_code=303)


@router.post("/runs/{run_id}/invoices/manual", dependencies=[Depends(require_csrf)])
def add_manual_invoice_link(request: Request, run_id: int,
                            bill_no: str = Form(...), web_view_link: str = Form(...),
                            file_name: str = Form(""),
                            user: User = Depends(require_editor),
                            db: Session = Depends(get_db)):
    """Persist a reviewed Drive URL without calling or mutating Google Drive."""
    run = db.get(Run, run_id)
    bill_no = bill_no.strip()[:120]
    link = web_view_link.strip()
    if not run:
        raise HTTPException(404, "That calculation does not exist.")
    if bill_no not in _run_bill_evidence(db, run_id):
        raise HTTPException(400, "Choose a non-cash bill number from this calculation.")
    parsed = urlsplit(link)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in {"drive.google.com", "docs.google.com"}:
        raise HTTPException(400, "Enter a complete HTTPS Google Drive or Google Docs link.")
    duplicate = db.scalar(select(InvoiceLink).where(
        InvoiceLink.run_id == run_id, InvoiceLink.bill_no == bill_no,
        InvoiceLink.web_view_link == link, InvoiceLink.is_manual.is_(True),
        InvoiceLink.removed.is_(False)))
    if duplicate:
        request.session["flash"] = "That manual Drive link is already saved for this bill."
        return RedirectResponse(f"/gst8020/drive/runs/{run_id}/invoices#bill-{bill_no}",
                                status_code=303)
    display_name = (file_name.strip() or f"Manual invoice link · {bill_no}")[:500]
    item = InvoiceLink(
        run_id=run_id, user_id=user.id, bill_no=bill_no,
        drive_file_id=f"manual:{secrets.token_hex(16)}", file_name=display_name,
        mime_type="text/uri-list", web_view_link=link, modified_time="",
        is_manual=True)
    db.add(item)
    db.flush()
    audit(db, user, "add_manual_invoice_link", "invoice_link", item.id,
          after={"run_id": run_id, "bill_no": bill_no, "url": link},
          detail="User-supplied Drive link saved; no Google Drive file was changed")
    db.commit()
    request.session["flash"] = "Manual Drive link saved for this bill."
    return RedirectResponse(f"/gst8020/drive/runs/{run_id}/invoices", status_code=303)


@router.post("/links/{link_id}/remove", dependencies=[Depends(require_csrf)])
def remove_invoice_link(request: Request, link_id: int, user: User = Depends(require_editor),
                        return_to: str = Form(""), db: Session = Depends(get_db)):
    item = db.get(InvoiceLink, link_id)
    if not item:
        raise HTTPException(404, "That invoice link does not exist.")
    if item.user_id != user.id and not (item.is_manual and user.is_admin):
        raise HTTPException(403, "That invoice link belongs to another user.")
    item.removed = True
    item.removed_at = dt.datetime.now(dt.timezone.utc)
    audit(db, user, "remove_invoice_link", "invoice_link", item.id,
          before={"file": item.file_name, "bill_no": item.bill_no},
          detail="Application link removed; Google Drive file was not changed")
    db.commit()
    request.session["flash"] = "Invoice link removed from this view. The Drive file was not deleted."
    target = (return_to if return_to.startswith(f"/gst8020/runs/{item.run_id}/review")
              else f"/gst8020/drive/runs/{item.run_id}/invoices")
    return RedirectResponse(target, status_code=303)


@router.get("/links/{link_id}/preview")
def preview_invoice_link(link_id: int, user: User = Depends(require_user),
                         db: Session = Depends(get_db)):
    """Proxy an inline preview without granting broader access or changing Drive."""
    item = db.get(InvoiceLink, link_id)
    if not item or item.removed:
        raise HTTPException(404, "That invoice link does not exist.")
    if item.user_id != user.id:
        raise HTTPException(403, "That invoice link belongs to another user.")
    credential = db.get(GoogleDriveCredential, user.id)
    if not credential:
        raise HTTPException(401, "Reconnect Google Drive to preview this invoice.")
    content = drive.preview_file(db, credential, item.drive_file_id, item.mime_type)
    db.commit()  # Persist a refreshed OAuth token, if this request renewed it.
    safe_name = ("".join(ch for ch in (item.file_name or "invoice")
                         if ch not in '\r\n"').encode("ascii", "ignore")
                 .decode("ascii")[:180] or "invoice")
    return Response(content, media_type=item.mime_type, headers={
        "Content-Disposition": f'inline; filename="{safe_name}"',
        "Cache-Control": "private, max-age=60",
        "X-Frame-Options": "SAMEORIGIN",
        # Edge's built-in PDF viewer refuses to render inside a CSP-sandboxed
        # iframe. The content remains restricted to this portal's origin and to
        # the explicit PDF/image MIME allow-list in google_drive.preview_file.
        "Content-Security-Policy": "frame-ancestors 'self'",
    })
