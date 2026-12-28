# Google Drive invoice search: setup guide

This guide is for the portal administrator, the client's Google Workspace or IT administrator, and people who search for invoices. Set up the connection once per portal installation. Each portal user connects their own Google account.

**At a glance**

```text
IT / administrator                  Each portal user
──────────────────                  ────────────────
1. Configure Google Cloud      →    4. Connect Google Drive
2. Save settings in portal     →    5. Open a calculation
3. Enable each portal user     →    6. Search and review invoices
```

## Before you start

- Use a Google Cloud project owned by the client organisation and an invoice folder that the intended users can access.
- The client IT or Google Workspace administrator may need to create the Google Cloud project, enable the API and approve the application.
- The portal requests `openid`, `email`, and `https://www.googleapis.com/auth/drive.readonly`. This Drive scope can read Drive files accessible to the connected Google account; the portal searches the configured root folder. Google permissions still control what each user can access.
- The invoice search connection is separate from the optional mirrored Drive folder used for local backups.
- You can still paste an invoice link manually before search is set up.

## Part A: administrator and IT setup

1. Sign into the portal as an administrator. Open **Invoices**, then **open administrator setup**. You can also open **Data & settings → Google Drive controls**.
2. In Google Cloud, select or create a project owned by the client. Enable the **Google Drive API**. See [Google's API instructions](https://developers.google.com/workspace/guides/enable-apis).
3. Configure the Google OAuth consent screen. Choose the audience appropriate for the organisation. For an external app in testing, add the users who need to connect as test users. Google may require verification or administrator approval for the requested Drive scope. See [Google's consent screen guidance](https://developers.google.com/workspace/guides/configure-oauth-consent).
4. Create an OAuth client of type **Web application**. In **Authorised redirect URIs**, enter the exact callback shown on the portal's **Google Drive controls** screen. See [Google's credential instructions](https://developers.google.com/workspace/guides/create-credentials).
5. In the portal, enter the **OAuth web client ID** and **OAuth client secret**. Enter the authorised callback URL if a specific address is required; otherwise the portal uses the displayed default.
6. Open the invoice root folder in Google Drive. From a folder link such as `https://drive.google.com/drive/folders/EXAMPLE_FOLDER_ID`, copy only `EXAMPLE_FOLDER_ID` into **Invoice root-folder ID**. Select **Save Drive configuration**.
7. Under **User search entitlement**, turn on search for each relevant portal user and select **Save** for that user. Ensure each user's Google account has permission to view the root folder and its invoice files.

For a fresh source-based Windows installation, `SETUP_GOOGLE_DRIVE.bat` can enter the client ID, secret, callback and folder ID into the local `.env` instead of steps 5–6. Run it in the project folder, then restart the portal and complete step 7. It does not configure the Google Cloud project, approve the application, grant folder permissions or connect user accounts. It refuses to overwrite existing Drive settings or connections; use the portal's administrator controls for an existing integration. The `.env` stores the client secret and must be kept private.

The callback must match Google's registered URI exactly, including scheme, host, port and path. A local installation can use its displayed loopback address; a hosted installation needs its actual public HTTPS callback. If the port or public address changes, update the Google OAuth client and portal settings accordingly. Each independent local installation needs its own settings and user access configured.

## Part B: connect and search

1. Sign into the portal and open **Invoices**. If access is not enabled, ask the portal administrator to complete Part A and enable your portal account.
2. Select **Connect Google Drive**. Sign in with the Google account that can view the invoice folder and review Google's permission request. If your organisation blocks the connection, contact its IT administrator.
3. Return to **Invoices** and open the relevant calculation. Select **Search Drive now**. The portal lists qualifying matches for review; multiple matches can appear for the same bill.
4. Open a matching link to inspect the original invoice. Removing a link in the portal does not delete the Drive file.
5. If no invoice is found, locate it in Google Drive, copy its link, and select **Add a Drive link manually** beside the bill. Paste the link and select **Save link**. The saved link remains on that calculation for later review.

Cash entries do not require invoices and are excluded from search and invoice-coverage counts.

## Troubleshooting

- **Access not enabled:** the portal administrator must enable your user under **Google Drive controls → User search entitlement** and save the change.
- **Setup required:** the portal needs a client ID, secret and root-folder ID. Ask the administrator to complete Part A.
- **Redirect URI mismatch:** compare the exact callback shown in portal settings with the URI registered in the Google Cloud client, including the port. Restarting on a different local port changes the default callback.
- **Access blocked or app not verified:** ask the client's Google administrator to check the consent screen, audience, test-user status, Workspace policy and any Google verification requirements. External apps in testing have Google-imposed limitations, including expiring test authorisations; see [Google's audience guidance](https://support.google.com/cloud/answer/15549945).
- **No matches:** confirm the Google account can open the configured root folder and that the invoice is beneath it. Check bill numbers and filenames. Search results are candidates for human review; add a link manually if needed.
- **Connection expired:** return to **Invoices** and connect again. If the issue persists, ask the Google administrator to check the app's publishing status and account permissions.

Do not share the OAuth client secret in email, screenshots or support tickets. The administrator can enter it directly into the portal.
