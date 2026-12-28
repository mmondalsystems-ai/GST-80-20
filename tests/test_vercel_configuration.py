"""Verify cloud settings fail closed without connecting to a database."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    with tempfile.TemporaryDirectory() as directory:
        env = os.environ.copy()
        env.update(VERCEL="1", GST8020_DATA_DIR=directory, VAR_DIR=str(Path(directory) / "var"),
                   SECRET_KEY="s" * 40, BOOTSTRAP_ADMIN_PASSWORD="test-password-123",
                   DATABASE_URL="postgresql://test:password@localhost/test", SESSION_HTTPS_ONLY="1")
        def check(overrides, success, message=""):
            run_env = env.copy()
            run_env.update(overrides)
            result = subprocess.run([sys.executable, "-c", "import app.config"], env=run_env,
                                    capture_output=True, text=True)
            assert (result.returncode == 0) == success, result.stderr
            if message:
                assert message in result.stderr
        check({}, True)
        check({"DATABASE_URL": ""}, False, "persistent PostgreSQL")
        check({"SECRET_KEY": ""}, False, "SECRET_KEY")
        check({"BOOTSTRAP_ADMIN_PASSWORD": ""}, False, "BOOTSTRAP_ADMIN_PASSWORD")
        check({"SESSION_HTTPS_ONLY": "0"}, False, "SESSION_HTTPS_ONLY")
    print("PASS: Vercel configuration requires persistent storage and secrets")


if __name__ == "__main__":
    main()
