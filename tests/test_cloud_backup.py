"""Offline checks for the cloud backup worker; no cloud resources are touched."""
import hashlib
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx

from scripts import backup_neon_to_drive as backup


def main():
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "test.dump"
        archive.write_bytes(b"example archive")
        try:
            backup.dump_database("postgresql://u:p@ep-test-pooler.example/db", archive)
            raise AssertionError("Pooler endpoint accepted")
        except ValueError:
            pass

        def handler(request):
            if request.method == "POST":
                assert request.url.params["supportsAllDrives"] == "true"
                return httpx.Response(200, headers={"location": "https://www.googleapis.com/upload/session"})
            assert request.read() == archive.read_bytes()
            return httpx.Response(200, json={"id": "file-id", "name": archive.name,
                "size": str(archive.stat().st_size), "md5Checksum": hashlib.md5(archive.read_bytes()).hexdigest()})

        with patch.object(backup, "service_token", return_value="test-token"):
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                assert backup.upload_archive(archive, "valid_folder_123", {}, client)["id"] == "file-id"

        def bad_checksum(request):
            if request.method == "POST":
                return httpx.Response(200, headers={"location": "https://www.googleapis.com/upload/session"})
            return httpx.Response(200, json={"id": "file-id", "name": archive.name,
                "size": str(archive.stat().st_size), "md5Checksum": "wrong"})

        with patch.object(backup, "service_token", return_value="test-token"):
            with httpx.Client(transport=httpx.MockTransport(bad_checksum)) as client:
                try:
                    backup.upload_archive(archive, "valid_folder_123", {}, client)
                    raise AssertionError("Incorrect checksum accepted")
                except RuntimeError:
                    pass
    print("PASS: direct endpoint guard and Shared Drive upload verification")


if __name__ == "__main__":
    main()
