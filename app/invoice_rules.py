"""Shared rules for deciding whether a calculated bill needs invoice evidence."""
import re


_CASH = re.compile(r"(?<![A-Z0-9])CASH(?![A-Z0-9])", re.IGNORECASE)


def is_cash_party(row) -> bool:
    """Cash parties do not have an invoice-copy expectation."""
    values = (
        getattr(row, "ledger", ""), getattr(row, "ledger_raw", ""),
        getattr(row, "account_name", ""), getattr(row, "account_head", ""),
        getattr(row, "party_kind", ""),
    )
    return any(_CASH.search(str(value or "")) for value in values)


def invoice_required(row) -> bool:
    return bool(str(getattr(row, "bill_no", "") or "").strip()) and not is_cash_party(row)
