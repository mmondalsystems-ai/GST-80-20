# GitHub-ready package

This directory is the source of truth for a fresh repository. Extract the ZIP, move
the contents of its single top-level folder into a new **private** GitHub repository,
then commit them normally.

## Start here

1. Read `CODEX_HANDOVER.md` for business, architectural and implementation context.
2. Read `SECRETS_SETUP.md`; do not commit real secrets.
3. Read `QUICKSTART.md` for local use or `RENDER_DEPLOYMENT.md` for Render.
4. Use `CLIENT_DEPLOYMENT_CHECKLIST.md` for client acceptance.
5. Read `VALIDATION_REPORT_2026-12-06.md` for the checks performed before packaging.

## Repository layout

- `app/` — complete FastAPI application, calculation engine, templates and assets
- `tests/` — automated regression and security checks
- `reference/80-20.py` — business-approved Python baseline
- `test-inputs/August-2026-Client-Validated/` — approved reusable UI test inputs
- `packaging/` — controlled packaging and Windows-launcher scripts
- Root deployment files — Docker, Render, Windows and Linux/macOS startup paths
- Root documentation — operating, deployment, secrets and Codex handover guides

## Important exclusions

The ZIP does not include `.git`, `.env`, `.venv`, local databases, backups, uploads,
OAuth tokens, API keys, generated reports, build caches or earlier distribution ZIPs.
Private July workbooks used for the final golden-parity certification are represented
by hashes in the validation report rather than copied to GitHub. The running
application does not require those workbooks.

## Portability statement

The application code is portable. A new environment must provide its own database,
session key, administrator password and any optional Google/AI credentials. Existing
operational records are not included. Uploading this source to another repository and
deploying with the documented environment variables starts a clean installation with
the same calculation and workflow behavior.
