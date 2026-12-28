"""User administration and the audit trail."""
import re
from fastapi import APIRouter, Request, Depends, Form, HTTPException, Query
from fastapi.responses import RedirectResponse, HTMLResponse
from sqlalchemy import select, func, or_, delete
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (User, AuditLog, Setting, GoogleDriveCredential, Run, RunRow,
                      Rectification, Creditor, InvoiceLink, AIInteraction, AIUsage,
                      AISuggestion)
from ..auth import (require_user, require_admin, hash_password, verify_password,
                    audit, ROLES, require_csrf)
from ..config import BOOTSTRAP_ADMIN_EMAIL, GENERATED_PASSWORD_FILE
from ..templating import templates
from ..catalogue import SOLUTIONS
from .. import google_drive as drive
from ..secrets_store import set_secret, GOOGLE_DRIVE_CLIENT_SECRET

router = APIRouter(prefix="/admin", tags=["admin"])


def ctx(user, **kw):
    base = {"user": user, "solutions": SOLUTIONS, "module": "admin", "roles": ROLES}
    base.update(kw)
    return base


@router.get("/users", response_class=HTMLResponse)
def users(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    flash = request.session.pop("flash", None)
    return templates.TemplateResponse(request, "admin/users.html", ctx(
        user, users=list(db.scalars(select(User).order_by(User.name))), flash=flash))


@router.post("/users", dependencies=[Depends(require_csrf)])
def create_user(request: Request, name: str = Form(...), email: str = Form(...),
                password: str = Form(...), role: str = Form("viewer"),
                drive_search: str = Form(""),
                user: User = Depends(require_admin), db: Session = Depends(get_db)):
    name, email = name.strip(), email.strip().lower()
    if role not in ROLES:
        raise HTTPException(400, "Unknown role.")
    if not name or len(name) > 120:
        raise HTTPException(400, "Enter a name of no more than 120 characters.")
    if (len(email) > 255 or
            not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)):
        raise HTTPException(400, "Enter a valid email address.")
    # These are ordinary mistakes rather than failures, so they come back as a
    # message on the page the person is already on.
    if len(password) < 10:
        request.session["flash"] = "Choose a password of at least 10 characters."
        return RedirectResponse("/admin/users", status_code=303)
    if db.scalar(select(User).where(User.email == email)):
        request.session["flash"] = (f"An account already exists for {email}. "
                                    f"Change that account's role below instead.")
        return RedirectResponse("/admin/users", status_code=303)
    u = User(name=name, email=email, role=role, password_hash=hash_password(password),
             drive_search_enabled=drive_search == "1")
    db.add(u)
    db.flush()
    audit(db, user, "create_user", "user", u.id,
          after={"email": email, "role": role,
                 "drive_search_enabled": u.drive_search_enabled})
    db.commit()
    request.session["flash"] = f"Account created for {name}."
    return RedirectResponse("/admin/users", status_code=303)


def _save_setting(db: Session, key: str, value: str, user: User) -> None:
    row = db.get(Setting, key)
    if not row:
        row = Setting(key=key)
        db.add(row)
    row.value = value.strip()
    row.updated_by_id = user.id


@router.get("/google-drive", response_class=HTMLResponse)
def google_drive_controls(request: Request, user: User = Depends(require_admin),
                          db: Session = Depends(get_db)):
    config = drive.configuration(db)
    callback_url = str(request.url_for("drive_callback"))
    users = list(db.scalars(select(User).order_by(User.name, User.email)))
    connected_ids = set(db.scalars(select(GoogleDriveCredential.user_id)))
    return templates.TemplateResponse(request, "admin/google_drive.html", ctx(
        user, config=config, callback_url=callback_url, users=users,
        connected_ids=connected_ids, flash=request.session.pop("flash", None)))


