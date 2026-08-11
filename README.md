# Cancellation Fee Calculator

Desktop app for calculating merchant cancellation billing from account documents.

The app solves a document-review problem: cancellation fees may depend on information spread across applications, merchant receipt forms, statements, residual reports, and lease documents. Instead of asking a model for a free-form answer, the app sends the documents to the OpenAI Responses API, requests strict JSON-schema output, then applies local billing rules before showing editable totals to a reviewer.

```text
documents -> OpenAI extraction -> JSON schema -> local rules -> human review -> Net Due
```

This is more than a tutorial project because the model output is not the final product. The code includes post-processing for contract dates, fee eligibility, statement-fee exclusions, account-specific zero-out rules, evidence review, and manual override before billing.

## Problem

Cancellation billing is hard to calculate manually because the source data is scattered across different documents and page layouts. A reviewer may need to find:

- Contract dates and contract length
- Whether the supporting MRF page is present
- Early Termination Fee language
- Applicable fee line items
- Equipment billing information
- Statement fees used for acceleration calculations
- Annual fees and billing months
- Billing attempts and payment outcomes

Small mistakes can change the total. Examples in the code include excluding ACH Reject, invalid TIN, PCI non-validation/non-compliance, and other non-processing fees from accelerated fees; forcing waived accounts to zero; and keeping unpaid processing fees manual-only.

## Solution

The application provides a local review workflow:

1. Account folders are organized as `DBA - MID`.
2. Documents are scanned from each account folder.
3. The user enters the cancellation date.
4. The app uploads documents to OpenAI for structured extraction.
5. Local rules recalculate or override selected model outputs.
6. The reviewer edits fields in the desktop UI.
7. The app tracks Net Due, billing status, billing attempts, and follow-up states.

The goal is not full automation. The goal is to reduce document lookup work while keeping billing decisions reviewable.

## Workflow / Architecture

```text
Account folder
  PDFs / images / spreadsheets / documents
        |
        v
OpenAI Files API
        |
        v
OpenAI Responses API
  strict JSON-schema response
        |
        v
Deterministic app rules
  date math
  fee recalculation
  exclusions
  validation guardrails
        |
        v
Tkinter review UI
  editable fields
  evidence notes
  billing status
        |
        v
Saved local account state
```

## AI Implementation

The OpenAI integration is implemented in `cancel_fee_calculator.pyw` through the standard-library `urllib` modules.

What the code does:

- Uploads each selected document to the OpenAI Files API with `purpose=user_data`.
- Sends those file IDs to the OpenAI Responses API.
- Requests `text.format.type = json_schema`.
- Uses `strict: True` and `additionalProperties: False` in the schema.
- Requires structured fields for dates, fee categories, statement details, annual fee details, confidence, summary, questions, and evidence.
- Parses the returned JSON and applies local rules before updating the UI.

The model is not trained or fine-tuned in this repository.

The schema asks for evidence and confidence information, not just amounts. The app stores those notes so the reviewer can inspect why a value was selected.

## Validation And Business Rules

After OpenAI returns structured output, the app applies deterministic logic in Python. Examples include:

- Recalculating contract end date from signed date and contract months.
- Recalculating remaining contract months from cancellation date to contract end date.
- Recalculating applicable fees from the four expected line items.
- Falling back to evidence text if applicable fee details are present in evidence but missing from the structured list.
- Recalculating accelerated fees from statement-level eligible fees and remaining months.
- Excluding ACH Reject, invalid TIN, PCI non-validation/non-compliance, and other non-processing or pass-through fees from accelerated fees.
- Recalculating annual fee counts from billing month, cancellation date, and contract end date.
- Zeroing accelerated and annual fees for Velocity statement-header accounts while keeping applicable fees eligible.
- Rejecting equipment billing values when the evidence looks like a fee schedule, ISO deploy line, Early Termination Fee, or applicable fee instead of equipment placement retail value.
- Keeping unpaid processing fees manual-only.

These rules are covered in part by the `tests/` suite.

## Human In The Loop

The app is built for review before action.

