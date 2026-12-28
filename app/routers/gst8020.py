"""The GST 80:20 module."""
import io
import json
import datetime as dt
import math
import zipfile
import re
import secrets
from collections import defaultdict

from fastapi import APIRouter, Request, Depends, Form, UploadFile, File, HTTPException, Query
from fastapi.responses import RedirectResponse, HTMLResponse, StreamingResponse
from sqlalchemy import select, func, delete, update, or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (User, Run, RunRow, Rectification, LedgerOverride, Creditor, Setting,
                      InvoiceLink, BackupTransfer)
from ..auth import require_user, require_editor, audit, require_csrf, safe_internal_path
from ..templating import templates
from ..catalogue import SOLUTIONS
from ..config import UPLOAD_DIR, MAX_UPLOAD_BYTES, MAX_UPLOAD_MB, IS_VERCEL, SECRET_KEY
from ..backup import backup_after_run, archive_excel_after_run
from ..engine import readers as R
from ..engine.golden import (calculate, voucher_key, INELIGIBLE_KEYWORDS,
                             creditor_group_allowed, creditor_name_allowed)
from ..engine.calc import (summarise, summarise_by_project, vendor_concentration,
                           summarise_portfolio, report_table, merged_config, DEFAULTS)
from ..engine.gstin import validate as validate_gstin
from ..engine import export as X
from ..invoice_rules import invoice_required
from ..scope_config import calculation_defaults
from ..portable_backup import application_tables, create_archive

router = APIRouter(prefix="/gst8020", tags=["gst8020"])

RESOLUTIONS = {
    "resolved_registered":   "Resolved — GSTIN confirmed, treat as Registered",
    "resolved_unregistered": "Resolved — supplier is genuinely unregistered",
    "resolved_exempt":       "Resolved — supply is GST-exempt, no GST expected",
    "wont_fix":              "No action — leave as is",
}
RESOLVED_STATUSES = set(RESOLUTIONS)


async def read_xlsx_upload(upload: UploadFile, label: str) -> bytes:
    """Read one workbook with a deterministic extension and size boundary."""
    filename = (upload.filename or "").strip()
    if not filename.lower().endswith(".xlsx"):
        raise R.IngestError(f"{label}: choose an .xlsx workbook.")
    content = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise R.IngestError(
            f"{label}: the file is larger than the {MAX_UPLOAD_MB} MB upload limit.")
    if not content:
        raise R.IngestError(f"{label}: the uploaded file is empty.")
    # XLSX is a ZIP package. Validate its structure and expanded size before
    # openpyxl parses XML, preventing renamed files and compressed ZIP bombs
    # from consuming unbounded memory on a shared deployment.
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as package:
            members = package.infolist()
            if not members or "[Content_Types].xml" not in package.namelist():
                raise R.IngestError(f"{label}: this is not a valid .xlsx workbook.")
            if len(members) > 20000:
                raise R.IngestError(f"{label}: the workbook contains too many internal files.")
            expanded_limit = min(MAX_UPLOAD_BYTES * 20, 512 * 1024 * 1024)
            if sum(member.file_size for member in members) > expanded_limit:
                raise R.IngestError(
                    f"{label}: the workbook expands beyond the safe processing limit.")
            if any(member.flag_bits & 0x1 for member in members):
                raise R.IngestError(f"{label}: password-protected workbooks are not supported.")
    except zipfile.BadZipFile as exc:
        raise R.IngestError(f"{label}: this is not a valid .xlsx workbook.") from exc
    return content


def company_key(value: str) -> str:
    return R.key(value)


def creditor_key(company_name: str, account_name: str) -> str:
    name = R.key(account_name)
    return f"{company_key(company_name)}|{name}" if company_key(company_name) else name


def source_companies(rows) -> list[str]:
    values = {}
    for row in rows:
        value = R.norm(row.get("Company_Name"))
        if value:
            values.setdefault(company_key(value), value)
    return list(values.values())


def known_companies(db: Session) -> list[str]:
    values = {R.norm(value) for (value,) in db.execute(
        select(Run.company_name).where(Run.company_name != "").distinct()) if R.norm(value)}
    values.update(R.norm(value) for (value,) in db.execute(
        select(Creditor.company_name).where(Creditor.company_name != "").distinct()) if R.norm(value))
    return sorted(values, key=str.casefold)


def known_projects(db: Session) -> list[str]:
    values = {R.norm(value) for (value,) in db.execute(
        select(Run.project_name).where(Run.project_name != "").distinct()) if R.norm(value)}
    values.update(R.norm(value) for (value,) in db.execute(
        select(RunRow.project).where(RunRow.project != "").distinct()) if R.norm(value))
    values.discard("All projects")
    return sorted(values, key=str.casefold)


def assessment_year_for(financial_year: str) -> str:
    start = int(financial_year.split("-")[0]) + 1
    return f"{start}-{start + 1}"