@router.post("/google-drive/settings", dependencies=[Depends(require_csrf)])
def save_google_drive_settings(
        request: Request, client_id: str = Form(""), client_secret: str = Form(""),
        redirect_uri: str = Form(""), root_folder_id: str = Form(""),
        user: User = Depends(require_admin), db: Session = Depends(get_db)):
    client_id, client_secret = client_id.strip(), client_secret.strip()
    redirect_uri, root_folder_id = redirect_uri.strip(), root_folder_id.strip()
    if client_id and (len(client_id) > 500 or ".apps.googleusercontent.com" not in client_id):
        raise HTTPException(400, "Enter a valid Google OAuth web client ID.")
    if redirect_uri and not (redirect_uri.startswith("https://") or
                             redirect_uri.startswith("http://127.0.0.1") or
                             redirect_uri.startswith("http://localhost")):
        raise HTTPException(400, "Use an HTTPS callback URL, except for localhost testing.")
    if root_folder_id and not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", root_folder_id):
        raise HTTPException(400, "Enter only the folder ID from the Google Drive URL.")
    before = drive.configuration(db)
    _save_setting(db, drive.DRIVE_CLIENT_ID_SETTING, client_id, user)
    _save_setting(db, drive.DRIVE_REDIRECT_URI_SETTING, redirect_uri, user)
    _save_setting(db, drive.DRIVE_ROOT_FOLDER_SETTING, root_folder_id, user)
    if client_secret:
        set_secret(db, GOOGLE_DRIVE_CLIENT_SECRET, client_secret, user)
    db.flush()
    after = drive.configuration(db)
    oauth_identity_changed = (
        before["client_id"] != after["client_id"] or
        before["redirect_uri"] != after["redirect_uri"] or
        before["secret_status"]["fingerprint"] != after["secret_status"]["fingerprint"])
    disconnected = 0
    if oauth_identity_changed:
        disconnected = db.execute(delete(GoogleDriveCredential)).rowcount or 0
    audit(db, user, "update_google_drive_settings", "integration", "google_drive",
          before={"client_id": before["client_id"], "redirect_uri": before["redirect_uri"],
                  "root_folder_id": before["root_folder_id"],
                  "secret_fingerprint": before["secret_status"]["fingerprint"]},
          after={"client_id": after["client_id"], "redirect_uri": after["redirect_uri"],
                 "root_folder_id": after["root_folder_id"],
                 "secret_fingerprint": after["secret_status"]["fingerprint"]},
          detail=f"OAuth configuration updated; {disconnected} user connection(s) reset")
    db.commit()
    request.session["flash"] = (
        "Google Drive configuration saved. Users must reconnect because the OAuth credentials changed."
        if disconnected else "Google Drive configuration saved.")
    return RedirectResponse("/admin/google-drive", status_code=303)


@router.post("/google-drive/users/{user_id}", dependencies=[Depends(require_csrf)])
def update_google_drive_user(user_id: int, request: Request, enabled: str = Form(""),
                             user: User = Depends(require_admin),
                             db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "That user no longer exists.")
    before = target.drive_search_enabled
    target.drive_search_enabled = enabled == "1"
    disconnected = False
    if not target.drive_search_enabled:
        credential = db.get(GoogleDriveCredential, target.id)
        if credential:
            db.delete(credential)
            disconnected = True
    audit(db, user, "update_google_drive_access", "user", target.id,
          before={"drive_search_enabled": before},
          after={"drive_search_enabled": target.drive_search_enabled},
          detail="User OAuth connection removed" if disconnected else "Drive entitlement updated")
    db.commit()
    request.session["flash"] = (
        f"Google Drive search {'enabled' if target.drive_search_enabled else 'disabled'} "
        f"for {target.name}.")
    return RedirectResponse("/admin/google-drive#user-access", status_code=303)


_PURGE_TABLES = (
    ("ai_suggestions", AISuggestion),
    ("ai_usage", AIUsage),
    ("ai_interactions", AIInteraction),
    ("invoice_links", InvoiceLink),
    ("rectifications", Rectification),
    ("run_rows", RunRow),
    ("runs", Run),
    ("creditors", Creditor),
)


@router.get("/purge", response_class=HTMLResponse)
def purge_page(request: Request, user: User = Depends(require_admin),
               db: Session = Depends(get_db)):
    counts = {name: db.scalar(select(func.count()).select_from(model)) or 0
              for name, model in _PURGE_TABLES}
    return templates.TemplateResponse(request, "admin/purge.html", ctx(
        user, counts=counts, flash=request.session.pop("flash", None)))


