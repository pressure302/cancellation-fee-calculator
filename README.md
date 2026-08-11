# Cancellation Fee Calculator

Local desktop application for building cancellation billing totals by account.

## What is included

- Add accounts by DBA and merchant ID.
- Automatically creates and scans an account folder path, defaulting to `Desktop\Cancel Fees`.
- Creates one account folder per merchant using `DBA - MID`.
- Reads documents placed in each account folder, including applications, MRFs, merchant statements, residual reports, leases, PDFs, images, CSVs, XLSX files, and DOCX files.
- Analyze uploaded documents with OpenAI and populate:
  - Early Termination Fee
  - Applicable Fees
  - Equipment Billing
  - Two MPA annual fee fields
  - Written off / charged back lease amounts
  - Accelerated Fees
  - Manually entered unpaid processing fees
- Manually edit every field before billing.
- Enter the cancellation date manually in `MM/DD/YYYY` format before running analysis.
- Calculates contract end date from MRF Signed Date plus Contract Months.
- Calculates remaining contract months from Cancellation Date to Contract End Date.
- Excludes ACH Reject, invalid TIN, PCI non-validation/non-compliance, and other non-recurring/non-processing charges from accelerated fees.
- For Velocity statement-header accounts, keeps Applicables eligible while zeroing Accelerated Fees and Annual Fees.
- For Velocity statement-header accounts, ETF can be recovered from explicit Velocity/MRF terms such as `Early Termination Fee of $XXX`.
- Tracks billing attempts with amount, billed date, and `Pending`, `Cleared`, or `Reject` result.
- Subtracts cleared billing attempts from Net Due.
- Highlights accounts yellow when a billing attempt is still pending two weeks after the billed date.
- Mark accounts as `In Progress`, `Waived`, `Paid In Full`, `Partial Payment`, `Rejected`, or `Collections`.
- Waived accounts show Net Due as `0.00`.
- Save account data locally in the user's Windows AppData folder, outside the Git repository.
- Launch with `pythonw.exe` so no lingering console window stays behind the app.

## First run

Run the shortcut installer from PowerShell:

```powershell
.\install_desktop_shortcut.ps1
```

Then open **Cancellation Fee Calculator** from your desktop.

The installer also creates:

```text
Desktop\Cancel Fees\
```

Add accounts in the app, or manually create account folders with this name format:

```text
DBA - MID
```

Documents dropped into those folders will appear in the app after clicking **Refresh** or reopening the app.

The account folder path can be changed in **Settings**. This is the folder that contains all merchant account folders.

## OpenAI key

Open the app, click **Settings**, and enter your OpenAI API key. You can also set the account folder path there. The app stores settings locally in the user's Windows AppData folder. You can also set `OPENAI_API_KEY` in the environment instead.

OpenAI Docs recommend keeping API keys in a safe local place or environment variable, and the official API supports uploading files for use with API endpoints. See:

- [Developer quickstart](https://platform.openai.com/docs/quickstart/make-your-first-api-request)
- [Files API reference](https://platform.openai.com/docs/api-reference/files)

## Notes

This is the basic working shell. The most important next step is testing against your real application, MRF, merchant statement, and residual report examples so the extraction prompt and fee rules can be tightened around your company documents.

## Privacy boundary

This repository is intended to be public portfolio code. Do not commit real merchant documents, account exports, API keys, or generated local data. Runtime files are stored outside the repo at:

```text
%LOCALAPPDATA%\CancellationFeeCalculator\
```