def normalise_assessment_year(value: str) -> str:
    match = re.fullmatch(r"\s*(\d{4})\s*[-/]\s*(\d{2}|\d{4})\s*", value or "")
    if not match:
        return ""
    start = int(match.group(1))
    end = int(match.group(2))
    if end < 100:
        end += (start // 100) * 100
    return f"{start}-{end}" if end == start + 1 else ""


def filter_company(rows, selected: str, label: str):
    available = source_companies(rows)
    if not available:
        raise R.IngestError(f"{label}: no company identity was found in the banner or Company_Name column.")
    wanted = company_key(selected)
    if wanted not in {company_key(item) for item in available}:
        raise R.IngestError(
            f"{label}: {selected!r} is not present. Available: {', '.join(available)}.")
    return [row for row in rows if company_key(row.get("Company_Name")) == wanted]


def creditors_with_manual_updates(db: Session, imported, company_name: str = ""):
    """Overlay audited application-master GSTIN corrections on a source export.

    The uploaded workbook remains the base. A deliberately saved manual value
    wins for that supplier, and a manual supplier missing from the workbook is
    added as a Sundry Creditor fallback for party matching.
    """
    manual = {}
    manual_stmt = select(Creditor).where(
        Creditor.source == "manual", Creditor.gstin != "",
        Creditor.company_name.in_((company_name, "")))
    for row in db.scalars(manual_stmt):
        key = creditor_key(company_name, row.account_name)
        # Legacy/global corrections remain a fallback after the company-aware
        # schema migration; an explicit company correction wins on the same key.
        if key not in manual or row.company_name == company_name:
            manual[key] = row
    effective, present, applied = [], set(), 0
    for source in imported:
        item = dict(source)
        key = creditor_key(company_name, item.get("Account_Name"))
        present.add(key)
        correction = manual.get(key)
        if correction:
            item["GSTIN"] = correction.gstin
            if not R.norm(item.get("PAN_no")):
                item["PAN_no"] = correction.pan
            applied += 1
        effective.append(item)
    for key, correction in manual.items():
        if key not in present:
            effective.append({
                "Company_Name": company_name,
                "Account_Name": correction.account_name,
                "Group_Name": correction.group_name or "Sundry Creditors",
                "GSTIN": correction.gstin,
                "PAN_no": correction.pan,
            })
            applied += 1
    return effective, applied


# ------------------------------------------------------------------ settings

def load_config(db: Session) -> dict:
    row = db.get(Setting, "gst8020.config")
    cfg = merged_config(json.loads(row.value) if row and row.value else {})
    # Historical settings may contain a user-entered list. The source script,
    # not that setting, now controls keyword classification for every new run.
    cfg["ineligible_keywords"] = INELIGIBLE_KEYWORDS.copy()
    return cfg


def save_config(db: Session, cfg: dict, user: User):
    row = db.get(Setting, "gst8020.config")
    before = json.loads(row.value) if row and row.value else {}
    if not row:
        row = Setting(key="gst8020.config")
        db.add(row)
    row.value = json.dumps(cfg)
    row.updated_by_id = user.id
    audit(db, user, "update_masters", "settings", "gst8020.config", before=before, after=cfg)


def ctx(request, user, **kw):
    base = {"user": user, "solutions": SOLUTIONS, "module": "gst8020",
            "resolutions": RESOLUTIONS}
    base.update(kw)
    return base


# ---------------------------------------------------------------- overview

@router.get("", response_class=HTMLResponse)
def overview(request: Request, assessment_year: str = "", company: str = "",
             project: str = "", calculation: int = 0,
             user: User = Depends(require_user), db: Session = Depends(get_db)):
    active = list(db.scalars(select(Run).where(Run.status != "superseded")
                             .order_by(Run.created_at.desc())))
    years = sorted({r.display_assessment_year for r in active}, reverse=True)
    if assessment_year not in years:
        assessment_year = ""
    year_runs = [r for r in active if not assessment_year or r.display_assessment_year == assessment_year]
    companies = sorted({r.company_name for r in year_runs if r.company_name})
    if not assessment_year or company not in companies:
        company = ""
    company_runs = [r for r in year_runs if not company or r.company_name == company]
    projects = sorted({r.display_project for r in company_runs})
    if not company or project not in projects:
        project = ""
    project_runs = [r for r in company_runs if not project or r.display_project == project]
    if not project or calculation not in {r.id for r in project_runs}:
        calculation = 0
    runs = [r for r in project_runs if not calculation or r.id == calculation]
    cfg = load_config(db)
    fy_rows = fy_summary(db, cfg, runs)
    open_rect = db.scalar(
        select(func.count(Rectification.id))
        .where(Rectification.status.in_(("open", "in_progress")),
               Rectification.run_id.in_([r.id for r in runs]))) or 0
    process = company_health(db, cfg, user.id, runs)
    return templates.TemplateResponse(request, "gst/overview.html", ctx(
        request, user, runs=runs, fy=fy_rows, cfg=cfg, open_rect=open_rect,
        process=process, years=years, companies=companies, projects=projects,
        calculations=project_runs, selected_year=assessment_year, selected_company=company,
        selected_project=project, selected_calculation=calculation, has_any_runs=bool(active),
        creditor_count=db.scalar(select(func.count(Creditor.id))) or 0,
        flash=request.session.pop("flash", None)))


def fy_summary(db: Session, cfg: dict, selected_runs=None):
    """Year-to-date position per financial year and project.

    The 80% test is a financial-year, project-wise test, so month-end figures
    are only an indicator: this is the number that decides the position.
    """
    runs = selected_runs if selected_runs is not None else list(db.scalars(
        select(Run).where(Run.status != "superseded").order_by(Run.period_start)))
    by_fy = defaultdict(list)
    for r in runs:
        by_fy[r.financial_year].append(r)
    out = []
    for fy, rs in sorted(by_fy.items(), reverse=True):
        rows_by_run = {r.id: run_rows(db, r.id) for r in rs}
        rows = [item for r in rs for item in rows_by_run[r.id]]
        total = summarise_portfolio(rows, cfg)
        months = [{"run": r, "s": summarise_portfolio(rows_by_run[r.id], cfg)} for r in rs]
        company_rows = defaultdict(list)
        for r in rs:
            company_rows[r.company_name or "(legacy company)"].extend(rows_by_run[r.id])
        out.append({"fy": fy, "runs": rs, "total": total,
                    "projects": summarise_by_project(rows, cfg), "months": months,
                    "companies": {name: summarise_portfolio(items, cfg)
                                  for name, items in sorted(company_rows.items())}})
    return out


def company_health(db: Session, cfg: dict, user_id: int, selected_runs=None) -> dict:
    """Current process health by company, based on each company's latest run."""
    active = sorted(selected_runs, key=lambda r: (r.company_name, r.period_start, r.created_at), reverse=True) if selected_runs is not None else list(db.scalars(select(Run).where(Run.status != "superseded")
                             .order_by(Run.company_name, Run.period_start.desc(),
                                       Run.created_at.desc())))
    grouped = defaultdict(list)
    for run in active:
        grouped[run.company_name or "(legacy company)"].append(run)
    companies = []
    for company, runs in sorted(grouped.items()):
        latest = runs[0]
        stats = summarise_portfolio(run_rows(db, latest.id), cfg)
        open_reviews = db.scalar(select(func.count(Rectification.id)).where(
            Rectification.run_id.in_([run.id for run in runs]),
            Rectification.status.in_(("open", "in_progress")))) or 0
        bill_rows = list(db.scalars(select(RunRow).where(
            RunRow.run_id == latest.id, RunRow.bill_no != "")))
        required_bills = {row.bill_no for row in bill_rows if invoice_required(row)}
        bills = len(required_bills)
        linked = db.scalar(select(func.count(func.distinct(InvoiceLink.bill_no))).where(
            InvoiceLink.run_id == latest.id, InvoiceLink.bill_no.in_(required_bills),
            or_(InvoiceLink.user_id == user_id, InvoiceLink.is_manual.is_(True)),
            InvoiceLink.removed.is_(False))) or 0
        coverage = (linked / bills * 100) if bills else 100.0
        if open_reviews or stats["pct"] < cfg["threshold_pct"]:
            health = "Attention"
        elif latest.status == "draft":
            health = "In progress"
        else:
            health = "Healthy"
        companies.append({"company": company, "latest": latest, "runs": len(runs),
                          "stats": stats, "open_reviews": open_reviews,
                          "invoice_bills": bills, "invoice_linked": linked,
                          "invoice_coverage": coverage, "health": health})
    return {
        "companies": companies,
        "healthy": sum(item["health"] == "Healthy" for item in companies),
        "attention": sum(item["health"] == "Attention" for item in companies),
        "open_reviews": sum(item["open_reviews"] for item in companies),
    }


@router.get("/year", response_class=HTMLResponse)
def year_view(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    cfg = load_config(db)
    return templates.TemplateResponse(request, "gst/year.html",
                                      ctx(request, user, fy=fy_summary(db, cfg), cfg=cfg))


def selected_period_runs(db: Session, financial_year: str, start: str, end: str,
                         include_drafts: bool):
    try:
        start_date = dt.date.fromisoformat(f"{start}-01")
        end_date = dt.date.fromisoformat(f"{end}-01")
    except ValueError as exc:
        raise HTTPException(400, "Choose valid start and end months.") from exc
    if start_date > end_date:
        raise HTTPException(400, "The start month must not be after the end month.")
    expected_fy = (f"{start_date.year}-{start_date.year + 1}" if start_date.month >= 4
                   else f"{start_date.year - 1}-{start_date.year}")
    end_fy = (f"{end_date.year}-{end_date.year + 1}" if end_date.month >= 4
              else f"{end_date.year - 1}-{end_date.year}")
    if expected_fy != financial_year or end_fy != financial_year:
        raise HTTPException(400, "The selected months must stay within one financial year.")
    stmt = select(Run).where(
        Run.financial_year == financial_year,
        Run.status != "superseded",
        Run.period_start >= start_date,
        Run.period_start <= end_date,
    )
    if not include_drafts:
        stmt = stmt.where(Run.status == "frozen")
    return list(db.scalars(stmt.order_by(Run.period_start, Run.id)))


@router.get("/period", response_class=HTMLResponse)
def period_view(request: Request, fy: str = "", start: str = "", end: str = "",
                include_drafts: bool = False, user: User = Depends(require_user),
                db: Session = Depends(get_db)):
    active = list(db.scalars(select(Run).where(Run.status != "superseded")
                             .order_by(Run.period_start)))
    years = sorted({run.financial_year for run in active}, reverse=True)
    fy = fy or (years[0] if years else "")
    available = [run for run in active if run.financial_year == fy]
    if available:
        start = start or min(run.period_start for run in available).strftime("%Y-%m")
        end = end or max(run.period_start for run in available).strftime("%Y-%m")
    runs = (selected_period_runs(db, fy, start, end, include_drafts)
            if fy and start and end else [])
    rows = []
    company_rows = defaultdict(list)
    for run in runs:
        items = run_rows(db, run.id)
        rows.extend(items)
        company_rows[run.company_name or "(legacy company)"].extend(items)
    cfg = load_config(db)
    return templates.TemplateResponse(request, "gst/period.html", ctx(
        request, user, years=years, fy=fy, start=start, end=end,
        include_drafts=include_drafts, runs=runs,
        stats=summarise_portfolio(rows, cfg) if rows else None,
        companies={name: summarise_portfolio(items, cfg)
                   for name, items in sorted(company_rows.items())},
        projects=summarise_by_project(rows, cfg) if rows else {}, cfg=cfg))


@router.get("/period/export.xlsx")
def export_period(fy: str, start: str, end: str, include_drafts: bool = False,
                  user: User = Depends(require_user), db: Session = Depends(get_db)):
    runs = selected_period_runs(db, fy, start, end, include_drafts)
    if not runs:
        raise HTTPException(404, "No qualifying calculations exist in the selected period.")
    buf = X.build_period_workbook(db, runs, load_config(db))
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 f'attachment; filename="80-20_{start}_to_{end}.xlsx"'})


