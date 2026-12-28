"""Per-user Google Drive OAuth and read-only invoice discovery."""
from __future__ import annotations

import datetime as dt
import difflib
import json
import re
import urllib.parse

from fastapi import HTTPException
import httpx
from sqlalchemy.orm import Session

from .config import (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET,
                     GOOGLE_OAUTH_REDIRECT_URI, GOOGLE_DRIVE_ROOT_FOLDER_ID,
                     GOOGLE_DRIVE_MAX_FILES)
from .models import GoogleDriveCredential, Setting
from .secrets_store import (encrypt_value, decrypt_value,
                            google_drive_client_secret, google_drive_secret_status)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
# Some managed Windows networks reset TLS connections to www.googleapis.com
# while allowing Google's API content host. Both serve Drive API v3; using the
# content host avoids making invoice discovery depend on that network quirk.
DRIVE_API = "https://content.googleapis.com/drive/v3"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SCOPES = "openid email https://www.googleapis.com/auth/drive.readonly"
FOLDER_MIME = "application/vnd.google-apps.folder"
PREVIEW_MIME_TYPES = {
    "application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp",
}
PREVIEW_MAX_BYTES = 12 * 1024 * 1024
DRIVE_CLIENT_ID_SETTING = "google_drive_client_id"
DRIVE_REDIRECT_URI_SETTING = "google_drive_redirect_uri"
DRIVE_ROOT_FOLDER_SETTING = "google_drive_root_folder_id"


def _setting(db: Session, key: str, fallback: str = "") -> str:
    row = db.get(Setting, key)
    return (row.value.strip() if row and row.value.strip() else fallback.strip())


def configuration(db: Session) -> dict:
    """Resolve administrator-managed Drive settings with environment fallbacks."""
    client_id = _setting(db, DRIVE_CLIENT_ID_SETTING, GOOGLE_CLIENT_ID)
    redirect_uri = _setting(db, DRIVE_REDIRECT_URI_SETTING, GOOGLE_OAUTH_REDIRECT_URI)
    root_folder_id = _setting(db, DRIVE_ROOT_FOLDER_SETTING, GOOGLE_DRIVE_ROOT_FOLDER_ID)
    secret_status = google_drive_secret_status(db)
    return {
        "client_id": client_id,
        "client_secret": google_drive_client_secret(db),
        "redirect_uri": redirect_uri,
        "root_folder_id": root_folder_id,
        "secret_status": secret_status,
        "configured": bool(client_id and secret_status["configured"] and root_folder_id),
    }


def configured(db: Session) -> bool:
    return bool(configuration(db)["configured"])


def authorization_url(db: Session, redirect_uri: str, state: str) -> str:
    cfg = configuration(db)
    if not cfg["configured"]:
        raise HTTPException(503, "Google Drive OAuth is not configured by the administrator.")
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
        "state": state,
    })


def _json_request(url: str, *, token: str = "", data: dict | None = None) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with httpx.Client(timeout=30, trust_env=True) as client:
            response = (client.post(url, data=data, headers=headers) if data is not None
                        else client.get(url, headers=headers))
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:500]
        raise HTTPException(
            502, f"Google Drive request failed ({exc.response.status_code}): {detail}"
        ) from exc
    except (httpx.RequestError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(
            502, "Google Drive could not be reached from this network. Try again shortly."
        ) from exc


def exchange_code(db: Session, code: str, redirect_uri: str) -> dict:
    cfg = configuration(db)
    return _json_request(TOKEN_URL, data={
        "code": code, "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"], "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    })


def save_grant(db: Session, user_id: int, grant: dict) -> GoogleDriveCredential:
    access = str(grant.get("access_token") or "")
    if not access:
        raise HTTPException(502, "Google did not return an access token.")
    row = db.get(GoogleDriveCredential, user_id)
    if not row:
        row = GoogleDriveCredential(user_id=user_id)
        db.add(row)
    row.encrypted_access_token = encrypt_value(access)
    refresh = str(grant.get("refresh_token") or "")
    if refresh:
        row.encrypted_refresh_token = encrypt_value(refresh)
    row.scopes = str(grant.get("scope") or SCOPES)
    row.token_expires_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(
        seconds=max(60, int(grant.get("expires_in") or 3600) - 60))
    try:
        row.google_email = str(_json_request(USERINFO_URL, token=access).get("email") or "")[:255]
    except HTTPException:
        row.google_email = row.google_email or ""
    return row


def _access_token(db: Session, credential: GoogleDriveCredential) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    expiry = credential.token_expires_at
    if expiry and expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=dt.timezone.utc)
    access = decrypt_value(credential.encrypted_access_token)
    if access and (not expiry or expiry > now):
        return access
    refresh = decrypt_value(credential.encrypted_refresh_token)
    if not refresh:
        raise HTTPException(401, "Reconnect Google Drive to renew your authorisation.")
    cfg = configuration(db)
    grant = _json_request(TOKEN_URL, data={
        "refresh_token": refresh, "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"], "grant_type": "refresh_token",
    })
    save_grant(db, credential.user_id, grant)
    db.flush()
    return decrypt_value(credential.encrypted_access_token)


