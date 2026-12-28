# GST 80:20 Portal User Guide

## What the portal does

The portal calculates the monthly GST 80:20 position using the approved Python logic. It keeps each company and month separately, identifies items needing human review, links supporting invoices from Google Drive, and produces monthly, selected-period and year-to-date reports.

## User roles

- Administrators manage users, integration settings, masters, frozen-month deletion, AI settings and data purging.
- Preparers upload files, run calculations, resolve review items, search invoices and freeze completed months.
- Viewers can open stored results, reports and permitted supporting information but cannot change records.

## Start a monthly calculation

1. Open **New calculation**.
2. Select the **Assessment Year** represented by the month in the Day Book.
3. Enter the exact **Company** name represented in the three Tally exports.
4. Enter the **Project** exactly as it appears in the Day Book Cost Centre, or choose **All projects**.
5. Enter a unique **Calculation name** such as `August 2026 - final review`.
6. Upload the Day Book Register, Search Voucher and Creditors Details workbooks.
7. Select **Run the calculation**.

The portal enforces the hierarchy **Assessment Year → Company → Project → Calculation**. It validates the year against the uploaded month, the company against the input identities and the project against the Day Book Cost Centre before applying the approved calculation. A successful run is stored as a draft in the database. Downloadable blank templates are available beside every upload field.

## Supported input files

- **Day Book Register** provides voucher lines, ledgers, debit, credit, project and cost-centre information.
- **Search Voucher** provides approved voucher status and reportable amounts.
- **Creditors Details** provides supplier names, GSTIN, PAN and registration information. Both the original and newer client format are supported.

Do not rename workbook columns or replace the Tally export with a manually formatted summary. The portal reports missing or unexpected columns before calculation.

## Company-level calculations

Every calculation belongs to one company, financial year and month. The portal filters the uploaded records to the selected company. Results for different companies can therefore be calculated for the same month without overwriting one another.

## Understand the 80:20 result

The calculation separates eligible spend into registered and unregistered portions. The dashboard and reports show the registered percentage against the 80% requirement, the shortfall, project-level performance and review workload.

The approved Python implementation remains the calculation authority. AI features can explain stored results but cannot change or recalculate them.

## Review calculation items

Open **Review** after a calculation. Rows requiring attention are clearly marked. Open a row report to see voucher, bill, ledger, GSTIN, project, amount, applied classification and the reason for review.

Record a decision and supporting note. Decisions are saved with the user and timestamp. The calculation table reopens with the updated status after the decision is recorded.

On **Needs review**, select multiple draft review items, choose a decision and apply it to the selected items. The optional shared note replaces each selected item's previous note. Each decision is audited separately; assignments are retained. Frozen items cannot be selected.

## Common review categories

- **GSTIN on file but voucher has no GST ledger** means the supplier master contains a GSTIN, but the voucher does not contain the expected GST tax ledger. Confirm exempt treatment or correct the booking.
- **Registered supplier without usable GSTIN** means the source suggests registration but the GSTIN is missing or invalid.
- **Unmatched creditor or ledger** means the voucher party could not be reliably connected to the creditor master.
- **GSTIN validation issue** means the GSTIN format, checksum or PAN relationship needs verification.
- **Data-quality flag** identifies an incomplete or inconsistent source field requiring human review.

## RCM registration override

If a Day Book voucher contains `Output CGST on RCM`, `Output SGST on RCM` or `Output IGST on RCM`, the concerned party is classified as Eligible Registered even when no GSTIN is available. The detailed row report identifies this deterministic override.

## Drafts, superseding and deletion

A draft month can be rerun with a different unique label. The latest accepted run supersedes the earlier draft while preserving the historical audit trail. Users with editing access can delete drafts. Frozen months cannot be rerun or changed.

## Freeze a completed month

After reviews are completed, open the calculation summary and select **Freeze month**. Freezing locks the monthly snapshot for all ordinary users. Only an administrator can delete a frozen month. Freezing should be performed only after the report and supporting decisions have been reviewed.

An editor can also choose **Freeze with reviews open** on the calculation summary. The confirmation states how many review items are still open. They remain unresolved and locked in the frozen snapshot; the freeze audit records their count.

## Reports and exports

- **Monthly report** shows the detailed 80:20 calculation for one run.
- **Selected-period report** consolidates chosen months and companies.
- **Year-to-date report** combines months already calculated in the financial year.
- **Excel export** downloads calculation rows and summaries for offline review.
- **Executive digest** creates a management-oriented visual narrative and can be exported to PDF when Intelligent Insights is enabled.

## Creditors and GSTIN master

Open **Data and settings → Creditors and GSTIN** to review imported supplier records. Authorised users can correct verified master information manually. Corrections are audited and used in later calculations for the same company.

## Google Drive invoice search