# ------------------------------------------------------------------ new run

@router.post('/new/upload/start', dependencies=[Depends(require_csrf)])
def workbook_upload_start(user: User = Depends(require_editor), db: Session = Depends(get_db)):
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
    db.execute(delete(BackupTransfer).where(BackupTransfer.kind == 'workbook', BackupTransfer.created_at < cutoff))
    token = secrets.token_urlsafe(32)
    db.add(BackupTransfer(token=token, owner_id=user.id, kind='workbook', content=b''))
    db.commit()
    return {'token': token, 'chunk_size': 1024 * 1024}


@router.post('/new/upload/chunk', dependencies=[Depends(require_csrf)])
async def workbook_upload_chunk(token: str = Form(...), offset: int = Form(...),
                                chunk: UploadFile = File(...), user: User = Depends(require_editor),
                                db: Session = Depends(get_db)):
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
    item = db.scalar(select(BackupTransfer).where(BackupTransfer.token == token,
        BackupTransfer.kind == 'workbook', BackupTransfer.owner_id == user.id,
        BackupTransfer.created_at >= cutoff).with_for_update())
    if not item:
        raise HTTPException(404, 'Upload expired. Please start again.')
    data = await chunk.read(1024 * 1024 + 1)
    if not data or len(data) > 1024 * 1024 or offset != len(item.content) or offset + len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, 'Invalid upload chunk or file is too large.')
    item.content = item.content + data
    db.commit()
    return {'received': len(item.content)}

@router.get("/new", response_class=HTMLResponse)
def new_run_form(request: Request, user: User = Depends(require_editor),
                 db: Session = Depends(get_db)):
    configured_companies = calculation_defaults()
    return templates.TemplateResponse(request, "gst/new.html",
                                      ctx(request, user, cfg=load_config(db),
                                          companies=list(dict.fromkeys([*configured_companies, *known_companies(db)])),
                                          configured_companies=configured_companies, cloud_upload=IS_VERCEL,
                                          projects=known_projects(db),
                                          assessment_years=sorted({
                                              run.display_assessment_year for run in
                                              db.scalars(select(Run))}, reverse=True)))