AI-extracted values populate editable fields. The reviewer can change dates, contract months, fee amounts, equipment-return status, lease amounts, unpaid processing fees, and billing status. Analysis notes, evidence, confidence, and questions are available from the UI.

Billing attempts are also tracked manually. Cleared attempts reduce Net Due. Pending attempts are highlighted after two weeks so the reviewer can check whether the payment cleared or rejected.

## Key Features

- Account list based on local folders.
- Configurable account-folder root path.
- OpenAI document analysis with strict structured output.
- Editable fee fields and calculated Net Due.
- Contract end date and remaining-month calculations.
- Applicable fee, accelerated fee, and annual fee recalculation.
- Equipment returned checkbox that zeroes equipment billing.
- Manual unpaid processing fee field.
- Billing statuses: `In Progress`, `Waived`, `Paid In Full`, `Partial Payment`, `Rejected`, `Collections`.
- Billing attempts with `Pending`, `Cleared`, and `Reject` states.
- Highlighting for zero-balance, rejected, and stale pending-payment accounts.
- Pop-out windows for analysis notes, documents, and billing attempts.
- Windows desktop shortcut installer.

## Supported Document Types

The folder scanner recognizes:

- PDF
- PNG
- JPG / JPEG
- TXT
- CSV
- XLSX
- DOCX

The app is designed around merchant applications, MRFs, statements, residual reports, lease documents, and cancellation materials.

## Technical Stack

- Python
- Tkinter / ttk
- OpenAI Responses API
- OpenAI Files API
- JSON-schema structured output
- `urllib`
- `pypdf`
- JSON files for local persistence
- PowerShell desktop-shortcut installer
- `unittest`

## Screenshot

The screenshot uses synthetic merchant names, IDs, and amounts.

![Synthetic account review screenshot](docs/screenshots/fake-account-review.svg)

## Privacy

This repository is intended for public review without real merchant data.

Runtime data is stored outside the repository:

```text
%LOCALAPPDATA%\CancellationFeeCalculator\accounts.json
%LOCALAPPDATA%\CancellationFeeCalculator\settings.json
```

Those local files may contain merchant names, merchant IDs, document paths, notes, extracted fee details, and an OpenAI API key if one is saved in Settings.

Repository safeguards:

- `.gitignore` excludes local data files, environment files, common document formats, exports, shortcuts, and Python cache files.
- The source code does not include an API key.
- Real merchant documents should not be committed.
- Demo media should use synthetic or fully redacted data.

See [PRIVACY.md](PRIVACY.md).

## Installation

Install Python 3 on Windows. Tkinter is included with the standard Python installer.

Install dependencies:

```powershell
pip install -r requirements.txt
```

Create the desktop shortcut:

```powershell
.\install_desktop_shortcut.ps1
```

Open **Cancellation Fee Calculator** from the desktop shortcut.

The installer creates the default account folder:

```text
Desktop\Cancel Fees\
```

Account folders should use this format:

```text
DBA - MID
```

The account-folder root can be changed in **Settings**.

## OpenAI Key

Set an API key in **Settings**, or use the `OPENAI_API_KEY` environment variable.

If saved in Settings, the key is stored in the local AppData settings file, not in the repository.

OpenAI references:

- [Developer quickstart](https://platform.openai.com/docs/quickstart/make-your-first-api-request)
- [Files API reference](https://platform.openai.com/docs/api-reference/files)

## Tests

Run the deterministic rule tests with:

```powershell
python -m unittest discover
```

The tests do not call OpenAI.

## Engineering Notes

The current app is mostly contained in one Python file. That made iteration simple while the workflow and fee rules were still changing, but it is not the ideal long-term structure.

Reasonable next improvements:

- Split the app into modules such as `models.py`, `openai_analyzer.py`, `billing_rules.py`, `storage.py`, `ui.py`, and `main.py`.
- Expand tests around storage migration, account status workflows, and AI-result validation.
- Add synthetic sample documents for repeatable demos.
- Add export options for reviewed billing summaries.
- Add a packaged Windows build so users do not need to install Python manually.
