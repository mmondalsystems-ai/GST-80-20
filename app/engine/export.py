"""Excel exports: the golden-compatible workbook and GSTIN completion sheet."""
import io
import json
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from ..models import RunRow, Rectification, Creditor
from .calc import (summarise, summarise_by_project, summarise_portfolio,
                   vendor_concentration, merged_config)

HDR_FONT = Font(bold=True, color="FFFFFF")
HDR_FILL = PatternFill("solid", fgColor="1F3864")


def _sheet(wb, title, columns, rows):
    ws = wb.create_sheet(title)
    ws.append(columns)
    for c in ws[1]:
        c.font, c.fill, c.alignment = HDR_FONT, HDR_FILL, Alignment(vertical="center")
    for r in rows:
        values = [r.get(c, "") for c in columns]
        ws.append(values)
        # Values originating in Tally/master text must remain text even when a
        # supplier or narration begins with an Excel formula prefix. Purposeful
        # report formulas are added separately below and are not passed here.
        row_no = ws.max_row
        for column_no, value in enumerate(values, 1):
            if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
                ws.cell(row_no, column_no).data_type = "s"
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    for i, c in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(i)].width = min(max(12, len(str(c)) + 3), 44)
    return ws


COLUMNS = ["Unique_Voucher_ID", "Head", "Year", "Month", "Voucher_Date", "Voucher_Type",
           "Voucher_No", "Bill_No", "Bill_Date", "Project Name", "Narration", "Account_Head",
           "Account_Name", "Account Ledger", "GST No.", "Debit", "Credit", "Closing",
           "Formula Key", "80-20", "GST Status"]