@router.post("/new", response_class=HTMLResponse, dependencies=[Depends(require_csrf)])
async def new_run(request: Request,
                  daybook: UploadFile | None = File(None),
                  voucher: UploadFile | None = File(None),
                  creditors: UploadFile | None = File(None),
                  daybook_token: str = Form(''), voucher_token: str = Form(''), creditors_token: str = Form(''),
                  daybook_name: str = Form(''), voucher_name: str = Form(''), creditors_name: str = Form(''),
                  assessment_year: str = Form(""),
                  company_name: str = Form(""),
                  project_name: str = Form("All projects"),
                  label: str = Form(""),
                  user: User = Depends(require_editor), db: Session = Depends(get_db)):
    cfg = load_config(db)
    configured_companies = calculation_defaults()
    def reject(message: str, status_code: int = 400):
        return templates.TemplateResponse(request, "gst/new.html",
            ctx(request, user, cfg=cfg, error=message, companies=list(dict.fromkeys([*configured_companies, *known_companies(db)])),
                configured_companies=configured_companies, cloud_upload=IS_VERCEL,
                projects=known_projects(db), assessment_years=[],
                selected_assessment_year=assessment_year,
                selected_company=company_name, selected_project=project_name,
                selected_label=label), status_code=status_code)
    try:
        if any((daybook_token, voucher_token, creditors_token)):
            tokens = (daybook_token, voucher_token, creditors_token)
            if not all(tokens) or len(set(tokens)) != 3:
                return reject('All three files must be uploaded separately.')
            cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
            uploads = []
            for token, name in zip(tokens, (daybook_name, voucher_name, creditors_name)):
                item = db.scalar(select(BackupTransfer).where(BackupTransfer.token == token,
                    BackupTransfer.kind == 'workbook', BackupTransfer.owner_id == user.id,
                    BackupTransfer.created_at >= cutoff).with_for_update())
                if not item or not item.content:
                    return reject('A file upload expired. Please select the files and try again.')
                uploads.append(UploadFile(file=io.BytesIO(item.content), filename=name[:255]))
                db.delete(item)
            daybook, voucher, creditors = uploads
        if not all((daybook, voucher, creditors)):
            return reject('Select all three workbook files.')
        db_rows = R.read_daybook(io.BytesIO(await read_xlsx_upload(daybook, "Day Book Register")))
        sv_rows = R.read_voucher(io.BytesIO(await read_xlsx_upload(voucher, "Search Voucher")))
        imported = R.read_creditors(io.BytesIO(
            await read_xlsx_upload(creditors, "Creditors Details")))
    except R.IngestError as e:
        return reject(str(e))
    all_companies = {company_key(value): value for rows in (db_rows, sv_rows, imported)
                     for value in source_companies(rows)}
    selected_company = R.norm(company_name)
    if not selected_company:
        if len(all_companies) != 1:
            return reject("Choose the company to calculate. The uploaded files contain: "
                          + ", ".join(sorted(all_companies.values())))
        selected_company = next(iter(all_companies.values()))
    else:
        selected_company = all_companies.get(company_key(selected_company), selected_company)
    # Preserve one display identity across months even if a later Tally banner
    # changes only case or spacing. Filtering remains key-based below.
    known_by_key = {company_key(value): value for value in known_companies(db)}
    selected_company = known_by_key.get(company_key(selected_company), selected_company)
    try:
        db_rows = filter_company(db_rows, selected_company, "Day Book Register")
        sv_rows = filter_company(sv_rows, selected_company, "Search Voucher")
        imported = filter_company(imported, selected_company, "Creditors Details")
    except R.IngestError as exc:
        return reject(str(exc))
    company_name = selected_company
    selected_project = R.norm(project_name) or "All projects"
    available_projects = {R.key(row.get("Cost_Centre")): R.norm(row.get("Cost_Centre"))
                          for row in db_rows if R.norm(row.get("Cost_Centre"))}
    if R.key(selected_project) != R.key("All projects"):
        project_key = R.key(selected_project)
        if project_key not in available_projects:
            return reject(
                f"Project {selected_project!r} is not present in the selected company's Day Book. "
                f"Available projects: {', '.join(sorted(available_projects.values())) or 'none'}.")
        selected_project = available_projects[project_key]
        db_rows = [row for row in db_rows if R.key(row.get("Cost_Centre")) == project_key]
    # Do not turn a missing/renamed numeric column or uncached text value into
    # a credible-looking zero-spend month.  The approved script expects typed
    # Excel numbers; blanks within a populated amount column still mean zero.
    for source_label, source_rows, fields in (
        ("Day Book", db_rows, ("Debit", "Credit")),
        ("Search Voucher", sv_rows, ("Debit_Amount", "Credit_Amount")),
    ):
        if not any(r.get(field) not in (None, "") for r in source_rows for field in fields):
            return reject(f"{source_label}: both amount columns are empty. Check the Tally export.")
        for number, row in enumerate(source_rows, 1):
            for field in fields:
                value = row.get(field)
                if value not in (None, "") and (isinstance(value, bool) or
                        not isinstance(value, (int, float)) or not math.isfinite(value)):
                    return reject(f"{source_label}: {field} on data row {number} is not an Excel number.")
    approved = [r for r in sv_rows if str(r.get("Status", "")).strip().lower() == "approved"]
    if not approved:
        return reject("Search Voucher has no Approved rows. Check the file and Status column.")
    if any(R.parse_date(r.get("Voucher_Date")) is None for r in approved):
        return reject("Every Approved Search Voucher row needs a valid Voucher_Date.")
    # A monthly run must contain one calendar month.  Check before touching
    # shared masters, including when the requested month is already frozen.
    dates = [R.parse_date(r.get("Date")) for r in db_rows]
    if any(d is None for d in dates):
        return reject("Every Day Book row needs a valid Date.")
    months = {(d.year, d.month) for d in dates}
    if len(months) != 1:
        return reject("The Day Book contains more than one calendar month. Upload one month at a time.")
    only_date = dates[0]
    requested_period = only_date.strftime("%b-%y")
    requested_fy = f"{only_date.year}-{only_date.year + 1}" if only_date.month >= 4 else f"{only_date.year - 1}-{only_date.year}"
    expected_assessment_year = assessment_year_for(requested_fy)
    selected_assessment_year = normalise_assessment_year(assessment_year)
    if assessment_year and not selected_assessment_year:
        return reject("Enter the Assessment Year as YYYY-YYYY, for example 2027-2028.")
    selected_assessment_year = selected_assessment_year or expected_assessment_year
    if selected_assessment_year != expected_assessment_year:
        return reject(
            f"The Day Book period belongs to Assessment Year {expected_assessment_year}, "
            f"not {selected_assessment_year}.")
    assessment_year = selected_assessment_year
    project_name = selected_project
    if db.scalar(select(Run).where(Run.period_month == requested_period,
                                    Run.financial_year == requested_fy,
                                    Run.company_name == company_name,
                                    Run.project_name == project_name,
                                    Run.status == "frozen")):
        return reject(
            f"{assessment_year} / {company_name} / {project_name}: "
            f"{requested_period} is frozen. "
            "No replacement calculation can be created.", 409)
    requested_label = label.strip()
    if requested_label and db.scalar(select(Run.id).where(
            func.lower(Run.label) == requested_label.lower())):
        return reject("That calculation label has already been used. Enter a unique label for this draft.", 409)

    # The legacy script always calculates from the supplied three workbooks.
    # The shared master is refreshed for workflow use, but is never substituted
    # for this run's source export (which would make identical inputs drift).
    effective_creditors, manual_gstin_count = creditors_with_manual_updates(
        db, imported, company_name)
    try:
        result = calculate(db_rows, sv_rows, effective_creditors, cfg)
    except (ValueError, TypeError) as e:
        return reject(f"Calculation stopped because an input value is invalid: {e}")
    rows = result["rows"]
    if not rows:
        return reject("No reportable lines came out of these files with the current filters. "
                      "Check the included Fixed Group Names under Masters.")
    approved_keys = {
        voucher_key(R.parse_date(r["Voucher_Date"]), r.get("Voucher_Type"), r.get("Voucher_No"))
        for r in approved
    }
    unmatched = {r["voucher_id"] for r in rows} - approved_keys
    if unmatched:
        examples = ", ".join(sorted(unmatched)[:3])
        return reject(f"{len(unmatched)} reportable voucher(s) are missing from Approved Search Voucher rows. "
                      f"Check that the three exports cover the same month. Examples: {examples}.")

    period = rows[0]["month"]
    first_date = min(r["voucher_date"] for r in rows)
    fy = rows[0]["year"]

    _, _, creditor_import = import_creditors(db, imported, user, cfg, company_name)
    notices = []
    if manual_gstin_count:
        notices.append(f"{manual_gstin_count} saved manual GSTIN correction(s) were applied")
    if creditor_import["excluded"]:
        notices.append(f'{creditor_import["excluded"]} non-creditor ledger row(s) were excluded')
    if creditor_import["duplicates"]:
        notices.append(f'{len(creditor_import["duplicates"])} duplicate supplier name(s) were reviewed')
    if creditor_import["conflicts"]:
        notices.append(f'{len(creditor_import["conflicts"])} supplier name(s) have multiple GSTINs')
    if creditor_import["invalid_gstins"]:
        notices.append(f'{creditor_import["invalid_gstins"]} GSTIN value(s) failed validation')
    if notices:
        request.session["flash"] = ". ".join(notices) + ". See the rectification and data-quality views."

    # An earlier draft for the same month is kept, but superseded.
    for old in db.scalars(select(Run).where(Run.period_month == period,
                                            Run.financial_year == fy,
                                            Run.company_name == company_name,
                                            Run.project_name == project_name,
                                            Run.status == "draft")):
        changed = db.execute(update(Run).where(Run.id == old.id, Run.status == "draft")
                             .values(status="superseded")).rowcount
        if changed != 1:
            db.rollback()
            return templates.TemplateResponse(request, "gst/new.html", ctx(
                request, user, cfg=cfg,
                error="This month changed while the upload was running. Please refresh and retry."),
                status_code=409)
        audit(db, user, "supersede_run", "run", old.id, detail=f"replaced by a new {period} run")

    stats = summarise_portfolio(rows, cfg)
    stats["by_project"] = summarise_by_project(rows, cfg)
    run_label = requested_label or f"{period} calculation {dt.datetime.now():%Y%m%d-%H%M%S-%f}"
    run = Run(label=run_label, company_name=company_name,
              assessment_year=assessment_year, project_name=project_name,
              period_month=period, period_start=first_date.replace(day=1), financial_year=fy,
              created_by_id=user.id,
              source_files=json.dumps({"daybook": daybook.filename, "voucher": voucher.filename,
                                       "creditors": creditors.filename}),
              config_snapshot=json.dumps(cfg), stats=json.dumps(stats, default=str))
    db.add(run)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return templates.TemplateResponse(request, "gst/new.html", ctx(
            request, user, cfg=cfg,
            error="Another calculation for this assessment year, company, project and month was created concurrently. Please refresh."),
            status_code=409)

    for r in rows:
        db.add(RunRow(run_id=run.id, voucher_id=r["voucher_id"], head=r["head"], year=r["year"],
                      month=r["month"], voucher_date=r["voucher_date"],
                      voucher_type=r["voucher_type"], voucher_no=r["voucher_no"],
                      bill_no=r["bill_no"][:60], bill_date=r["bill_date"], project=r["project"][:120],
                      narration=r["source_narration"], account_head=r["account_head"][:160],
                      account_name=r["account_name"][:200], ledger=r["ledger"][:200],
                      ledger_raw=r["ledger_raw"][:200], gstin=r["gstin"][:20],
                      debit=r["debit"], credit=r["credit"], closing=r["closing"],
                      formula_key=r["formula_key"][:60], eligibility=r["eligibility"],
                      gst_status=r["gst_status"], rcm=r["rcm"],
                      party_kind=r["party_kind"][:40], party_source=r["party_source"][:60],
                      flags=r["flags"]))

    # The golden script de-duplicates on (voucher, issue), not voucher alone.
    for item in result["rectifications"]:
        prior = db.scalar(select(Rectification)
                          .join(Run, Rectification.run_id == Run.id)
                          .where(Rectification.voucher_id == item["voucher_id"],
                                 Rectification.reason == item["reason"],
                                 Run.company_name == company_name,
                                 Rectification.status.in_(tuple(RESOLVED_STATUSES)))
                          .order_by(Rectification.resolved_at.desc()))
        db.add(Rectification(run_id=run.id, voucher_id=item["voucher_id"],
                             ledger=item["ledger"][:200], account_name=item["account_name"][:200],
                             project=item["project"][:120], amount=item["amount"],
                             reason=item["reason"], suggestions=item.get("suggestions", ""),
                             status=prior.status if prior else "open",
                             resolution_note=(f"Carried forward from {prior.voucher_id}: "
                                              f"{prior.resolution_note}") if prior else "",
                             assigned_to_id=prior.assigned_to_id if prior else None))

    audit(db, user, "create_run", "run", run.id,
          after={"assessment_year": assessment_year, "company": company_name,
                 "project": project_name, "period": period, "rows": len(rows),
                 "pct": round(stats["pct"], 2)},
          detail=f"{daybook.filename} + {voucher.filename}")
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return templates.TemplateResponse(request, "gst/new.html", ctx(
            request, user, cfg=cfg,
            error="This month changed while the upload was running. Please refresh."),
            status_code=409)
    notices, backup_errors = [], []
    if IS_VERCEL:
        notices.append("Download a backup from Administration and save it in Google Drive. Download the Excel report if needed.")
    else:
        try:
            notices.append(backup_after_run()[1])
        except (OSError, RuntimeError, ValueError) as exc:
            backup_errors.append(f"database backup: {exc}")
        try:
            export_name = (f"80-20_{run.period_start:%Y-%m}_{run.id}_"
                           f"{dt.datetime.now():%Y%m%d-%H%M%S}.xlsx")
            notices.append(archive_excel_after_run(
                X.build_workbook(db, run).getvalue(), export_name)[1])
        except (OSError, RuntimeError, ValueError) as exc:
            backup_errors.append(f"Excel report backup: {exc}")
    request.session["backup_notice"] = " ".join(notices + (
        ["Calculation saved, but automatic backup FAILED — " + "; ".join(backup_errors)]
        if backup_errors else []))
    # A successful calculation enters the single guided review table directly.
    return RedirectResponse(f"/gst8020/runs/{run.id}/review", status_code=303)


