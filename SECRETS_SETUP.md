# Secrets and environment setup

This repository is intentionally safe to upload to a private GitHub repository. It
does **not** contain a production password, API key, OAuth client secret, database,
OAuth token, session key or encryption key. Copy `.env.example` to `.env` for a local
deployment, or create equivalent secret environment variables in Render/IIS/your
chosen platform.

## Why secrets are not inside the ZIP

Git stores history. Deleting a committed secret later does not reliably remove it
from clones, forks, caches or earlier commits. A repository ZIP containing live
secrets is therefore not portable in a safe way. Supply secrets separately through a
password manager or the deployment platform's secret store.

## Required for production

| Secret or setting | Where to configure | Notes |
|---|---|---|
| `DATABASE_URL` | Render database binding or server environment | Render uses PostgreSQL. Local single-user installations may omit it and use SQLite. |
| `SECRET_KEY` | Deployment secret store | Generate at least 48 random URL-safe bytes. Keep it stable because UI-managed integration secrets are encrypted with a key derived from it. |
| `BOOTSTRAP_ADMIN_EMAIL` | Environment | Used only when the first administrator is created. Default: `admin@oswalgroup.net`. |
| `BOOTSTRAP_ADMIN_PASSWORD` | Deployment secret store | Strong temporary password for the first deployment. Changing it later does not reset a stored account. |
| `SESSION_HTTPS_ONLY` | Environment | Set to `1` behind HTTPS. |

Generate a session key locally:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

## Google Drive integration

The application requests `drive.readonly` and never modifies Drive files. Each portal
user connects their own Google identity.

Required configuration:

- `GOOGLE_CLIENT_ID`
- `GOOGLE_CLIENT_SECRET`
- `GOOGLE_OAUTH_REDIRECT_URI`, for example
  `https://YOUR-SERVICE.onrender.com/gst8020/drive/callback`
- `GOOGLE_DRIVE_ROOT_FOLDER_ID`
- Optional `GOOGLE_DRIVE_MAX_FILES`, default `5000`

These values may instead be saved by an administrator under **Administration →
Google Drive**. The client secret and per-user OAuth tokens are encrypted in the
application database. Never copy the local `.env`, database or `var/secret.key` into
GitHub.

When moving an existing database containing encrypted secrets, the original
`SECRET_KEY` must also be transferred through a secure channel. Without it, the old
encrypted values cannot be decrypted; configure new credentials instead.

## Intelligent Insights

AI is disabled by default. Configure either or both providers:

- `OPENROUTER_API_KEY`
- `ANTHROPIC_API_KEY`

An administrator may alternatively save the keys in **Administration → Intelligent
Insights**. Keys are write-only in the UI; only a fingerprint is displayed. Configure
the active provider, model, token limit, cost rates and monthly budget guardrail, then
use the provider-specific connection test.

## Non-secret settings

- `ORG_NAME`
- `PORTAL_NAME`
- `VAR_DIR`
- `UPLOAD_DIR`
- `BACKUP_DIR`
- `MAX_UPLOAD_MB`
- `GOOGLE_DRIVE_MAX_FILES`

## Files that must never be committed

- `.env` and `.env.backup`
- `var/`, databases, dumps, backups and generated Excel reports
- API/OAuth JSON files and private keys
- `issuer-private*.pem`, `license.json` and other obsolete licence artefacts
- Client source workbooks unless the client has explicitly approved repository storage

## New-environment checklist

1. Upload the package contents into the root of a private repository.
2. Create the deployment services using `render.yaml`, or follow `DEPLOYMENT.md`.
3. Add required environment secrets outside Git.
4. Deploy and verify `/readyz` returns `ready`.
5. Sign in with the bootstrap administrator and change the temporary password.
6. Configure Google Drive and AI only if those optional features are required.
7. Run the acceptance checklist in `CLIENT_DEPLOYMENT_CHECKLIST.md`.

## Licence status

The application has no licence file, activation ID, expiry timer, licence signature,
licence generation utility or licence-based read-only mode. The installation identity
in `app/identity.py` is a random non-secret identifier used only to make backup
filenames distinguishable.