@router.post("/purge", dependencies=[Depends(require_csrf)])
def purge_application_data(request: Request, confirmation: str = Form(""),
                           password: str = Form(""),
                           user: User = Depends(require_admin),
                           db: Session = Depends(get_db)):
    if confirmation.strip() != "PURGE ALL DATA":
        request.session["flash"] = "Type PURGE ALL DATA exactly to confirm the reset."
        return RedirectResponse("/admin/purge", status_code=303)
    if not verify_password(password, user.password_hash):
        request.session["flash"] = "The administrator password was not correct. Nothing was deleted."
        return RedirectResponse("/admin/purge", status_code=303)
    counts = {name: db.scalar(select(func.count()).select_from(model)) or 0
              for name, model in _PURGE_TABLES}
    run_manifest = [{"id": row.id, "company": row.company_name, "period": row.period_month,
                     "financial_year": row.financial_year, "label": row.label,
                     "status": row.status, "created_at": row.created_at}
                    for row in db.scalars(select(Run).order_by(Run.id))]
    # Write the permanent audit record in the same transaction. The audit table,
    # users, configuration, encrypted integration settings and OAuth grants are
    # deliberately preserved.
    audit(db, user, "purge_application_history", "application", "all-calculations",
          before={"counts": counts, "run_manifest": run_manifest},
          after={name: 0 for name in counts},
          detail=("Administrator permanently removed calculation and operational history. "
                  "User accounts, settings, integration credentials and this audit trail were retained."))
    for _name, model in _PURGE_TABLES:
        db.execute(delete(model))
    db.commit()
    request.session["flash"] = (
        "Application history was purged. The permanent audit entry and configuration were retained.")
    return RedirectResponse("/admin/purge", status_code=303)


@router.post("/users/{user_id}", dependencies=[Depends(require_csrf)])
def update_user(user_id: int, request: Request, role: str = Form(""), active: str = Form(""),
                password: str = Form(""), user: User = Depends(require_admin),
                db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "That account no longer exists.")
    before = {"role": u.role, "is_active": u.is_active}
    if role and role not in ROLES:
        raise HTTPException(400, "Unknown role.")
    if role and role in ROLES:
        if u.id == user.id and role != "admin":
            raise HTTPException(400, "You cannot remove your own administrator role. "
                                     "Ask another administrator to do it.")
        u.role = role
    if password:
        if len(password) < 10:
            raise HTTPException(400, "Choose a password of at least 10 characters.")
        u.password_hash = hash_password(password)
        audit(db, user, "reset_password", "user", u.id)
        # The install writes the generated first password to disk so somebody can
        # sign in. Once it has been changed, that file is no longer needed.
        if u.email == BOOTSTRAP_ADMIN_EMAIL and GENERATED_PASSWORD_FILE.exists():
            try:
                GENERATED_PASSWORD_FILE.unlink()
            except OSError:
                pass
    new_active = active == "1"
    if u.id == user.id and not new_active:
        raise HTTPException(400, "You cannot deactivate your own account.")
    u.is_active = new_active
    audit(db, user, "update_user", "user", u.id, before=before,
          after={"role": u.role, "is_active": u.is_active})
    db.commit()
    request.session["flash"] = f"{u.name} updated."
    return RedirectResponse("/admin/users", status_code=303)


@router.get("/audit", response_class=HTMLResponse)
def audit_trail(request: Request, q: str = "", action: str = "", page: int = Query(1, ge=1),
                user: User = Depends(require_user), db: Session = Depends(get_db)):
    stmt = select(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(AuditLog.user_label.ilike(like), AuditLog.entity_id.ilike(like),
                              AuditLog.detail.ilike(like), AuditLog.after.ilike(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    per = 80
    entries = list(db.scalars(stmt.order_by(AuditLog.at.desc())
                              .offset((page - 1) * per).limit(per)))
    actions = [a for (a,) in db.execute(select(AuditLog.action).distinct()
                                        .order_by(AuditLog.action))]
    return templates.TemplateResponse(request, "admin/audit.html", ctx(
        user, entries=entries, total=total, page=page, pages=max(1, -(-total // per)),
        q=q, action=action, actions=actions))