def import_creditors(db: Session, imported, user: User, cfg=None, company_name: str = ""):
    """Refresh the master from an export without losing manual corrections.

    The Tally export can hold the same supplier more than once. Duplicate rows
    are grouped, conflicting GSTINs are never resolved by row order, and mixed
    non-creditor groups in the replacement export are excluded and reported.
    """
    cfg = cfg or {}
    allowlist = cfg.get("creditor_group_allowlist", ["Sundry Creditors"])
    added = updated = excluded = invalid_gstins = 0
    duplicates, conflicts = [], []
    grouped = defaultdict(list)
    mixed_registration_export = any(
        "State_Code" in row or ("Company_Name" in row and not row.get("_Company_From_Banner"))
        for row in imported)
    for c in imported:
        name = R.norm(c.get("Account_Name"))
        if not name:
            continue
        if (mixed_registration_export
                and not creditor_group_allowed(c.get("Group_Name"), allowlist)):
            excluded += 1
            continue
        if mixed_registration_export and not creditor_name_allowed(name):
            excluded += 1
            continue
        k = creditor_key(company_name, name)
        grouped[k].append(c)

    # Fetch existing suppliers in batches rather than one network round trip
    # per supplier; this keeps the same merge rules with a remote database.
    existing = {}
    keys = list(grouped)
    for start in range(0, len(keys), 500):
        for creditor in db.scalars(select(Creditor).where(Creditor.name_key.in_(keys[start:start + 500]))):
            existing[creditor.name_key] = creditor
    for k, source_rows in grouped.items():
        name = R.norm(source_rows[0].get("Account_Name"))
        gstins = list(dict.fromkeys(R.norm(c.get("GSTIN")).upper()
                                    for c in source_rows if R.norm(c.get("GSTIN"))))
        pans = [R.norm(c.get("PAN_no")) for c in source_rows if R.norm(c.get("PAN_no"))]
        legal_names = [R.norm(c.get("Legal_Cheque_Name")) for c in source_rows
                       if R.norm(c.get("Legal_Cheque_Name"))]
        if len(source_rows) > 1:
            duplicates.append(name)
        if len(gstins) > 1:
            conflicts.append(name)
        invalid_gstins += sum(validate_gstin(g, pans[0] if pans else "")[0] != "ok"
                              for g in gstins)

        row = existing.get(k)
        if row is None:
            row = Creditor(name_key=k, account_name=name, company_name=company_name)
            db.add(row)
            added += 1
        else:
            updated += 1
        row.legal_name = legal_names[0] if legal_names else ""
        row.group_name = R.norm(source_rows[0].get("Group_Name"))
        row.pan = pans[0] if pans else ""
        # A GSTIN filled in here by the accounts team is not overwritten by a
        # blank or an ambiguous set in the next export. Imported records do not
        # silently retain an arbitrary first GSTIN when the source conflicts.
        if len(gstins) == 1 and row.source != "manual":
            row.gstin = gstins[0]
            row.source = "import"
        elif len(gstins) > 1 and row.source != "manual":
            row.gstin = ""
        row.gstin_valid = validate_gstin(row.gstin, row.pan)[0] if row.gstin else ""
    audit(db, user, "import_creditors", "creditor", "",
          after={"company": company_name, "added": added, "updated": updated, "excluded": excluded,
                 "duplicate_names": len(duplicates), "conflicting_names": len(conflicts),
                 "invalid_gstins": invalid_gstins},
          detail=("Duplicates: " + ", ".join(duplicates[:10]) + "; conflicts: "
                  + ", ".join(conflicts[:10])).strip("; "))
    return added, updated, {
        "excluded": excluded, "duplicates": duplicates, "conflicts": conflicts,
        "invalid_gstins": invalid_gstins,
    }


# ------------------------------------------------------------------ run view

def get_run(db, run_id) -> Run:
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "That calculation run no longer exists.")
    return run


def run_rows(db, run_id):
    return [dict(id=x.id, voucher_id=x.voucher_id, head=x.head, project=x.project, month=x.month,
                 eligibility=x.eligibility, gst_status=x.gst_status, closing=x.closing,
                 ledger=x.ledger, gstin=x.gstin, bill_no=x.bill_no) for x in
            db.scalars(select(RunRow).where(RunRow.run_id == run_id))]


@router.get("/runs/{run_id}", response_class=HTMLResponse)
def run_detail(request: Request, run_id: int, user: User = Depends(require_user),
               db: Session = Depends(get_db)):
    run = get_run(db, run_id)
    cfg = merged_config(json.loads(run.config_snapshot or "{}"))
    rows = run_rows(db, run_id)
    stats = summarise_portfolio(rows, cfg)
    open_rect = db.scalar(select(func.count(Rectification.id))
                          .where(Rectification.run_id == run_id,
                                 Rectification.status.in_(("open", "in_progress")))) or 0
    backup_notice = request.session.pop("backup_notice", None)
    flash = request.session.pop("flash", None)
    return templates.TemplateResponse(request, "gst/run.html", ctx(
        request, user, run=run, stats=stats, cfg=cfg, table=report_table(rows, cfg),
        projects=summarise_by_project(rows, cfg), open_rect=open_rect,
        files=json.loads(run.source_files or "{}"), backup_notice=backup_notice, flash=flash))


@router.get("/runs/{run_id}/review", response_class=HTMLResponse)
def run_review(request: Request, run_id: int, q: str = "", review: str = "all",
               page: int = Query(1, ge=1), user: User = Depends(require_user),
               db: Session = Depends(get_db)):
    """One table for calculation review, decisions and invoice evidence."""
    run = get_run(db, run_id)
    rectifications = list(db.scalars(select(Rectification).where(
        Rectification.run_id == run_id).order_by(Rectification.id)))
    rect_by_voucher = defaultdict(list)
    for item in rectifications:
        rect_by_voucher[item.voucher_id].append(item)
    open_vouchers = {item.voucher_id for item in rectifications
                     if item.status in ("open", "in_progress")}

    stmt = select(RunRow).where(RunRow.run_id == run_id)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(RunRow.ledger.ilike(like) | RunRow.account_name.ilike(like) |
                          RunRow.voucher_id.ilike(like) | RunRow.voucher_no.ilike(like) |
                          RunRow.bill_no.ilike(like) | RunRow.project.ilike(like) |
                          RunRow.gstin.ilike(like))
    rows = list(db.scalars(stmt.order_by(RunRow.voucher_date, RunRow.id)))

    def review_state(row):
        items = rect_by_voucher.get(row.voucher_id, ())
        if any(item.status in ("open", "in_progress") for item in items):
            return "open"
        return "resolved" if items else "clear"

    if review in {"open", "resolved", "clear"}:
        rows = [row for row in rows if review_state(row) == review]
    # Put actionable rows first without changing the canonical stored order.
    rows.sort(key=lambda row: ({"open": 0, "resolved": 1, "clear": 2}[review_state(row)],
                               row.voucher_date or dt.date.min, row.id))
    total = len(rows)
    per = 100
    pages = max(1, -(-total // per))
    page = min(page, pages)
    page_rows = rows[(page - 1) * per:page * per]

    links_by_bill = defaultdict(list)
    for link in db.scalars(select(InvoiceLink).where(
            InvoiceLink.run_id == run_id,
            or_(InvoiceLink.user_id == user.id, InvoiceLink.is_manual.is_(True)),
            InvoiceLink.removed.is_(False)).order_by(InvoiceLink.bill_no,
                                                      InvoiceLink.file_name)):
        links_by_bill[link.bill_no].append(link)
    users = list(db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.name)))
    counts = {"open": 0, "resolved": 0, "clear": 0}
    all_rows = list(db.scalars(select(RunRow).where(RunRow.run_id == run_id)))
    for row in all_rows:
        counts[review_state(row)] += 1
    all_bills = {row.bill_no for row in all_rows if row.bill_no}
    required_bills = {row.bill_no for row in all_rows if invoice_required(row)}
    cash_bills = all_bills - required_bills
    return templates.TemplateResponse(request, "gst/review.html", ctx(
        request, user, run=run, rows=page_rows, rect_by_voucher=rect_by_voucher,
        open_vouchers=open_vouchers, links_by_bill=links_by_bill, cash_bills=cash_bills,
        users=users,
        counts=counts, review=review,
        q=q, total=total, page=page, pages=pages,
        flash=request.session.pop("flash", None)))


