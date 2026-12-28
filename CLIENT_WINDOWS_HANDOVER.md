# GST 80:20 — Windows client handover

## Install and start

1. Extract the complete ZIP to a local, non-synchronised folder on the client PC. Keep all files and subfolders together.
2. Double-click `install_from_download.bat`. The first setup requires supported Python 3.11–3.13 and access to install the Python packages. The launcher can attempt to install Python with Windows Package Manager. A client IT administrator may need to install Python or allow package downloads.
3. Choose a local, non-synchronised folder for the SQLite database when prompted. The launcher may also ask for an existing mirrored Google Drive folder for backups. The live database stays on the PC.
4. The portal opens in the browser. Keep the launcher window open while using the app. To stop the server, use Ctrl+C in that window. Run `install_from_download.bat` again to start later.
5. The fresh local administrator is `admin@oswalgroup.net` with temporary password `admin123456789`. Change it immediately from the account menu. Create named accounts for other users.

Existing installations: this ZIP is a fresh source package, not an automatic upgrade or a database migration. Preserve and back up the existing database, configuration and encryption key before planning an upgrade or restore. Each local PC has its own independent database.

## Company and project defaults

`calculation-config.json` contains editable suggestions for the calculation form. Edit it in a text editor while keeping valid JSON. Company names and any project names should match the source exports. An empty project list selects **All projects**, calculated together for that company. The user supplies the assessment year, calculation name and three workbooks each month. If no client configuration is included, copy `calculation-config.example.json` to `calculation-config.json` and edit it. Restart the portal after configuration changes.

## Google Drive invoice search

The client's Google administrator must configure a client-owned Google Cloud OAuth web application, enable the Drive API and provide access to the invoice folder. After the portal is installed, `SETUP_GOOGLE_DRIVE.bat` can save the credentials for a fresh source installation. Alternatively configure them in **Administration → Google Drive**. The administrator then enables each portal user's search access; each user connects their own Google account. The application provides a detailed downloadable guide on **Invoices**. A manual Drive link can be saved without connecting an account. Never send the client secret in ordinary email.

## Acceptance checks before client use

- Sign in, change the temporary password and verify named user roles.
- Run an agreed sample using the three Tally workbooks; confirm the company, projects, month and expected figures with the client. Templates are available on the calculation page.
- Check the review queue, bulk decision and freeze behavior using an agreed disposable calculation. Freezing with reviews open leaves them unresolved and locked.
- Export an Excel report and confirm the configured backup and recovery process. Keep an off-machine backup according to the client's policy.
- If used, configure and test Drive and AI with client-owned credentials. Both require external setup and network access.

This package contains the application source and blank input templates. It does not contain an existing client database, users, passwords, private July reference workbooks or provider credentials. The setup downloads dependencies unless a compatible offline wheelhouse is supplied. The client supplies monthly source workbooks and integration credentials.