An administrator first configures the client-owned Google OAuth application and invoice root folder, then enables Drive search for each portal user. The user opens **Invoices**, connects their own Google account and grants read-only access.

Open **Invoices** for the connection steps and the downloadable Google Drive setup guide. An administrator can open **Google Drive controls** to see the callback address and complete setup checklist. The client's IT team may need to enable the Drive API and configure Google OAuth. Manual invoice links can be saved before search is configured.

For a calculated run, select **Search Drive now**. The portal compares Bill No., party or ledger, GSTIN, voucher, project and date information against filenames and folder paths. All qualifying duplicate matches are retained for review. Removing a portal link never deletes or changes the Google Drive file.

PDF and common image invoices can be previewed on hover. Clicking a filename opens the original Drive file in a new browser tab. Google permissions always determine which files a user can see.

Cash parties are excluded from Drive search and from invoice-coverage reporting because an invoice copy is not expected. If a non-cash invoice is not found automatically, open the bill on **Invoices**, expand **Add a Drive link manually**, paste its Google Drive or Google Docs link and save it. The link is retained and audited in the portal for authorised users. Saving or removing the portal link never alters or deletes the Drive file.

## Intelligent Insights and chatbot

**Intelligent Insights** generates an executive digest grounded in stored calculations, reviews and invoice evidence. Administrators can connect OpenRouter, Anthropic directly, or both; select the active route and model; test each connection independently; and set token and monthly cost guardrails. Only the active provider receives a digest or chatbot request.

The floating **AI** button answers questions about results and how to use the portal. First choose **User guide** or **Calculation results** as the question source. User-guide mode sends only relevant guide sections and returns a short helpdesk-style answer; it does not send calculation records. Results mode sends only the selected calculation evidence and never adds the user guide. Choose all active runs or one calculation. Chat starts as a blank conversation whenever the source or run changes. AI responses are read-only and cannot change calculations, decisions or masters.

## Backups

SQLite installations create a consistent database backup after successful calculations and saves when backup configuration is enabled. Render deployments use PostgreSQL and the configured persistent disk. Administrators should also follow the client organisation’s database retention and off-platform backup requirements.

## Administration

Administrators can:

- Create, disable and assign roles to users.
- Configure Google Drive and grant search entitlement.
- Configure Intelligent Insights and review AI usage cost.
- Review the permanent audit trail.
- Maintain calculation masters and supplier information.
- Delete frozen months when formally authorised.
- Purge all operational history through the guarded purge control.

## Purge application data

**Administration → Purge data** permanently removes calculations, calculated rows, review decisions, invoice links, imported creditors and AI-generated history. It requires the exact confirmation phrase and the administrator’s current password.

The purge retains users, roles, masters, integration settings, encrypted Google authorisations and the audit trail. A permanent audit entry records who performed the purge, when it occurred, how many records were removed, and a manifest of the deleted runs. Google Drive files are never deleted.

## Backup and restore

An administrator can open **Administration → Backup and restore**, enter their password and select **Download backup**. Save the encrypted `.gstbackup` file to the client's private Google Drive folder. Repeat this regularly: a manual backup contains data only as it existed at the time of download. Files up to 32 MB are supported.

To restore, first make sure other users are not working in the application. Download the backup from Google Drive, select it on the same page, enter the current administrator password, type `RESTORE`, and select **Upload and restore**. This replaces the current application records, including accounts and passwords; sign in using an account from the restored backup. A copy of the state immediately before the restore is retained in the database and can be downloaded by an administrator from the backup page. Keep a separate copy in Google Drive because a recovery point stored in the database cannot protect against loss of that database.

The backup is encrypted using the application's `SECRET_KEY`. Keep that key in a separate secure recovery location: the backup and encrypted Drive credentials cannot be recovered without the original key. Do not share backup files or the key through chat. Backups are compatible with the same application schema version; they contain application database records, not externally stored invoice files.

## Audit trail

The audit trail records sign-ins, calculations, review decisions, master changes, user administration, Drive configuration, exports, frozen-month actions and purges. Use it to explain who changed a record and when.

## Troubleshooting

- If sign-in fails, confirm that the account is active and ask an administrator to reset the password.
- If an upload fails, download the portal template and compare the required column names with the Tally export.
- If Drive search is unavailable, confirm that the administrator enabled the user, the user connected Google Drive, and the Google account can view the configured folder.
- If no invoice is found, verify that filenames or folder paths contain enough Bill No., supplier, voucher, project or date evidence.
- If Intelligent Insights is unavailable, ask an administrator to enable it and test the provider connection.
- If a month cannot be rerun, check whether it is frozen or whether an active run already exists for the same company and month.

## Getting help

Open **User guide** from the account menu or ask the floating chatbot a plain-language question such as `How do I freeze a month?`, `Why can I not search Google Drive?`, or `What does this review category mean?`.