@router.get("/runs/{run_id}/rows", response_class=HTMLResponse)
def run_table(request: Request, run_id: int, q: str = "", status: str = "", elig: str = "",
              project: str = "", flagged: str = "", page: int = Query(1, ge=1),
              user: User = Depends(require_user), db: Session = Depends(get_db)):
    run = get_run(db, run_id)
    stmt = select(RunRow).where(RunRow.run_id == run_id)
    if status:
        stmt = stmt.where(RunRow.gst_status == status)
    if elig:
        stmt = stmt.where(RunRow.eligibility == elig)
    if project:
        stmt = stmt.where(RunRow.project == project)
    if flagged:
        stmt = stmt.where(RunRow.flags != "")
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(RunRow.ledger.ilike(like) | RunRow.account_name.ilike(like) |
                          RunRow.voucher_id.ilike(like) | RunRow.narration.ilike(like) |
                          RunRow.gstin.ilike(like) | RunRow.bill_no.ilike(like))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    per = 100
    rows = list(db.scalars(stmt.order_by(RunRow.voucher_date, RunRow.id)
                           .offset((page - 1) * per).limit(per)))
    bill_links = dict(db.execute(select(InvoiceLink.bill_no, func.count(InvoiceLink.id)).where(
        InvoiceLink.run_id == run_id,
        or_(InvoiceLink.user_id == user.id, InvoiceLink.is_manual.is_(True)),
        InvoiceLink.removed.is_(False)).group_by(InvoiceLink.bill_no)).all())
    projects = [p for (p,) in db.execute(select(RunRow.project).where(RunRow.run_id == run_id)
                                         .distinct().order_by(RunRow.project))]
    return templates.TemplateResponse(request, "gst/rows.html", ctx(
        request, user, run=run, rows=rows, total=total, page=page, per=per,
        pages=max(1, -(-total // per)), q=q, status=status, elig=elig, project=project,
        flagged=flagged, projects=projects, bill_links=bill_links, invoice_required=invoice_required))


@router.get("/runs/{run_id}/vendors", response_class=HTMLResponse)
def vendors(request: Request, run_id: int, status: str = "Unregistered",
            user: User = Depends(require_user), db: Session = Depends(get_db)):
    run = get_run(db, run_id)
    rows = [dict(head=x.head, eligibility=x.eligibility, gst_status=x.gst_status,
                 closing=x.closing, ledger=x.ledger, gstin=x.gstin, party_kind=x.party_kind,
                 voucher_id=x.voucher_id, project=x.project)
            for x in db.scalars(select(RunRow).where(RunRow.run_id == run_id))]
    cfg = merged_config(json.loads(run.config_snapshot or "{}"))
    stats = summarise_portfolio(rows, cfg)
    clusters = vendor_concentration(rows, status=status)
    running, cum = [], 0.0
    total = sum(c["amount"] for c in clusters) or 1
    for c in clusters:
        cum += c["amount"]
        running.append({**c, "cum_pct": cum / total * 100})
    return templates.TemplateResponse(request, "gst/vendors.html", ctx(
        request, user, run=run, clusters=running, status=status, stats=stats,
        total=total, threshold=cfg['threshold_pct']))


@router.get("/runs/{run_id}/exceptions", response_class=HTMLResponse)
def exceptions(request: Request, run_id: int, user: User = Depends(require_user),
               db: Session = Depends(get_db)):
    run = get_run(db, run_id)
    rows = list(db.scalars(select(RunRow).where(RunRow.run_id == run_id, RunRow.flags != "")))
    groups = defaultdict(list)
    for r in rows:
        for f in r.flags.split(","):
            if f:
                groups[f].append(r)
    credit_lines = list(db.scalars(select(RunRow).where(RunRow.run_id == run_id,
                                                        RunRow.credit > 0, RunRow.debit == 0)))
    if credit_lines:
        groups["credit_side_cost_line"] = credit_lines
    labels = {
        "suspect_party": ("Party looks wrong",
                          "The resolved party is a round-off or suspense ledger, not a supplier."),
        "no_party_line": ("No party line found",
                          "The voucher has no credit line outside the tax ledgers."),
        "unmatched_voucher": ("Not in Search Voucher",
                              "No matching Approved voucher — check the export covers the same period."),
        "manual_override": ("Manually corrected party",
                            "A person has overridden the resolved ledger name for these rows."),
        "credit_side_cost_line": ("Credit-side cost line",
                                  "Usually a month-end reallocation JV. It reduces whichever bucket it lands in."),
        "cement_rcm_carveout": ("Cement RCM carve-out",
                                "Cement from an unregistered dealer is not deemed registered, so the "
                                "RCM override was not applied to these rows."),
        "ambiguous_gstin": ("Multiple GSTINs need confirmation",
                            "The supplier has more than one valid registration and the voucher did "
                            "not identify one unambiguously. The application did not choose by row order."),
    }
    for code in list(groups):
        if code.startswith("gstin_"):
            labels[code] = ("GSTIN failed validation — " + code[6:].replace("_", " "),
                            "The GSTIN on file is structurally invalid. The approved Python still "
                            "classifies a populated GSTIN as Registered; confirm and correct the source.")
    ordered = sorted(groups.items(), key=lambda kv: -sum(abs(r.closing) for r in kv[1]))
    return templates.TemplateResponse(request, "gst/exceptions.html", ctx(
        request, user, run=run, groups=ordered, labels=labels))


# --------------------------------------------------------- rectification queue

@router.get("/rectifications", response_class=HTMLResponse)
def rectifications(request: Request, run_id: str = "", status: str = "open",
                   mine: str = "", user: User = Depends(require_user),
                   db: Session = Depends(get_db)):
    if run_id:
        try:
            run_id = int(run_id)
            if run_id <= 0:
                raise ValueError
        except ValueError:
            raise HTTPException(422, "Choose a valid calculation.")
    else:
        run_id = None
    live_runs = select(Run.id).where(Run.status != "superseded").scalar_subquery()
    stmt = select(Rectification).where(Rectification.run_id.in_(live_runs))
    if run_id:
        stmt = stmt.where(Rectification.run_id == run_id)
    if status == "open":
        stmt = stmt.where(Rectification.status.in_(("open", "in_progress")))
    elif status and status != "all":
        stmt = stmt.where(Rectification.status == status)
    if mine:
        stmt = stmt.where(Rectification.assigned_to_id == user.id)
    items = list(db.scalars(stmt.order_by(Rectification.amount.desc()).limit(500)))
    flash = request.session.pop("flash", None)
    users = list(db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.name)))
    counts = dict(db.execute(select(Rectification.status, func.count(Rectification.id))
                             .where(Rectification.run_id.in_(live_runs))
                             .group_by(Rectification.status)).all())
    open_value = sum(i.amount for i in items if i.status in ("open", "in_progress"))
    return templates.TemplateResponse(request, "gst/rectifications.html", ctx(
        request, user, items=items, users=users, counts=counts, status=status, flash=flash,
        run_id=run_id, mine=mine, open_value=open_value,
        runs=list(db.scalars(select(Run).where(Run.status != "superseded")
                             .order_by(Run.created_at.desc())))))


