"""Readers for the three Tally exports.

Each export carries a banner block above the real header row, and the header
row is located by the columns it must contain rather than by a fixed offset,
so a change in the banner does not break ingestion.
"""
import datetime as dt
import re
import openpyxl

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# The client's replacement GST-registration export renamed three columns but
# did not change their business meaning.  Canonicalise them before header
# detection so both the legacy and current exports remain valid inputs.
HEADER_ALIASES = {
    "FIXED_GROUP": "GROUP_NAME",
    "REG_NO": "GSTIN",
}


def norm(v) -> str:
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()


def key(v) -> str:
    return norm(v).upper()


def num(v) -> float:
    if v in (None, ""):
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def parse_date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = norm(v)
    if not s:
        return None
    for f in ("%d %b %Y", "%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            pass
    return None


class IngestError(Exception):
    """Raised with a message written for the person who uploaded the file."""


def read_sheet(path_or_file, must_have, label):
    try:
        wb = openpyxl.load_workbook(path_or_file, read_only=True, data_only=True)
    except Exception as exc:
        # A corrupt, encrypted or legacy .xls file must become a user-facing
        # upload error, never an unhandled server exception.
        raise IngestError(f"{label}: could not read an .xlsx workbook ({type(exc).__name__}).") from exc
    ws = wb.worksheets[0]
    header_row, header = None, None
    candidates = []
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=60, values_only=True), 1):
        present = {HEADER_ALIASES.get(key(c), key(c)) for c in row if c is not None}
        if present:
            candidates.append(present)
        if all(m in present for m in must_have):
            header_row, header = i, [norm(c) for c in row]
            break
    if header_row is None:
        wb.close()
        for other_label, other_cols in (
            ("Day Book Register", DAYBOOK_COLS),
            ("Search Voucher", VOUCHER_COLS),
            ("Creditors Details", CREDITOR_COLS),
        ):
            if other_label != label and any(all(m in row for m in other_cols) for row in candidates):
                raise IngestError(
                    f"{label}: this appears to be a {other_label} file. "
                    f"Upload it in the {other_label} field instead.")
        closest = max(candidates, key=lambda row: len(row.intersection(must_have)), default=set())
        missing = [name for name in must_have if name not in closest]
        raise IngestError(
            f"{label}: could not find the required headings. Missing columns: "
            f"{', '.join(missing)}. Check the downloadable template and the Tally export.")
    # Tally may vary heading case/spacing.  Normalize to the exact field names
    # consumed by the approved Python script, rather than accepting a heading
    # and then silently returning an empty field under another spelling.
    canonical = {
        "COMPANY_NAME": "Company_Name",
        "DATE": "Date", "BILL_DATE": "Bill_Date", "VOUCHER_DATE": "Voucher_Date",
        "VOUCHER_TYPE": "Voucher_Type", "VOUCHER_NO": "Voucher_No",
        "PARTICULARS": "Particulars", "FIXED_GROUP_NAME": "Fixed_Group_Name",
        "PARENT_GROUP_NAME": "Parent_Group_Name", "DEBIT": "Debit", "CREDIT": "Credit",
        "BILL_NO": "Bill_No", "COST_CENTRE": "Cost_Centre", "NARRATION": "Narration",
        "DEBIT_AMOUNT": "Debit_Amount", "CREDIT_AMOUNT": "Credit_Amount",
        "STATUS": "Status", "ACCOUNT_NAME": "Account_Name", "GROUP_NAME": "Group_Name",
        "GSTIN": "GSTIN", "PAN_NO": "PAN_no", "LEGAL_CHEQUE_NAME": "Legal_Cheque_Name",
    }
    idx = {}
    for i, heading in enumerate(header):
        if not heading:
            continue
        heading_key = HEADER_ALIASES.get(key(heading), key(heading))
        field = canonical.get(heading_key, heading)
        if field in idx:
            wb.close()
            raise IngestError(f"{label}: duplicate column heading {field!r}.")
        idx[field] = i
    # Tally's Day Book and Search Voucher normally place the company in the
    # banner rather than repeating it as a data column. Preserve that identity
    # on every canonical row so the calculation route can validate and filter.
    banner_company = ""
    if "Company_Name" not in idx:
        ignored = ("PAGE ", "FROM ", "ACCOUNTING YEAR", "DAY BOOK", "VOUCHER DETAILS")
        for present in candidates:
            if len(present) != 1:
                continue
            value = next(iter(present))
            if (value and any(ch.isalpha() for ch in value)
                    and not value.startswith(ignored)
                    and not re.fullmatch(r"\d{4}-\d{4}", value)):
                banner_company = norm(value)
                break
    rows = []
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        if not any(c not in (None, "") for c in row):
            continue
        item = {h: (row[i] if i < len(row) else None) for h, i in idx.items()}
        if banner_company:
            item["Company_Name"] = banner_company
            item["_Company_From_Banner"] = True
        rows.append(item)
    wb.close()
    if not rows:
        raise IngestError(f"{label}: the file has headings but no data rows.")
    return rows


DAYBOOK_COLS = ["DATE", "VOUCHER_TYPE", "VOUCHER_NO", "PARTICULARS", "FIXED_GROUP_NAME",
                "PARENT_GROUP_NAME", "DEBIT", "CREDIT", "BILL_NO", "BILL_DATE",
                "COST_CENTRE", "NARRATION"]
VOUCHER_COLS = ["VOUCHER_DATE", "VOUCHER_NO", "VOUCHER_TYPE", "PARTICULARS",
                "DEBIT_AMOUNT", "CREDIT_AMOUNT", "STATUS"]
CREDITOR_COLS = ["ACCOUNT_NAME", "GROUP_NAME", "GSTIN"]


def read_daybook(f):   return read_sheet(f, DAYBOOK_COLS, "Day Book Register")
def read_voucher(f):   return read_sheet(f, VOUCHER_COLS, "Search Voucher")
def read_creditors(f): return read_sheet(f, CREDITOR_COLS, "Creditors Details")
