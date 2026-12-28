"""Administrator controlled encrypted backup downloads and chunked restores."""
import datetime as dt
import secrets
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..auth import audit, require_admin, require_csrf, verify_password
from ..catalogue import SOLUTIONS
from ..config import SECRET_KEY
from ..db import engine, get_db
from ..models import BackupTransfer, User
from ..portable_backup import MAX_ARCHIVE_BYTES, create_archive, read_archive, restore_tables
from ..templating import templates

router = APIRouter(prefix="/admin/backup", tags=["backup"])
CHUNK = 1024 * 1024


def _file(content, name):
    def parts():
        for start in range(0, len(content), CHUNK):
            yield content[start:start + CHUNK]
    return StreamingResponse(parts(), media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def _password(user, password):
    if not verify_password(password, user.password_hash):
        raise HTTPException(403, "The administrator password is incorrect.")


@router.get("", response_class=HTMLResponse)
def page(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    recovery = list(db.scalars(select(BackupTransfer).where(BackupTransfer.kind == "recovery")
                               .order_by(BackupTransfer.created_at.desc()).limit(10)))
    return templates.TemplateResponse(request, "admin/backup.html", {
        "user": user, "solutions": SOLUTIONS, "module": "admin", "recovery": recovery,
        "max_mb": MAX_ARCHIVE_BYTES // 1_000_000})


@router.post("/download", dependencies=[Depends(require_csrf)])
def download(password: str = Form(...), user: User = Depends(require_admin), db: Session = Depends(get_db)):
    _password(user, password)
    db.commit()  # release the authentication connection before taking a snapshot
    try:
        with engine.connect() as conn:
            if conn.dialect.name == "postgresql":
                conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                content = create_archive(conn, SECRET_KEY)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _file(content, f"gst8020-backup-{dt.datetime.now(dt.timezone.utc):%Y%m%d-%H%M%S}.gstbackup")


@router.post("/start", dependencies=[Depends(require_csrf)])
def start(user: User = Depends(require_admin), db: Session = Depends(get_db)):
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
    db.execute(delete(BackupTransfer).where(BackupTransfer.kind == "upload", BackupTransfer.created_at < cutoff))
    token = secrets.token_urlsafe(32)
    db.add(BackupTransfer(token=token, owner_id=user.id, kind="upload", content=b""))
    db.commit()
    return {"token": token, "chunk_size": CHUNK}


@router.post("/chunk", dependencies=[Depends(require_csrf)])
async def chunk(token: str = Form(...), offset: int = Form(...), chunk: UploadFile = File(...),
                user: User = Depends(require_admin), db: Session = Depends(get_db)):
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
    item = db.scalar(select(BackupTransfer).where(BackupTransfer.token == token,
        BackupTransfer.owner_id == user.id, BackupTransfer.kind == "upload",
        BackupTransfer.created_at >= cutoff).with_for_update())
    if not item:
        raise HTTPException(404, "Upload session expired. Start again.")
    data = await chunk.read(CHUNK + 1)
    if not data or len(data) > CHUNK or offset != len(item.content) or offset + len(data) > MAX_ARCHIVE_BYTES:
        raise HTTPException(400, "Invalid backup chunk or file too large.")
    item.content = item.content + data
    db.commit()
    return {"received": len(item.content)}


@router.post("/restore", dependencies=[Depends(require_csrf)])
def restore(request: Request, token: str = Form(...), password: str = Form(...),
            confirmation: str = Form(...), user: User = Depends(require_admin), db: Session = Depends(get_db)):
    _password(user, password)
    if confirmation != "RESTORE":
        raise HTTPException(400, "Type RESTORE to confirm.")
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
    item = db.scalar(select(BackupTransfer).where(BackupTransfer.token == token,
        BackupTransfer.owner_id == user.id, BackupTransfer.kind == "upload",
        BackupTransfer.created_at >= cutoff).with_for_update())
    if not item:
        raise HTTPException(404, "Upload session expired. Start again.")
    try:
        actor_email = user.email
        payload = read_archive(item.content, SECRET_KEY)
        def save_recovery(conn):
            previous = create_archive(conn, SECRET_KEY)
            conn.execute(BackupTransfer.__table__.insert().values(token=secrets.token_urlsafe(32),
                owner_id=user.id, kind="recovery", content=previous,
                created_at=dt.datetime.now(dt.timezone.utc)))
        restore_tables(db.connection(), payload, before_replace=save_recovery)
        db.delete(item)
        audit(db, None, "restore_backup", "database", detail=f"Restore initiated by {actor_email}")
        db.commit()
    except (ValueError, TypeError, OverflowError) as exc:
        db.rollback()
        raise HTTPException(400, "Backup validation or restore failed; current data was retained.") from exc
    request.session.clear()
    return JSONResponse({"message": "Restore complete. Sign in with the account from the backup."})


@router.post("/recovery/{token}", dependencies=[Depends(require_csrf)])
def recovery(token: str, password: str = Form(...), user: User = Depends(require_admin),
             db: Session = Depends(get_db)):
    _password(user, password)
    item = db.scalar(select(BackupTransfer).where(BackupTransfer.token == token, BackupTransfer.kind == "recovery"))
    if not item:
        raise HTTPException(404, "Recovery point not found.")
    return _file(item.content, "gst8020-before-restore.gstbackup")
