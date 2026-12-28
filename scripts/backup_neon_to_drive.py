"""Create and verify a PostgreSQL archive, then upload it to a Shared Drive folder.

Run in a trusted scheduled worker with pg_dump and pg_restore available. Never
run inside the Vercel request process. This tool does not delete old backups.
"""
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.parse
import uuid

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"


def b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def service_token(credentials: dict, client: httpx.Client) -> str:
    if credentials.get("type") != "service_account" or not credentials.get("client_email"):
        raise ValueError("Backup credentials must be a Google service account.")
    now = int(time.time())
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claim = b64url(json.dumps({"iss": credentials["client_email"], "scope": DRIVE_SCOPE,
                               "aud": TOKEN_URL, "iat": now, "exp": now + 3600},
                              separators=(",", ":")).encode())
    unsigned = f"{header}.{claim}".encode("ascii")
    key = serialization.load_pem_private_key(credentials["private_key"].encode(), password=None)
    assertion = unsigned.decode() + "." + b64url(key.sign(unsigned, padding.PKCS1v15(), hashes.SHA256()))
    response = client.post(TOKEN_URL, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                           "assertion": assertion})
    response.raise_for_status()
    token = response.json().get("access_token")
    if not token:
        raise RuntimeError("Google did not return a backup access token.")
    return token


def dump_database(url: str, destination: Path) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname or not parsed.username or not parsed.path.lstrip("/"):
        raise ValueError("BACKUP_DATABASE_URL must be a PostgreSQL URL.")
    if "-pooler." in parsed.hostname:
        raise ValueError("Use Neon's direct endpoint for backup, not its pooler endpoint.")
    env = os.environ.copy()
    env.update(PGHOST=parsed.hostname, PGPORT=str(parsed.port or 5432),
               PGUSER=urllib.parse.unquote(parsed.username),
               PGPASSWORD=urllib.parse.unquote(parsed.password or ""),
               PGDATABASE=urllib.parse.unquote(parsed.path.lstrip("/")),
               PGSSLMODE="verify-full")
    result = subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", str(destination)],
                            env=env, capture_output=True, timeout=600, check=False)
    if result.returncode or not destination.is_file() or not destination.stat().st_size:
        raise RuntimeError("pg_dump failed. Check PostgreSQL client version, connection and TLS configuration.")
    check = subprocess.run(["pg_restore", "--list", str(destination)], capture_output=True,
                           timeout=120, check=False)
    if check.returncode or not check.stdout:
        raise RuntimeError("Backup archive could not be inspected by pg_restore.")


def upload_archive(path: Path, folder_id: str, credentials: dict, client: httpx.Client) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", folder_id):
        raise ValueError("BACKUP_DRIVE_FOLDER_ID must be a Google Drive folder ID.")
    token = service_token(credentials, client)
    headers = {"Authorization": f"Bearer {token}"}
    metadata = {"name": path.name, "parents": [folder_id], "mimeType": "application/octet-stream"}
    init = client.post(UPLOAD_URL, params={"uploadType": "resumable", "supportsAllDrives": "true",
                                          "fields": "id,name,size,md5Checksum"},
                       headers={**headers, "X-Upload-Content-Type": "application/octet-stream",
                                "X-Upload-Content-Length": str(path.stat().st_size)}, json=metadata)
    init.raise_for_status()
    location = init.headers.get("location", "")
    parsed = urllib.parse.urlsplit(location)
    if parsed.scheme != "https" or parsed.hostname != "www.googleapis.com":
        raise RuntimeError("Google did not provide a valid upload endpoint.")
    with path.open("rb") as data:
        response = client.put(location, headers={"Content-Type": "application/octet-stream",
                                                  "Content-Length": str(path.stat().st_size)}, content=data)
    response.raise_for_status()
    result = response.json()
    with path.open("rb") as data:
        checksum = hashlib.file_digest(data, "md5").hexdigest()
    if (not result.get("id") or result.get("name") != path.name or
            str(result.get("size")) != str(path.stat().st_size) or result.get("md5Checksum") != checksum):
        raise RuntimeError("Drive upload did not pass the size and checksum verification.")
    return result


def main():
    database_url = os.environ.get("BACKUP_DATABASE_URL", "").strip()
    folder_id = os.environ.get("BACKUP_DRIVE_FOLDER_ID", "").strip()
    credentials = json.loads(os.environ.get("BACKUP_GOOGLE_SERVICE_ACCOUNT_JSON", "{}"))
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    with tempfile.TemporaryDirectory(prefix="gst8020-backup-") as folder:
        path = Path(folder) / f"gst8020-{stamp}-{uuid.uuid4().hex[:8]}.dump"
        dump_database(database_url, path)
        with httpx.Client(timeout=120, follow_redirects=False) as client:
            upload_archive(path, folder_id, credentials, client)
        print(f"Verified database backup uploaded: {path.name} ({path.stat().st_size} bytes).")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, RuntimeError, httpx.HTTPError, subprocess.SubprocessError):
        raise SystemExit("Backup failed. Check worker configuration, client version and access; no credentials were logged.")
