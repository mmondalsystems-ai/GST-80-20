"""Configuration defaults and fresh Google Drive setup, with isolated data."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix="gst-config-") as folder:
    os.environ["GST8020_DATA_DIR"] = folder
    os.environ["VAR_DIR"] = str(Path(folder) / "var")
    from app.scope_config import calculation_defaults

    config = Path(folder) / "calculation-config.json"
    assert calculation_defaults() == {}
    config.write_text(json.dumps({"companies": [
        {"name": "Company A", "projects": ["Project 1"]},
        {"name": "Company B"}]}), encoding="utf-8")
    assert calculation_defaults() == {"Company A": ["Project 1"], "Company B": []}
    config.write_text('{"companies": [{"name":"A","projects":"wrong"}]}', encoding="utf-8")
    try:
        calculation_defaults()
        raise AssertionError("invalid project configuration accepted")
    except ValueError as exc:
        assert "projects" in str(exc)

    code = """import builtins, getpass
import setup_google_drive
values=iter(['test.apps.googleusercontent.com','http://127.0.0.1:8080/gst8020/drive/callback','folder_123456789'])
builtins.input=lambda prompt='': next(values)
getpass.getpass=lambda prompt='': 'fake-secret'
setup_google_drive.main()
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    first = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                           text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    contents = (Path(folder) / ".env").read_text(encoding="utf-8")
    assert "fake-secret" in contents and "folder_123456789" in contents
    assert "fake-secret" not in first.stdout
    second = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                            text=True, capture_output=True)
    assert second.returncode != 0 and "no changes were made" in second.stderr.lower()
    assert (Path(folder) / ".env").read_text(encoding="utf-8") == contents
print("PASS: editable company defaults and safe fresh Drive configuration")