def build_workbook(db, run) -> io.BytesIO:
    recorded_cfg = json.loads(run.config_snapshot or "{}")
    cfg = merged_config(recorded_cfg)
    # The approved script preserves Day Book line order; RunRow IDs capture it.
    db_rows = list(db.scalars(select(RunRow).where(RunRow.run_id == run.id)
                              .order_by(RunRow.id)))
    rows = [{
        "Unique_Voucher_ID": r.voucher_id, "Head": r.head, "Year": r.year,
        "Month": r.voucher_date.replace(day=1) if r.voucher_date else None,
        "Voucher_Date": r.voucher_date, "Voucher_Type": r.voucher_type,
        "Voucher_No": int(r.voucher_no) if str(r.voucher_no).isdigit() else r.voucher_no,
        "Bill_No": r.bill_no, "Bill_Date": r.bill_date, "Project Name": r.project,
        # The approved Python leaves this column blank.  Source narration is
        # retained in the app for investigation, not silently put into parity export.
        "Narration": "", "Account_Head": r.account_head, "Account_Name": r.account_name,
        "Account Ledger": r.ledger, "GST No.": r.gstin, "Debit": r.debit, "Credit": r.credit,
        "Closing": r.closing, "Formula Key": r.formula_key, "80-20": r.eligibility,
        "GST Status": r.gst_status,
    } for r in db_rows]
    plain = [dict(project=r.project, eligibility=r.eligibility, gst_status=r.gst_status,
                  closing=r.closing, head=r.head, ledger=r.ledger, gstin=r.gstin,
                  voucher_id=r.voucher_id) for r in db_rows]

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    detail = _sheet(wb, "80-20 Table", COLUMNS, rows)
    for cell in detail["D"][1:]:
        cell.number_format = "mmm-yy"
    for column in ("E", "I"):
        for cell in detail[column][1:]:
            cell.number_format = "dd-mmm-yy"
    for column in ("P", "Q", "R"):
        for cell in detail[column][1:]:
            cell.number_format = "#,##0.00"

    # -- approved Report: the same live SUMIFS and absolute-value GST mix --
    ws = wb.create_sheet("Report")
    for col, heading in enumerate(["Head", "80-20", "GST Status", "Sum of Closing"], 1):
        ws.cell(1, col, heading)
    last = len(rows) + 1
    closing_rng = f"'80-20 Table'!$R$2:$R${last}"
    head_rng = f"'80-20 Table'!$B$2:$B${last}"
    elig_rng = f"'80-20 Table'!$T$2:$T${last}"
    gst_rng = f"'80-20 Table'!$U$2:$U${last}"
    heads = sorted({r["Head"] for r in rows}) or ["WIP"]
    row_no, grand_total_cells = 2, []
    for head in heads:
        head_totals = []
        for eligibility in ("Eligible", "Ineligible"):
            block_start = row_no
            for gst_status in ("Registered", "Unregistered"):
                ws.cell(row_no, 1, head if eligibility == "Eligible" and gst_status == "Registered" else None)
                ws.cell(row_no, 2, eligibility if gst_status == "Registered" else None)
                ws.cell(row_no, 3, gst_status)
                ws.cell(row_no, 4,
                    f'=SUMIFS({closing_rng},{head_rng},"{head}",{elig_rng},"{eligibility}",{gst_rng},"{gst_status}")')
                row_no += 1
            ws.cell(row_no, 2, f"{eligibility} Total")
            ws.cell(row_no, 4, f"=SUM(D{block_start}:D{row_no - 1})")
            head_totals.append(row_no)
            row_no += 1
        ws.cell(row_no, 1, f"{head} Total")
        ws.cell(row_no, 4, f"=D{head_totals[0]}+D{head_totals[1]}")
        grand_total_cells.append(row_no)
        row_no += 1
    ws.cell(row_no, 1, "Grand Total")
    ws.cell(row_no, 4, "=" + "+".join(f"D{x}" for x in grand_total_cells))
    for col, heading in enumerate(["Eligible GST Mix", "Eligible Amount", "% of Eligible"], 6):
        ws.cell(1, col, heading)
    for row_no, label in ((2, "Registered"), (3, "Unregistered"), (4, "Eligible Total")):
        ws.cell(row_no, 6, label)
    ws.cell(2, 7, f'=SUMIFS({closing_rng},{elig_rng},"Eligible",{gst_rng},"Registered")')
    ws.cell(3, 7, f'=SUMIFS({closing_rng},{elig_rng},"Eligible",{gst_rng},"Unregistered")')
    ws.cell(4, 7, "=SUM(G2:G3)")
    for row_no in (2, 3):
        ws.cell(row_no, 8, f'=IFERROR(ABS(G{row_no})/SUM(ABS($G$2),ABS($G$3)),0)')
        ws.cell(row_no, 8).number_format = "0.00%"
    for col in (1, 2, 3, 4, 6, 7, 8):
        ws.cell(1, col).font, ws.cell(1, col).fill = HDR_FONT, HDR_FILL
    for col, width in enumerate([18, 14, 26, 16, 3, 24, 18, 16], 1):
        ws.column_dimensions[get_column_letter(col)].width = width

    # -- approved Instant Review Pivot --------------------------------------
    pivot = wb.create_sheet("Instant Review Pivot")
    pivot.append(["Head", "80-20", "GST Status", "Line Count", "Sum of Closing",
                  "% of Eligible Amount"])
    for cell in pivot[1]:
        cell.font, cell.fill = HDR_FONT, HDR_FILL
    for head in heads:
        for eligibility in ("Eligible", "Ineligible"):
            for status in ("Registered", "Unregistered"):
                matches = [r for r in rows if r["Head"] == head and r["80-20"] == eligibility
                           and r["GST Status"] == status]
                if not matches:
                    continue
                amount = sum(r["Closing"] or 0 for r in matches)
                denominator = sum(abs(r["Closing"] or 0) for r in rows
                                  if r["Head"] == head and r["80-20"] == "Eligible")
                percentage = (abs(amount) / denominator if denominator else 0) if eligibility == "Eligible" else None
                pivot.append([head, eligibility, status, len(matches), amount, percentage])
    pivot.freeze_panes = "A2"
    pivot.auto_filter.ref = f"A1:F{pivot.max_row}"
    for row_no in range(2, pivot.max_row + 1):
        pivot.cell(row_no, 5).number_format = "#,##0.00"
        pivot.cell(row_no, 6).number_format = "0.00%"
    for col, width in enumerate([18, 14, 52, 12, 18, 20], 1):
        pivot.column_dimensions[get_column_letter(col)].width = width

    # -- per project ----------------------------------------------------------
    _sheet(wb, "By Project",
           ["Project", "Eligible", "Registered", "Unregistered",
            "Registered %", "Shortfall", "Tax exposure"],
           [{"Project": p, "Eligible": round(v["eligible"], 2),
             "Registered": round(v["registered"], 2),
             "Unregistered": round(v["unregistered"], 2),
             "Registered %": round(v["pct"], 2), "Shortfall": round(v["gap"], 2),
             "Tax exposure": round(v["exposure"], 2)}
            for p, v in summarise_by_project(plain, cfg).items()])

    # -- rectification queue --------------------------------------------------
    items = list(db.scalars(select(Rectification).where(Rectification.run_id == run.id)
                            .order_by(Rectification.id)))
    review_sheet = _sheet(wb, "Needs Review",
           ["Unique_Voucher_ID", "Account Ledger (resolved)", "Issue", "Suggestions"],
           [{"Unique_Voucher_ID": i.voucher_id, "Account Ledger (resolved)": i.ledger,
             "Issue": i.reason, "Suggestions": i.suggestions}
            for i in items])
    wb.move_sheet(review_sheet, offset=-1)

    # -- vendor concentration --------------------------------------------------
    _sheet(wb, "Unregistered Vendors",
           ["Supplier (grouped)", "Amount", "Name variants", "Vouchers", "All spellings"],
           [{"Supplier (grouped)": c["cluster"], "Amount": round(c["amount"], 2),
             "Name variants": c["variants"], "Vouchers": c["vouchers"],
             "All spellings": " | ".join(c["names"])}
            for c in vendor_concentration(plain, limit=200)])

    # -- data quality -----------------------------------------------------------
    _sheet(wb, "Data Quality",
           ["Unique_Voucher_ID", "Account Ledger", "Account_Name", "Closing",
            "Source Narration", "Flags"],
           [{"Unique_Voucher_ID": r.voucher_id, "Account Ledger": r.ledger,
             "Account_Name": r.account_name, "Closing": round(r.closing, 2),
             "Source Narration": r.narration, "Flags": r.flags}
            for r in db_rows if r.flags])

    # -- masters as used --------------------------------------------------------
    ws = wb.create_sheet("Masters Used")
    ws.append(["Setting", "Value as used for this run"])
    for c in ws[1]:
        c.font, c.fill = HDR_FONT, HDR_FILL
    ws.append(["Run", f"{run.label} ({run.period_month}, {run.financial_year}) - {run.status}"])
    ws.append(["Company", run.company_name or "(legacy company)"])
    ws.append(["Source files", json.dumps(json.loads(run.source_files or "{}"))])
    # Show the configuration actually recorded with this run. Older frozen
    # snapshots may contain controls which are no longer accepted for new runs.
    for k, v in recorded_cfg.items():
        ws.append([k, ", ".join(map(str, v)) if isinstance(v, list)
                   else json.dumps(v) if isinstance(v, dict) else str(v)])
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 110

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def build_period_workbook(db, runs, cfg) -> io.BytesIO:
    """Export an inclusive selected-month range without averaging percentages."""
    runs = sorted(runs, key=lambda item: (item.period_start, item.id))
    ids = [run.id for run in runs]
    run_by_id = {run.id: run for run in runs}
    db_rows = (list(db.scalars(select(RunRow).where(RunRow.run_id.in_(ids))
                               .order_by(RunRow.voucher_date, RunRow.run_id, RunRow.id)))
               if ids else [])
    plain = [dict(run_id=r.run_id, voucher_id=r.voucher_id, head=r.head, project=r.project,
                  eligibility=r.eligibility, gst_status=r.gst_status, closing=r.closing,
                  ledger=r.ledger, gstin=r.gstin, month=r.month)
             for r in db_rows]
    total = summarise_portfolio(plain, cfg)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Selected Period Summary"
    ws.append(["Selected period", f"{runs[0].period_month} to {runs[-1].period_month}" if runs else ""])
    ws.append(["Financial year", runs[0].financial_year if runs else ""])
    ws.append(["Months included", len(runs)])
    ws.append([])
    ws.append(["Measure", "Value"])
    for cell in ws[5]:
        cell.font, cell.fill = HDR_FONT, HDR_FILL
    for label, value in (
        ("Eligible", total["eligible"]), ("Registered", total["registered"]),
        ("Unregistered", total["unregistered"]), ("Registered %", total["pct"] / 100),
        ("Project shortfall", total["gap"]), ("Indicative exposure", total["exposure"]),
    ):
        ws.append([label, value])
    for row_no in range(6, 12):
        ws.cell(row_no, 2).number_format = "0.00%" if row_no == 9 else "#,##0.00"
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 24

    _sheet(wb, "By Project",
           ["Project", "Eligible", "Registered", "Unregistered", "Registered %",
            "Shortfall", "Tax exposure"],
           [{"Project": p, "Eligible": round(v["eligible"], 2),
             "Registered": round(v["registered"], 2),
             "Unregistered": round(v["unregistered"], 2),
             "Registered %": v["pct"] / 100, "Shortfall": round(v["gap"], 2),
             "Tax exposure": round(v["exposure"], 2)}
            for p, v in summarise_by_project(plain, cfg).items()])
    project_ws = wb["By Project"]
    for row_no in range(2, project_ws.max_row + 1):
        project_ws.cell(row_no, 5).number_format = "0.00%"
        for col in (2, 3, 4, 6, 7):
            project_ws.cell(row_no, col).number_format = "#,##0.00"

    month_rows = []
    for run in runs:
        items = [row for row in plain if row["run_id"] == run.id]
        stats = summarise_portfolio(items, cfg)
        month_rows.append({"Month": run.period_start, "Company": run.company_name,
                           "Label": run.label,
                           "Status": run.status, "Eligible": stats["eligible"],
                           "Registered": stats["registered"],
                           "Unregistered": stats["unregistered"],
                           "Registered %": stats["pct"] / 100})
    month_ws = _sheet(wb, "Month by Month",
                      ["Month", "Company", "Label", "Status", "Eligible", "Registered",
                       "Unregistered", "Registered %"], month_rows)
    for row_no in range(2, month_ws.max_row + 1):
        month_ws.cell(row_no, 1).number_format = "mmm-yy"
        for col in (5, 6, 7):
            month_ws.cell(row_no, col).number_format = "#,##0.00"
        month_ws.cell(row_no, 8).number_format = "0.00%"

    company_rows = []
    for company in sorted({run.company_name or "(legacy company)" for run in runs}):
        company_run_ids = {run.id for run in runs
                           if (run.company_name or "(legacy company)") == company}
        stats = summarise_portfolio(
            [row for row in plain if row["run_id"] in company_run_ids], cfg)
        company_rows.append({
            "Company": company, "Eligible": stats["eligible"],
            "Registered": stats["registered"], "Unregistered": stats["unregistered"],
            "Registered %": stats["pct"] / 100, "Shortfall": stats["gap"],
            "Tax exposure": stats["exposure"],
        })
    company_ws = _sheet(wb, "By Company",
        ["Company", "Eligible", "Registered", "Unregistered", "Registered %",
         "Shortfall", "Tax exposure"], company_rows)
    for row_no in range(2, company_ws.max_row + 1):
        for col in (2, 3, 4, 6, 7):
            company_ws.cell(row_no, col).number_format = "#,##0.00"
        company_ws.cell(row_no, 5).number_format = "0.00%"

    detail_columns = ["Company", "Run Label", "Run Status"] + COLUMNS
    details = []
    for r in db_rows:
        run = run_by_id[r.run_id]
        details.append({
            "Company": run.company_name, "Run Label": run.label, "Run Status": run.status,
            "Unique_Voucher_ID": r.voucher_id, "Head": r.head, "Year": r.year,
            "Month": r.voucher_date.replace(day=1) if r.voucher_date else None,
            "Voucher_Date": r.voucher_date, "Voucher_Type": r.voucher_type,
            "Voucher_No": int(r.voucher_no) if str(r.voucher_no).isdigit() else r.voucher_no,
            "Bill_No": r.bill_no, "Bill_Date": r.bill_date, "Project Name": r.project,
            "Narration": "", "Account_Head": r.account_head,
            "Account_Name": r.account_name, "Account Ledger": r.ledger,
            "GST No.": r.gstin, "Debit": r.debit, "Credit": r.credit,
            "Closing": r.closing, "Formula Key": r.formula_key,
            "80-20": r.eligibility, "GST Status": r.gst_status,
        })
    detail = _sheet(wb, "80-20 Table", detail_columns, details)
    for row_no in range(2, detail.max_row + 1):
        detail.cell(row_no, 7).number_format = "mmm-yy"
        for col in (8, 12):
            detail.cell(row_no, col).number_format = "dd-mmm-yy"
        for col in (19, 20, 21):
            detail.cell(row_no, col).number_format = "#,##0.00"

    items = (list(db.scalars(select(Rectification).where(Rectification.run_id.in_(ids))
                             .order_by(Rectification.run_id, Rectification.id))) if ids else [])
    _sheet(wb, "Needs Review",
           ["Company", "Month", "Run Status", "Unique_Voucher_ID", "Account Ledger (resolved)",
            "Issue", "Suggestions", "Workflow Status"],
           [{"Company": run_by_id[item.run_id].company_name,
             "Month": run_by_id[item.run_id].period_start,
             "Run Status": run_by_id[item.run_id].status,
             "Unique_Voucher_ID": item.voucher_id,
             "Account Ledger (resolved)": item.ledger, "Issue": item.reason,
             "Suggestions": item.suggestions, "Workflow Status": item.status}
            for item in items])
    review = wb["Needs Review"]
    for row_no in range(2, review.max_row + 1):
        review.cell(row_no, 2).number_format = "mmm-yy"

    ws = wb.create_sheet("Settings Used")
    ws.append(["Setting", "Value"])
    for cell in ws[1]:
        cell.font, cell.fill = HDR_FONT, HDR_FILL
    for key, value in merged_config(cfg).items():
        ws.append([key, ", ".join(map(str, value)) if isinstance(value, list) else str(value)])
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 90

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def missing_gstin_workbook(db) -> io.BytesIO:
    rows = list(db.scalars(select(Creditor)
                           .where((Creditor.gstin == "") | (Creditor.gstin_valid != "ok"))
                           .order_by(Creditor.account_name)))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Complete GSTIN"
    ws.append(["Company_Name", "Account_Name", "Group_Name", "PAN_no", "GSTIN", "Current issue"])
    for c in ws[1]:
        c.font, c.fill = HDR_FONT, HDR_FILL
    for r in rows:
        ws.append([r.company_name, r.account_name, r.group_name, r.pan, r.gstin,
                   "No GSTIN on file" if not r.gstin else f"Invalid: {r.gstin_valid}"])
    ws.freeze_panes = "A2"
    for i, w in enumerate([38, 46, 26, 16, 20, 30], 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    note = wb.create_sheet("How to use this")
    for line in [
        "Fill in the GSTIN column for any supplier you can confirm, then upload this file",
        "on the Creditors page of the GST 80:20 module.",
        "",
        "Leave a row blank if the supplier is genuinely unregistered - that is a valid answer",
        "and the calculation treats it correctly.",
        "",
        "Every GSTIN is checked for structure and checksum on upload. Anything that fails is",
        "reported back to you and not saved, so a mistyped number cannot enter the master.",
    ]:
        note.append([line])
    note.column_dimensions["A"].width = 96

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
