"""Prepare environment-based Google Drive settings for a fresh installation."""
import getpass
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values, set_key
from sqlalchemy import inspect, select

from app.config import DATA_DIR
from app.db import SessionLocal, engine
from app.models import AppSecret, Setting, GoogleDriveCredential
from app.google_drive import DRIVE_CLIENT_ID_SETTING, DRIVE_REDIRECT_URI_SETTING, DRIVE_ROOT_FOLDER_SETTING
from app.secrets_store import GOOGLE_DRIVE_CLIENT_SECRET


def main():
    env_path = Path(DATA_DIR) / ".env"
    existing = dotenv_values(env_path) if env_path.exists() else {}
    keys = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_OAUTH_REDIRECT_URI", "GOOGLE_DRIVE_ROOT_FOLDER_ID")
    if any(existing.get(key) or os.environ.get(key) for key in keys):
        raise SystemExit("Google settings already exist in .env. Update them through a controlled migration; no changes were made.")
    tables = set(inspect(engine).get_table_names())
    with SessionLocal() as db:
        if "settings" in tables and db.scalar(select(Setting.key).where(Setting.key.in_(
                [DRIVE_CLIENT_ID_SETTING, DRIVE_REDIRECT_URI_SETTING, DRIVE_ROOT_FOLDER_SETTING]),
                Setting.value != "").limit(1)):
            raise SystemExit("Administrator-managed Drive settings already exist. Use Google Drive controls; no changes were made.")
        if "app_secrets" in tables and db.get(AppSecret, GOOGLE_DRIVE_CLIENT_SECRET):
            raise SystemExit("An administrator-managed Drive secret already exists. Use Google Drive controls; no changes were made.")
        if "google_drive_credentials" in tables and db.scalar(select(GoogleDriveCredential.user_id).limit(1)):
            raise SystemExit("Existing Google connections were found. Use Google Drive controls; no changes were made.")
    print("Google Drive setup: create a Google OAuth web client and enable the Drive API first.")
    print("Enter the exact redirect URI registered with Google, including the host and port.")
    client_id = input("OAuth client ID: ").strip()
    secret = getpass.getpass("OAuth client secret (hidden): ").strip()
    redirect = input("Redirect URI: ").strip()
    folder = input("Invoice root folder ID: ").strip()
    parsed = urlsplit(redirect)
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.apps\.googleusercontent\.com", client_id):
        raise SystemExit("Invalid OAuth client ID. No changes were made.")
    if not secret or not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", folder):
        raise SystemExit("A secret and a valid root folder ID are required. No changes were made.")
    if (parsed.username or parsed.password or parsed.fragment or not parsed.hostname or not
            (parsed.scheme == "https" or parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"})):
        raise SystemExit("The redirect must use HTTPS or local HTTP. No changes were made.")
    if not parsed.path.endswith("/gst8020/drive/callback") or parsed.query:
        raise SystemExit("The redirect must end in /gst8020/drive/callback without a query. No changes were made.")
    env_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".drive-setup-", dir=env_path.parent)
    os.close(fd)
    try:
        if env_path.exists():
            shutil.copyfile(env_path, temporary)
        for key, value in zip(keys, (client_id, secret, redirect, folder)):
            set_key(temporary, key, value)
        os.replace(temporary, env_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print(f"Saved Google settings to {env_path}. Restart the portal.")
    print("An administrator must enable each user's Drive search in Google Drive controls.")
    print("Each user must connect their own Google account and grant consent.")


if __name__ == "__main__":
    main()