@router.post("/rectifications/bulk", dependencies=[Depends(require_csrf)])
def bulk_rectifications(request: Request, item_ids: list[int] = Form([]),
                        status: str = Form(...), note: str = Form(""),
                        return_to: str = Form(""), user: User = Depends(require_editor),
                        db: Session = Depends(get_db)):
    ids = sorted(set(item_ids))
    if not ids or len(ids) > 500:
        raise HTTPException(400, "Select between 1 and 500 review items.")
    if status not in RESOLUTIONS and status not in ("open", "in_progress"):
        raise HTTPException(400, "Choose a valid decision.")
    items = list(db.scalars(select(Rectification).where(Rectification.id.in_(ids))))
    if len(items) != len(ids):
        raise HTTPException(404, "A selected review item no longer exists; refresh and try again.")
    for run_id in sorted({item.run_id for item in items}):
        changed = db.execute(update(Run).where(Run.id == run_id, Run.status == "draft")
                             .values(status="draft")).rowcount
        if changed != 1:
            db.rollback()
            raise HTTPException(409, "All selected items must belong to draft calculations. Refresh and try again.")
    now = dt.datetime.now(dt.timezone.utc)
    for item in items:
        before = {"status": item.status, "note": item.resolution_note,
                  "assigned_to": item.assigned_to_id}
        item.status = status
        item.resolution_note = note.strip()
        item.resolved_by_id = user.id if status in RESOLVED_STATUSES else None
        item.resolved_at = now if status in RESOLVED_STATUSES else None
        audit(db, user, "resolve_rectification", "rectification", item.id,
              before=before, after={"status": status, "note": item.resolution_note},
              detail="Bulk review decision")
    db.commit()
    request.session["flash"] = f"Decision saved for {len(items)} review item(s)."
    return RedirectResponse(safe_internal_path(return_to, "/gst8020/rectifications"), status_code=303)


@router.post("/rectifications/{item_id}", dependencies=[Depends(require_csrf)])
def update_rectification(item_id: int, request: Request,
                         status: str = Form(...), note: str = Form(""),
                         assigned_to: str = Form(""), gstin: str = Form(""),
                         return_to: str = Form(""),
                         user: User = Depends(require_editor), db: Session = Depends(get_db)):
    item = db.get(Rectification, item_id)
    if not item:
        raise HTTPException(404, "That rectification item no longer exists.")
    run = get_run(db, item.run_id)
    if run.status != "draft":
        raise HTTPException(409, "Only a draft month's review decisions can be changed.")
    # Take the same run-row write lock as freeze.  A decision cannot commit
    # after another request has frozen the month.
    changed = db.execute(update(Run).where(Run.id == run.id, Run.status == "draft")
                         .values(status="draft")).rowcount
    if changed != 1:
        db.rollback()
        raise HTTPException(409, "This month was frozen while you were editing. Refresh the page.")
    before = {"status": item.status, "note": item.resolution_note,
              "assigned_to": item.assigned_to_id}
    if status not in RESOLUTIONS and status not in ("open", "in_progress"):
        raise HTTPException(400, "Unknown resolution.")

    # This is the follow-up master.  Calculation remains tied to the newly
    # uploaded Creditors export until that export itself contains the GSTIN.
    gstin = gstin.strip().upper()
    if gstin:
        code, message = validate_gstin(gstin)
        if code != "ok":
            # A mistyped GSTIN is an everyday slip, so the person goes back to the
            # form they were filling in rather than to an error page.
            request.session["flash"] = (f"Nothing was saved for {item.ledger}: {message}. "
                                        f"Check the number and try again.")
            requested = (return_to if return_to.startswith(f"/gst8020/runs/{run.id}/review")
                         else request.headers.get("referer"))
            target = safe_internal_path(requested, "/gst8020/rectifications")
            return RedirectResponse(target, status_code=303)
        k = creditor_key(run.company_name, item.ledger)
        row = db.scalar(select(Creditor).where(Creditor.name_key == k))
        if row is None:
            row = Creditor(name_key=k, account_name=item.ledger,
                           company_name=run.company_name)
            db.add(row)
        old = row.gstin
        row.gstin, row.source, row.gstin_valid = gstin, "manual", "ok"
        row.updated_by_id = user.id
        audit(db, user, "set_gstin", "creditor", item.ledger,
              before={"gstin": old}, after={"gstin": gstin},
              detail=f"entered while resolving {item.voucher_id}")

    item.status = status
    item.resolution_note = note.strip()
    assignee = None
    if assigned_to:
        try:
            assignee = db.get(User, int(assigned_to))
        except (TypeError, ValueError):
            assignee = None
        if not assignee or not assignee.is_active:
            raise HTTPException(400, "Choose an active portal user for assignment.")
    item.assigned_to_id = assignee.id if assignee else None
    if status in RESOLVED_STATUSES:
        item.resolved_by_id, item.resolved_at = user.id, dt.datetime.now(dt.timezone.utc)
    else:
        item.resolved_by_id, item.resolved_at = None, None
    audit(db, user, "resolve_rectification", "rectification", item.id,
          before=before, after={"status": status, "note": note})
    db.commit()
    request.session["flash"] = "Review decision saved. The report and invoice evidence have been refreshed."
    requested = (return_to if return_to.startswith(f"/gst8020/runs/{run.id}/review")
                 else request.headers.get("referer"))
    target = safe_internal_path(requested, "/gst8020/rectifications")
    return RedirectResponse(target, status_code=303)


# ------------------------------------------------------------------ overrides

@router.post("/overrides", dependencies=[Depends(require_csrf)])
def set_override(request: Request, raw: str = Form(...), ledger: str = Form(...),
                 party_kind: str = Form("Vendor"), note: str = Form(""),
                 user: User = Depends(require_editor), db: Session = Depends(get_db)):
    raise HTTPException(409, "Ledger overrides are disabled: the supplied 80-20.py controls party resolution. Correct the source exports or approve a revised Python script.")


@router.get("/overrides", response_class=HTMLResponse)
def list_overrides(request: Request, raw: str = "", user: User = Depends(require_user),
                   db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "gst/overrides.html", ctx(
        request, user, raw=raw[:200], items=list(db.scalars(select(LedgerOverride)
                                             .order_by(LedgerOverride.updated_at.desc())))))


# ------------------------------------------------------------------- freezing

@router.post("/runs/{run_id}/delete", dependencies=[Depends(require_csrf)])
def delete_run(run_id: int, request: Request, reason: str = Form(...),
               user: User = Depends(require_editor), db: Session = Depends(get_db)):
    """Soft-delete a draft, or let an administrator remove a frozen snapshot."""
    run = get_run(db, run_id)
    if run.status not in {"draft", "frozen"}:
        raise HTTPException(409, "Only an active draft or frozen calculation can be deleted.")
    if run.status == "frozen" and not user.is_admin:
        raise HTTPException(403, "Only an administrator can delete a frozen month.")
    if run.status == "draft" and not user.is_admin and run.created_by_id != user.id:
        raise HTTPException(403, "Only an administrator can delete another preparer's draft.")
    reason = reason.strip()
    if len(reason) < 5:
        raise HTTPException(400, "Enter a brief deletion reason of at least five characters.")
    # A recoverable snapshot is mandatory before the active calculation is hidden.
    try:
        if IS_VERCEL:
            connection = db.connection()
            names = ', '.join(connection.dialect.identifier_preparer.quote(t.name) for t in application_tables())
            connection.execute(text(f'LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE'))
            content = create_archive(connection, SECRET_KEY)
            db.add(BackupTransfer(token=secrets.token_urlsafe(32), owner_id=user.id,
                                  kind='recovery', content=content))
        else:
            backup_after_run()
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(503, f"Draft was not deleted because the safety backup failed: {exc}")
    original_status = run.status
    changed = db.execute(update(Run).where(Run.id == run_id, Run.status == original_status)
                         .values(status="superseded",
                                 notes=f"[DELETED] {reason}"[:4000])).rowcount
    if changed != 1:
        db.rollback()
        raise HTTPException(409, "This calculation changed while it was being deleted. Refresh and retry.")
    action = "delete_frozen_run" if original_status == "frozen" else "delete_draft_run"
    audit(db, user, action, "run", run.id,
          before={"status": original_status}, after={"status": "superseded"}, detail=reason)
    db.commit()
    request.session["flash"] = (f"{original_status.title()} {run.period_month} was removed. "
                                "The audit record and backup were retained.")
    return RedirectResponse("/gst8020", status_code=303)