def preview_file(db: Session, credential: GoogleDriveCredential, file_id: str,
                 mime_type: str, *, max_bytes: int = PREVIEW_MAX_BYTES) -> bytes:
    """Fetch a small, safe preview through the current user's read-only grant."""
    if mime_type not in PREVIEW_MIME_TYPES:
        raise HTTPException(415, "A hover preview is not available for this file type.")
    token = _access_token(db, credential)
    url = (DRIVE_API + "/files/" + urllib.parse.quote(str(file_id), safe="") +
           "?alt=media&supportsAllDrives=true")
    try:
        with httpx.Client(timeout=30, trust_env=True) as client:
            with client.stream("GET", url, headers={"Authorization": f"Bearer {token}"}) as response:
                response.raise_for_status()
                declared = int(response.headers.get("content-length") or 0)
                if declared > max_bytes:
                    raise HTTPException(413, "This invoice is too large for a hover preview.")
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > max_bytes:
                        raise HTTPException(413, "This invoice is too large for a hover preview.")
        return bytes(content)
    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, "Google Drive could not provide this invoice preview.") from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, "Google Drive could not be reached for this preview.") from exc


def _financial_year_pair(financial_year: str) -> tuple[int, int] | None:
    values = re.findall(r"\d{2,4}", str(financial_year or ""))
    if len(values) < 2:
        return None
    start = int(values[0])
    end = int(values[1])
    if start < 100:
        start += 2000
    if end < 100:
        end = (start // 100) * 100 + end
    return start, end


def folder_relevant(folder_name: str, financial_year: str = "") -> bool:
    """Prune folders explicitly labelled as a different financial year.

    Neutral vendor, project and month folders remain eligible so an unusual Drive
    structure cannot hide current-year invoices.
    """
    target = _financial_year_pair(financial_year)
    if not target:
        return True
    name = str(folder_name or "").upper()
    ranges = re.findall(r"(?<!\d)(20\d{2}|\d{2})\s*[-_/]\s*(20\d{2}|\d{2})(?!\d)", name)
    if ranges:
        for raw_start, raw_end in ranges:
            start = int(raw_start) + (2000 if len(raw_start) == 2 else 0)
            end = int(raw_end)
            if len(raw_end) == 2:
                end = (start // 100) * 100 + end
            if (start, end) == target:
                return True
        return False

    # A folder explicitly presented as a financial/calendar year is also safe to prune.
    years = {int(value) for value in re.findall(r"(?<!\d)(20\d{2})(?!\d)", name)}
    year_label = bool(re.search(r"\b(FY|F\.?Y\.?|FINANCIAL\s+YEAR|YEAR)\b", name))
    mostly_year = bool(re.fullmatch(r"\s*(?:FY\s*)?20\d{2}\s*", name))
    if years and (year_label or mostly_year):
        return bool(years & set(target))
    return True


def list_hierarchy(db: Session, credential: GoogleDriveCredential,
                   *, financial_year: str = "") -> list[dict]:
    """Walk the configured folder tree with the current user's permissions."""
    token = _access_token(db, credential)
    # Keep the folder path as local search evidence.  It is not sent anywhere and
    # is useful when Drive stores a generically named invoice inside a supplier or
    # project folder.
    root_folder_id = configuration(db)["root_folder_id"]
    if not root_folder_id:
        raise HTTPException(503, "A Google Drive root folder has not been configured.")
    pending = [(root_folder_id, "")]
    seen_folders, files = set(), []
    while pending:
        folder_id, folder_path = pending.pop(0)
        if folder_id in seen_folders:
            continue
        seen_folders.add(folder_id)
        page_token = ""
        while True:
            params = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,name,mimeType,webViewLink,modifiedTime,parents)",
                "pageSize": "1000", "spaces": "drive", "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            payload = _json_request(DRIVE_API + "/files?" + urllib.parse.urlencode(params), token=token)
            for item in payload.get("files", []):
                if item.get("mimeType") == FOLDER_MIME:
                    if folder_relevant(str(item.get("name") or ""), financial_year):
                        child_path = "/".join(filter(None, (
                            folder_path, str(item.get("name") or ""))))
                        pending.append((str(item.get("id") or ""), child_path))
                else:
                    item["drivePath"] = folder_path
                    files.append(item)
                    if len(files) >= GOOGLE_DRIVE_MAX_FILES:
                        raise HTTPException(
                            409,
                            f"The Drive scan reached the {GOOGLE_DRIVE_MAX_FILES:,}-file safety limit. "
                            "No partial invoice search was saved. Narrow the configured root folder "
                            "or ask the administrator to increase GOOGLE_DRIVE_MAX_FILES.",
                        )
            page_token = str(payload.get("nextPageToken") or "")
            if not page_token:
                break
    return files


def normal(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


_PARTY_STOP_WORDS = {
    "AND", "CO", "COMPANY", "ENTERPRISE", "ENTERPRISES", "INDIA", "LIMITED",
    "LLP", "LTD", "PRIVATE", "PVT", "SERVICE", "SERVICES", "SITE", "THE",
}


def _words(value: str) -> list[str]:
    return re.findall(r"[A-Z0-9]+", str(value or "").upper())


def _party_tokens(values: list[str] | tuple[str, ...]) -> set[str]:
    return {
        word for value in values for word in _words(value)
        if len(word) >= 4 and word not in _PARTY_STOP_WORDS and not word.isdigit()
    }


def _party_agrees(parties: list[str] | tuple[str, ...], file_name: str) -> bool:
    party = _party_tokens(parties)
    if not party:
        return False
    file_words = set(_words(file_name))
    overlap = party & file_words
    return any(len(word) >= 5 for word in overlap) or len(overlap) >= 2


def _bill_candidates(file_name: str) -> set[str]:
    """Return filename fragments that could plausibly contain an invoice number."""
    words = _words(re.sub(r"\.[A-Z0-9]{1,6}$", "", str(file_name or ""), flags=re.I))
    candidates = set(words)
    # Invoice numbers are commonly split by spaces, slashes, underscores or hyphens.
    # Compare short adjacent runs as well as the whole filename.
    for size in range(2, min(5, len(words) + 1)):
        candidates.update("".join(words[index:index + size])
                          for index in range(len(words) - size + 1))
    return {normal(value) for value in candidates if value}


def _normal_values(values) -> set[str]:
    return {normal(value) for value in values if normal(value)}


def _contains_value(values, text: str, *, minimum: int = 4) -> bool:
    target = normal(text)
    return any(len(value) >= minimum and value in target
               for value in _normal_values(values))


def match_details(bill_no: str, file_name: str,
                  parties: list[str] | tuple[str, ...] = (), *,
                  voucher_nos=(), projects=(), gstins=(), dates=(),
                  drive_path: str = "") -> tuple[bool, float, str]:
    """Score a filename as a reviewable Bill_No candidate.

    Short numeric bill numbers are unsafe on their own because they commonly occur
    inside dates and unrelated invoice numbers. They require both an isolated filename
    token and supplier/ledger agreement. Longer bill numbers may use a conservative
    fuzzy comparison, but only as a visibly labelled review candidate.
    """
    bill = normal(bill_no)
    if len(bill) < 3:
        return False, 0.0, "Bill number is too short"

    file_normal = normal(file_name)
    candidates = _bill_candidates(file_name)
    search_text = " ".join(filter(None, (file_name, drive_path)))
    party_match = _party_agrees(parties, search_text)

    evidence = []
    bonus = 0.0
    if party_match:
        evidence.append("party/ledger")
        bonus += 0.10
    if _contains_value(gstins, search_text, minimum=10):
        evidence.append("GSTIN")
        bonus += 0.08
    if _contains_value(voucher_nos, search_text, minimum=4):
        evidence.append("voucher")
        bonus += 0.05
    if _party_agrees(tuple(projects), search_text):
        evidence.append("project")
        bonus += 0.04
    if _contains_value(dates, search_text, minimum=6):
        evidence.append("date")
        bonus += 0.02

    evidence_text = ", ".join(evidence)

    if bill in file_normal:
        if bill.isdigit() and len(bill) <= 5:
            if bill in candidates and party_match:
                score = min(1.0, 0.82 + bonus)
                return True, score, "Exact bill token; confirmed by " + evidence_text
            return False, 0.0, "Short numeric bill requires supplier confirmation"
        score = min(1.0, 0.85 + bonus)
        reason = "Exact normalised Bill_No"
        if evidence_text:
            reason += "; supported by " + evidence_text
        return True, score, reason

    if len(bill) < 6:
        return False, 0.0, "Bill number is too short for approximate matching"

    similarity = max((difflib.SequenceMatcher(None, bill, candidate).ratio()
                      for candidate in candidates if len(candidate) >= 4), default=0.0)
    threshold = 0.84 if party_match else 0.94
    if similarity >= threshold:
        score = min(0.99, similarity * 0.82 + bonus)
        reason = ("Approximate Bill_No with supplier confirmation" if party_match
                  else "High-confidence approximate Bill_No")
        if evidence_text:
            reason += "; supported by " + evidence_text
        return True, score, reason
    return False, similarity, "No sufficiently strong Bill_No match"


def matches(bill_no: str, file_name: str,
            parties: list[str] | tuple[str, ...] = ()) -> bool:
    return match_details(bill_no, file_name, parties)[0]