@router.post("/runs/{run_id}/freeze", dependencies=[Depends(require_csrf)])
def freeze_run(run_id: int, user: User = Depends(require_editor), db: Session = Depends(get_db)):
    run = get_run(db, run_id)
    if run.status != "draft":
        raise HTTPException(409, "Only a draft calculation can be frozen.")
    frozen_at = dt.datetime.now(dt.timezone.utc)
    changed = db.execute(update(Run).where(Run.id == run_id, Run.status == "draft")
                         .values(status="frozen", frozen_at=frozen_at)).rowcount
    if changed != 1:
        db.rollback()
        raise HTTPException(409, "This calculation changed while freezing. Please refresh.")
    open_count = db.scalar(select(func.count(Rectification.id)).where(
        Rectification.run_id == run_id, Rectification.status.in_(("open", "in_progress")))) or 0
    audit(db, user, "freeze_run", "run", run.id,
          after={"status": "frozen", "frozen_at": frozen_at.isoformat(), "open_reviews": open_count},
          detail=f"{run.period_month} frozen with {open_count} review item(s) still open")
    db.commit()
    return RedirectResponse(f"/gst8020/runs/{run_id}", status_code=303)


# ------------------------------------------------------------------- exports

@router.get("/runs/{run_id}/export.xlsx")
def export_run(run_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    run = get_run(db, run_id)
    buf = X.build_workbook(db, run)
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 f'attachment; filename="80-20_{run.period_month.replace(" ", "")}.xlsx"'})


@router.get("/creditors/missing-gstin.xlsx")
def missing_gstin(user: User = Depends(require_user), db: Session = Depends(get_db)):
    """The fill-in sheet the accounts team completes and imports back."""
    buf = X.missing_gstin_workbook(db)
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="GSTIN_to_complete.xlsx"'})


@router.post("/creditors/import-gstin", dependencies=[Depends(require_csrf)])
async def import_gstin(request: Request, sheet: UploadFile = File(...),
                       user: User = Depends(require_editor), db: Session = Depends(get_db)):
    try:
        rows = R.read_sheet(io.BytesIO(await read_xlsx_upload(sheet, "GSTIN completion")),
                            ["ACCOUNT_NAME", "GSTIN"],
                            "GSTIN completion sheet")
    except R.IngestError as e:
        raise HTTPException(400, str(e))
    applied, rejected = 0, []
    for r in rows:
        name, g = R.norm(r.get("Account_Name")), R.norm(r.get("GSTIN")).upper()
        company_name = R.norm(r.get("Company_Name"))
        if not name or not g:
            continue
        code, message = validate_gstin(g, R.norm(r.get("PAN_no")))
        if code != "ok":
            rejected.append(f"{name}: {message}")
            continue
        k = creditor_key(company_name, name)
        row = db.scalar(select(Creditor).where(Creditor.name_key == k))
        if row is None:
            row = Creditor(name_key=k, account_name=name, company_name=company_name)
            db.add(row)
        row.gstin, row.source, row.gstin_valid, row.updated_by_id = g, "manual", "ok", user.id
        applied += 1
    audit(db, user, "import_gstin", "creditor", "",
          after={"applied": applied, "rejected": len(rejected)})
    db.commit()
    request.session["flash"] = (f"{applied} GSTIN(s) saved to the creditors master."
                                + (f" {len(rejected)} rejected: " + "; ".join(rejected[:5])
                                   if rejected else ""))
    return RedirectResponse("/gst8020/creditors", status_code=303)


@router.get("/creditors", response_class=HTMLResponse)
def creditors_view(request: Request, q: str = "", show: str = "missing", company: str = "",
                   user: User = Depends(require_user), db: Session = Depends(get_db)):
    stmt = select(Creditor)
    companies = known_companies(db)
    if company:
        stmt = stmt.where(Creditor.company_name == company)
    if show == "missing":
        stmt = stmt.where((Creditor.gstin == "") | (Creditor.gstin.is_(None)))
    elif show == "invalid":
        stmt = stmt.where(Creditor.gstin != "", Creditor.gstin_valid != "ok")
    if q:
        stmt = stmt.where(Creditor.account_name.ilike(f"%{q.strip()}%"))
    items = list(db.scalars(stmt.order_by(Creditor.account_name).limit(400)))
    scope = [Creditor.company_name == company] if company else []
    counts = {
        "all": db.scalar(select(func.count(Creditor.id)).where(*scope)) or 0,
        "missing": db.scalar(select(func.count(Creditor.id)).where(*scope, Creditor.gstin == "")) or 0,
        "invalid": db.scalar(select(func.count(Creditor.id))
                             .where(*scope, Creditor.gstin != "", Creditor.gstin_valid != "ok")) or 0,
    }
    flash = request.session.pop("flash", None)
    return templates.TemplateResponse(request, "gst/creditors.html", ctx(
        request, user, items=items, counts=counts, show=show, q=q, company=company,
        companies=companies, flash=flash))


@router.post("/creditors/{creditor_id}", dependencies=[Depends(require_csrf)])
def update_creditor(creditor_id: int, request: Request, gstin: str = Form(""),
                    user: User = Depends(require_editor), db: Session = Depends(get_db)):
    row = db.get(Creditor, creditor_id)
    if not row:
        raise HTTPException(404, "That creditor is not in the master.")
    g = gstin.strip().upper()
    if g:
        code, message = validate_gstin(g, row.pan)
        if code != "ok":
            request.session["flash"] = (f"Nothing was saved for {row.account_name}: {message}.")
            return RedirectResponse(safe_internal_path(
                                    request.headers.get("referer"), "/gst8020/creditors"),
                                    status_code=303)
    audit(db, user, "set_gstin", "creditor", row.account_name,
          before={"gstin": row.gstin}, after={"gstin": g})
    row.gstin, row.source, row.updated_by_id = g, ("manual" if g else "import"), user.id
    row.gstin_valid = validate_gstin(g, row.pan)[0] if g else ""
    db.commit()
    return RedirectResponse(safe_internal_path(
                            request.headers.get("referer"), "/gst8020/creditors"), status_code=303)


# ------------------------------------------------------------------- masters

@router.get("/masters", response_class=HTMLResponse)
def masters(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "gst/masters.html", ctx(
        request, user, cfg=load_config(db), defaults=DEFAULTS))


@router.post("/masters", dependencies=[Depends(require_csrf)])
async def save_masters(request: Request, user: User = Depends(require_editor),
                       db: Session = Depends(get_db)):
    form = await request.form()
    cfg = load_config(db)
    if "ineligible_keywords" in form:
        raise HTTPException(409, "Eligibility keywords are fixed by the supplied 80-20.py.")
    for field in ("include_fixed_groups", "exclude_parent_groups", "creditor_group_allowlist"):
        if field in form:
            cfg[field] = [line.strip() for line in str(form[field]).splitlines() if line.strip()]
    if "company_state_code" in form:
        state_code = str(form["company_state_code"]).strip()
        if not (state_code.isdigit() and len(state_code) <= 2 and 1 <= int(state_code) <= 99):
            raise HTTPException(400, "Company state code must be a valid value from 01 to 99.")
        cfg["company_state_code"] = state_code.zfill(2)
    for field in ("shortfall_tax_rate", "threshold_pct", "alert_buffer_pct"):
        if field in form:
            try:
                value = float(form[field])
            except ValueError:
                raise HTTPException(400, f"{field.replace('_', ' ')} must be a number.")
            if not math.isfinite(value) or not 0 <= value <= 100:
                raise HTTPException(
                    400, f"{field.replace('_', ' ').title()} must be between 0 and 100.")
            cfg[field] = value
    save_config(db, cfg, user)
    db.commit()
    return RedirectResponse("/gst8020/masters", status_code=303)
